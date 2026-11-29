"""Linking the same idea across books (Phase 3, step 6).

Every book-level canonical entry gets a vector: the normalised mean of its members' unit vectors (rejected members
left out). Candidate pairs are entries of *different* books that are among each other's closest few and above a
minimum similarity, plus every pair that has the same canonical key. Then:

* same name (same key, or an acronym one book defines that the other uses as the name) -> a `same` link by
  rule (no model call);
* any other candidate -> the model judges it (app.knowledge.pair_judge) when a judge is given; without one the
  candidate is only counted, nothing is stored.

Every link starts as `suggested`. A pair that already has a link is never judged again, so decisions and earlier
verdicts (including `different`) are kept and paid for once. Ideas shared by several books are the connected
components of the non-rejected `same` links, computed when read.
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.knowledge.pair_judge import PROMPT_VERSION, IdeaSummary, PairJudge, PairJudgeError
from app.knowledge.types import LinkRelation, MatchMethod, MemberDecision
from database.models.base import utcnow
from database.models import Book, CanonicalEntry, CanonicalLink, CanonicalMember, KnowledgeUnit, KnowledgeUnitEmbedding

logger = logging.getLogger(__name__)

DEFAULT_MIN_SIMILARITY = 0.45
DEFAULT_PER_ENTRY = 3
_STOP_AFTER_CONSECUTIVE_FAILURES = 5


@dataclass(frozen=True)
class EntryVector:
    entry_id: uuid.UUID
    book_id: uuid.UUID
    label: str
    canonical_key: str
    vector: np.ndarray
    aliases: frozenset[str] = frozenset()  # acronyms the entry's book defines for it, e.g. {"gan"}

    @property
    def names(self) -> frozenset[str]:
        return self.aliases | {self.canonical_key}


def name_match(a: EntryVector, b: EntryVector) -> MatchMethod | None:
    """Same name across books: the same key, or one book's acronym for the idea is the other book's name for it
    (each book resolves acronyms only with the definitions it contains)."""
    if a.canonical_key == b.canonical_key:
        return MatchMethod.EXACT_KEY
    if a.names & b.names:
        return MatchMethod.ALIAS
    return None


@dataclass(frozen=True)
class Candidate:
    a: EntryVector
    b: EntryVector
    similarity: float

    @property
    def name_match(self) -> MatchMethod | None:
        return name_match(self.a, self.b)

    @property
    def same_key(self) -> bool:
        return self.name_match is not None


@dataclass
class LinkReport:
    entries: int = 0
    candidates: int = 0
    already_linked: int = 0
    linked_by_rule: int = 0
    judged: int = 0
    awaiting_model: int = 0  # candidates left because no judge was given
    failed: int = 0
    by_relation: dict[str, int] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    errors: list[str] = field(default_factory=list)
    stopped_early: bool = False


@dataclass(frozen=True)
class LinkView:
    link_id: uuid.UUID
    relation: str
    match_method: str
    similarity: float | None
    reason: str | None
    model: str | None
    decision: str
    source_label: str
    source_book: str
    target_label: str
    target_book: str


def _ordered(a: EntryVector, b: EntryVector) -> tuple[EntryVector, EntryVector, bool]:
    """The pair with the smaller entry id first, and whether it was swapped."""
    return (a, b, False) if a.entry_id < b.entry_id else (b, a, True)


class LibraryLinkService:
    def __init__(self, session: Session) -> None:
        self.session = session

    # -- candidates ------------------------------------------------------------------------------------

    def entry_vectors(self, model_key: str) -> list[EntryVector]:
        rows = self.session.execute(
            select(CanonicalEntry.id, CanonicalEntry.book_id, CanonicalEntry.label, CanonicalEntry.canonical_key,
                   CanonicalEntry.aliases, KnowledgeUnitEmbedding.embedding)
            .join(CanonicalMember, CanonicalMember.entry_id == CanonicalEntry.id)
            .join(KnowledgeUnitEmbedding, (KnowledgeUnitEmbedding.unit_id == CanonicalMember.unit_id)
                  & (KnowledgeUnitEmbedding.model_key == model_key))
            .where(CanonicalEntry.scope == "book", CanonicalMember.decision != MemberDecision.REJECTED)
        ).all()
        grouped: dict[uuid.UUID, list] = defaultdict(list)
        meta: dict[uuid.UUID, tuple] = {}
        for entry_id, book_id, label, key, aliases, vector in rows:
            grouped[entry_id].append(np.asarray(vector, dtype=float))
            meta[entry_id] = (book_id, label, key, frozenset(aliases or ()))
        vectors = []
        for entry_id, members in grouped.items():
            mean = np.mean(members, axis=0)
            norm = np.linalg.norm(mean)
            if norm > 0:
                book_id, label, key, aliases = meta[entry_id]
                vectors.append(EntryVector(entry_id, book_id, label, key, mean / norm, aliases))
        return sorted(vectors, key=lambda v: (str(v.book_id), v.label))

    def candidates(
        self, model_key: str, *, min_similarity: float = DEFAULT_MIN_SIMILARITY, per_entry: int = DEFAULT_PER_ENTRY
    ) -> tuple[list[Candidate], int]:
        """Candidate pairs across books, most similar first, and the number of entries considered."""
        entries = self.entry_vectors(model_key)
        by_book: dict[uuid.UUID, list[EntryVector]] = defaultdict(list)
        for entry in entries:
            by_book[entry.book_id].append(entry)
        books = sorted(by_book, key=str)
        found: dict[tuple[uuid.UUID, uuid.UUID], Candidate] = {}
        for i, first in enumerate(books):
            for second in books[i + 1 :]:
                left, right = by_book[first], by_book[second]
                scores = np.stack([e.vector for e in left]) @ np.stack([e.vector for e in right]).T
                keep: set[tuple[int, int]] = set()
                for row in range(len(left)):
                    keep.update((row, col) for col in np.argsort(-scores[row])[:per_entry] if scores[row, col] >= min_similarity)
                for col in range(len(right)):
                    keep.update((row, col) for row in np.argsort(-scores[:, col])[:per_entry] if scores[row, col] >= min_similarity)
                keep.update(
                    (row, col) for row, a in enumerate(left) for col, b in enumerate(right) if name_match(a, b)
                )
                for row, col in keep:
                    a, b, _ = _ordered(left[row], right[col])
                    found[(a.entry_id, b.entry_id)] = Candidate(a, b, round(float(scores[row, col]), 4))
        return sorted(found.values(), key=lambda c: -c.similarity), len(entries)

    # -- suggesting ------------------------------------------------------------------------------------

    def _summary(self, entry: EntryVector, books: dict[uuid.UUID, str]) -> IdeaSummary:
        units = self.session.execute(
            select(KnowledgeUnit.title, KnowledgeUnit.content, KnowledgeUnit.knowledge_type)
            .join(CanonicalMember, CanonicalMember.unit_id == KnowledgeUnit.id)
            .where(CanonicalMember.entry_id == entry.entry_id, CanonicalMember.decision != MemberDecision.REJECTED)
            .order_by(KnowledgeUnit.page_start.nulls_last(), KnowledgeUnit.title)
        ).all()
        types = sorted({u.knowledge_type for u in units})
        # One sample per knowledge type first, so a concept and its method both reach the model.
        samples, seen = [], set()
        for unit in units:
            if unit.knowledge_type not in seen:
                samples.append((unit.title, unit.content))
                seen.add(unit.knowledge_type)
        return IdeaSummary(entry.label, books.get(entry.book_id, "?"), types, samples)

    def suggest(
        self,
        model_key: str,
        judge: PairJudge | None = None,
        *,
        min_similarity: float = DEFAULT_MIN_SIMILARITY,
        per_entry: int = DEFAULT_PER_ENTRY,
        limit: int | None = None,
        progress: Callable[[int, int, Candidate, str], None] | None = None,
    ) -> LinkReport:
        candidates, entries = self.candidates(model_key, min_similarity=min_similarity, per_entry=per_entry)
        report = LinkReport(entries=entries, candidates=len(candidates))
        existing = set(self.session.execute(select(CanonicalLink.source_entry_id, CanonicalLink.target_entry_id)).all())
        books = dict(self.session.execute(select(Book.id, Book.title)).all())
        todo = [c for c in candidates if (c.a.entry_id, c.b.entry_id) not in existing]
        report.already_linked = len(candidates) - len(todo)
        judged_calls = 0
        consecutive_failures = 0
        for index, candidate in enumerate(todo, start=1):
            if candidate.name_match:
                reason = ("Both books use the same name." if candidate.name_match == MatchMethod.EXACT_KEY
                          else "One book's acronym for the idea is the other book's name for it.")
                self._store(candidate, LinkRelation.SAME, candidate.name_match, reason, None, None)
                report.linked_by_rule += 1
                report.by_relation["same"] = report.by_relation.get("same", 0) + 1
                outcome = "same (same name)"
            elif judge is None or (limit is not None and judged_calls >= limit):
                report.awaiting_model += 1
                outcome = "awaiting a model check"
            else:
                judged_calls += 1
                try:
                    verdict = judge.judge(self._summary(candidate.a, books), self._summary(candidate.b, books))
                except PairJudgeError as exc:
                    report.failed += 1
                    consecutive_failures += 1
                    if len(report.errors) < 20:
                        report.errors.append(str(exc))
                    logger.warning("Could not judge %s / %s: %s", candidate.a.label, candidate.b.label, exc)
                    outcome = "failed"
                    if consecutive_failures >= _STOP_AFTER_CONSECUTIVE_FAILURES:
                        report.stopped_early = True  # e.g. the model refuses every request: stop paying for nothing
                        if progress:
                            progress(index, len(todo), candidate, outcome)
                        break
                else:
                    consecutive_failures = 0
                    self._store(candidate, verdict.relation, MatchMethod.LLM, verdict.reason, verdict.model, PROMPT_VERSION)
                    report.judged += 1
                    report.by_relation[verdict.relation.value] = report.by_relation.get(verdict.relation.value, 0) + 1
                    report.input_tokens += verdict.input_tokens or 0
                    report.output_tokens += verdict.output_tokens or 0
                    outcome = verdict.relation.value
                self.session.commit()
            if progress:
                progress(index, len(todo), candidate, outcome)
        self.session.commit()
        return report

    def _store(self, candidate: Candidate, relation: LinkRelation, method: MatchMethod, reason: str | None,
               model: str | None, prompt_version: str | None) -> None:
        self.session.add(
            CanonicalLink(
                source_entry_id=candidate.a.entry_id, source_book_id=candidate.a.book_id,
                target_entry_id=candidate.b.entry_id, target_book_id=candidate.b.book_id,
                relation=relation, match_method=method, similarity=candidate.similarity, reason=reason,
                judged_by_model=model, prompt_version=prompt_version, decision=MemberDecision.SUGGESTED,
            )
        )

    # -- reading and deciding --------------------------------------------------------------------------

    def links(self, *, relations: frozenset[str] = frozenset(), decisions: frozenset[str] = frozenset()) -> list[LinkView]:
        source, target = CanonicalEntry.__table__.alias("source"), CanonicalEntry.__table__.alias("target")
        source_book, target_book = Book.__table__.alias("source_book"), Book.__table__.alias("target_book")
        query = (
            select(CanonicalLink, source.c.label, source_book.c.title, target.c.label, target_book.c.title)
            .join(source, source.c.id == CanonicalLink.source_entry_id)
            .join(target, target.c.id == CanonicalLink.target_entry_id)
            .join(source_book, source_book.c.id == CanonicalLink.source_book_id)
            .join(target_book, target_book.c.id == CanonicalLink.target_book_id)
            .order_by(CanonicalLink.similarity.desc().nulls_last())
        )
        if relations:
            query = query.where(CanonicalLink.relation.in_(relations))
        if decisions:
            query = query.where(CanonicalLink.decision.in_(decisions))
        return [
            LinkView(link.id, link.relation, link.match_method, link.similarity, link.reason, link.judged_by_model,
                     link.decision, s_label, s_book, t_label, t_book)
            for link, s_label, s_book, t_label, t_book in self.session.execute(query)
        ]

    def decide(self, link_id: uuid.UUID, decision: MemberDecision, reviewer: str | None = None) -> None:
        link = self.session.get(CanonicalLink, link_id)
        if link is None:
            raise LookupError("This link no longer exists.")
        decision = MemberDecision(decision)
        link.decision = decision
        link.decided_at = None if decision == MemberDecision.SUGGESTED else utcnow()
        link.decided_by = None if decision == MemberDecision.SUGGESTED else (reviewer or None)
        self.session.commit()

    def shared_ideas(self) -> list[list[uuid.UUID]]:
        """Groups of entries (from two or more books) joined by non-rejected `same` links, largest first."""
        pairs = self.session.execute(
            select(CanonicalLink.source_entry_id, CanonicalLink.target_entry_id).where(
                CanonicalLink.relation == LinkRelation.SAME, CanonicalLink.decision != MemberDecision.REJECTED
            )
        ).all()
        parent: dict[uuid.UUID, uuid.UUID] = {}

        def root(node: uuid.UUID) -> uuid.UUID:
            parent.setdefault(node, node)
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        for a, b in pairs:
            parent[root(a)] = root(b)
        groups: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for node in list(parent):
            groups[root(node)].append(node)
        return sorted((sorted(g, key=str) for g in groups.values()), key=lambda g: (-len(g), str(g[0])))
