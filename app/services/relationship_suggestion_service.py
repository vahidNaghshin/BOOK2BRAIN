"""Suggesting relationships between knowledge units of one book from their meaning (Phase 3, step 7).

Phase 2 extracted relationships one passage at a time and found few. Here the candidates are pairs of units of the
same book that are close in meaning wherever they are in the book: each unit's few nearest neighbours above a
similarity floor, leaving out pairs in the same canonical group (same idea) and pairs already related.

Each candidate is judged once (app.knowledge.relation_judge) and the verdict is remembered in unit_pair_checks.
A relationship goes through RelationshipService, which checks the type rules and duplicates:

* `extracted` when the model quoted words that are found in one of the two units' source passages (at least
  MIN_QUOTE_WORDS words), with that passage as evidence;
* otherwise `ai_suggested`, which RelationshipService flags for review.

A pair judged `same_idea` (one unit only restates the other) is not a relationship: the units are suggested into one
canonical group instead (CanonicalService.join_same_idea), for review on the Canonical screen.

Units are never changed.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.knowledge.relation_judge import NONE, PROMPT_VERSION, SAME_IDEA, RelationJudge, RelationJudgeError, UnitSide
from app.knowledge.schemas import KnowledgeRelationshipCreate
from app.knowledge.types import MemberDecision, RelationshipOrigin
from app.services.canonical_service import CanonicalService
from app.services.errors import RelationshipError
from app.services.relationship_service import RelationshipService
from database.models import (
    Book,
    CanonicalMember,
    KnowledgeRelationship,
    KnowledgeUnit,
    KnowledgeUnitEmbedding,
    KnowledgeUnitPassage,
    Passage,
    UnitPairCheck,
)

logger = logging.getLogger(__name__)

DEFAULT_MIN_SIMILARITY = 0.6
DEFAULT_PER_UNIT = 2
MIN_QUOTE_WORDS = 5
NOT_ALLOWED = "not_allowed"
_STOP_AFTER_CONSECUTIVE_FAILURES = 5


def _squash(text: str) -> str:
    return " ".join(text.split()).casefold()


@dataclass(frozen=True)
class UnitPair:
    first: uuid.UUID  # the smaller id
    second: uuid.UUID
    similarity: float


@dataclass
class SuggestionReport:
    units: int = 0
    candidates: int = 0
    already_checked: int = 0
    judged: int = 0
    none: int = 0
    same_idea: int = 0  # one unit only restates the other
    grouped: int = 0  # ... and was suggested into the other's canonical group
    extracted: int = 0  # with a verified quote
    suggested: int = 0  # ai_suggested, flagged for review
    existing: int = 0  # the relationship was already stored
    not_allowed: int = 0
    failed: int = 0
    by_type: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    errors: list[str] = field(default_factory=list)
    stopped_early: bool = False


class RelationshipSuggestionService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def candidates(
        self, book_id: uuid.UUID, model_key: str, *, min_similarity: float = DEFAULT_MIN_SIMILARITY,
        per_unit: int = DEFAULT_PER_UNIT,
    ) -> tuple[list[UnitPair], int]:
        """Candidate pairs of the book, most similar first, and the number of embedded units."""
        rows = self.session.execute(
            select(KnowledgeUnit.id, KnowledgeUnitEmbedding.embedding, CanonicalMember.entry_id, CanonicalMember.decision)
            .join(KnowledgeUnitEmbedding, (KnowledgeUnitEmbedding.unit_id == KnowledgeUnit.id)
                  & (KnowledgeUnitEmbedding.model_key == model_key))
            .outerjoin(CanonicalMember, CanonicalMember.unit_id == KnowledgeUnit.id)
            .where(KnowledgeUnit.book_id == book_id)
            .order_by(KnowledgeUnit.id)
        ).all()
        if len(rows) < 2:
            return [], len(rows)
        ids = [row.id for row in rows]
        # A rejected member is no longer the same idea as its group.
        groups = [row.entry_id if row.entry_id and row.decision != MemberDecision.REJECTED else None for row in rows]
        matrix = np.asarray([row.embedding for row in rows], dtype=float)
        scores = matrix @ matrix.T
        np.fill_diagonal(scores, -2.0)
        related = {
            frozenset(pair)
            for pair in self.session.execute(
                select(KnowledgeRelationship.source_unit_id, KnowledgeRelationship.target_unit_id).where(
                    KnowledgeRelationship.book_id == book_id
                )
            ).all()
        }
        found: dict[tuple[uuid.UUID, uuid.UUID], UnitPair] = {}
        for i in range(len(ids)):
            for j in np.argsort(-scores[i])[:per_unit]:
                j = int(j)
                if scores[i, j] < min_similarity or (groups[i] is not None and groups[i] == groups[j]):
                    continue
                if frozenset((ids[i], ids[j])) in related:
                    continue
                first, second = sorted((ids[i], ids[j]))
                found[(first, second)] = UnitPair(first, second, round(float(scores[i, j]), 4))
        return sorted(found.values(), key=lambda p: -p.similarity), len(ids)

    def _side(self, unit: KnowledgeUnit) -> tuple[UnitSide, Passage | None]:
        passage = self.session.scalar(
            select(Passage)
            .join(KnowledgeUnitPassage, KnowledgeUnitPassage.passage_id == Passage.id)
            .where(KnowledgeUnitPassage.knowledge_unit_id == unit.id)
            .order_by((KnowledgeUnitPassage.role != "primary"), KnowledgeUnitPassage.position)
            .limit(1)
        )
        source = next((s for s in unit.source_snapshot or [] if s.get("role") == "primary"), {})
        where = " › ".join(str(p) for p in (source.get("chapter"), source.get("section")) if p) or None
        if unit.page_start:
            where = f"{where + ', ' if where else ''}p. {unit.page_start}"
        return UnitSide(unit.knowledge_type, unit.title, unit.content, passage.text if passage else None, where), passage

    def suggest(
        self,
        book_id: uuid.UUID,
        model_key: str,
        judge: RelationJudge | None,
        *,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
        per_unit: int = DEFAULT_PER_UNIT,
        limit: int | None = None,
        progress: Callable[[int, int, UnitPair, str], None] | None = None,
    ) -> SuggestionReport:
        if self.session.get(Book, book_id) is None:
            raise RelationshipError("The book no longer exists.")
        pairs, units = self.candidates(book_id, model_key, min_similarity=min_similarity, per_unit=per_unit)
        report = SuggestionReport(units=units, candidates=len(pairs))
        checked = set(
            self.session.execute(
                select(UnitPairCheck.first_unit_id, UnitPairCheck.second_unit_id).where(UnitPairCheck.book_id == book_id)
            ).all()
        )
        todo = [p for p in pairs if (p.first, p.second) not in checked]
        report.already_checked = len(pairs) - len(todo)
        if judge is None:
            return report
        if limit is not None:
            todo = todo[:limit]
        relationships = RelationshipService(self.session)
        consecutive = 0
        for index, pair in enumerate(todo, start=1):
            first, second = self.session.get(KnowledgeUnit, pair.first), self.session.get(KnowledgeUnit, pair.second)
            (a, a_passage), (b, b_passage) = self._side(first), self._side(second)
            try:
                verdict = judge.judge(a, b)
            except RelationJudgeError as exc:
                report.failed += 1
                consecutive += 1
                if len(report.errors) < 20:
                    report.errors.append(str(exc))
                logger.warning("Could not judge %s / %s: %s", first.title, second.title, exc)
                if progress:
                    progress(index, len(todo), pair, "failed")
                if consecutive >= _STOP_AFTER_CONSECUTIVE_FAILURES:
                    report.stopped_early = True
                    break
                continue
            consecutive = 0
            report.judged += 1
            report.input_tokens += verdict.input_tokens or 0
            report.output_tokens += verdict.output_tokens or 0
            check = UnitPairCheck(
                book_id=book_id, first_unit_id=pair.first, second_unit_id=pair.second, similarity=pair.similarity,
                verdict=NONE, reason=verdict.reason, judged_by_model=verdict.model, prompt_version=PROMPT_VERSION,
            )
            outcome = NONE
            if verdict.same_idea:
                check.verdict = SAME_IDEA
                outcome = CanonicalService(self.session).join_same_idea(
                    pair.first, pair.second, reason=verdict.reason, model=verdict.model
                )
                report.same_idea += 1
                if outcome == "grouped":
                    report.grouped += 1
                outcome = f"same idea ({outcome})"
            elif verdict.relationship is None:
                report.none += 1
            else:
                source, target = (first, second) if verdict.a_is_source else (second, first)
                evidence = None
                quote = verdict.evidence_quote
                if quote and len(quote.split()) >= MIN_QUOTE_WORDS:
                    evidence = next((p for p in (a_passage, b_passage) if p and _squash(quote) in _squash(p.text)), None)
                origin = RelationshipOrigin.EXTRACTED if evidence else RelationshipOrigin.AI_SUGGESTED
                try:
                    result = relationships.create(
                        KnowledgeRelationshipCreate(
                            book_id=book_id, source_unit_id=source.id, target_unit_id=target.id,
                            relationship_type=verdict.relationship, explanation=verdict.reason or None, origin=origin,
                            evidence_quote=quote if evidence else None,
                            source_passage_ids=[evidence.id] if evidence else [],
                        ),
                        commit=False,
                    )
                except RelationshipError as exc:
                    report.not_allowed += 1
                    check.verdict = NOT_ALLOWED
                    check.reason = f"{verdict.reason} [{exc}]"
                    outcome = NOT_ALLOWED
                else:
                    check.verdict = verdict.relationship.value
                    check.relationship_id = result.relationship.id
                    report.by_type[verdict.relationship.value] = report.by_type.get(verdict.relationship.value, 0) + 1
                    if not result.created:
                        report.existing += 1
                    elif evidence:
                        report.extracted += 1
                    else:
                        report.suggested += 1
                    outcome = f"{verdict.relationship.value} ({'extracted' if evidence else 'suggested'})"
            self.session.add(check)
            self.session.commit()
            if progress:
                progress(index, len(todo), pair, outcome)
        return report
