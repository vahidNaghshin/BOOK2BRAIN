"""Semantic search over knowledge units (Phase 3, step 4).

A question is embedded with the same model as the units and compared by cosine similarity. Hits are then
grouped by their canonical entry (step 2), so the same idea extracted as a concept, a principle and a method
comes back as one result that lists the units it matched and says how many more belong to it. A unit whose
membership was rejected, or that has no entry, is a result of its own. Every hit carries its provenance: book,
chapter, section, pages and the quoted excerpt.

Read only. Nothing here changes knowledge, groups or vectors.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from app.embeddings.providers import EmbeddingProvider
from app.knowledge.types import MemberDecision
from database.models import Book, CanonicalEntry, CanonicalMember, KnowledgeUnit, KnowledgeUnitEmbedding

# How many nearest units to read for each result asked for: enough that grouping still fills the page.
_CANDIDATES_PER_RESULT = 5
_MIN_CANDIDATES = 50


@dataclass(frozen=True)
class SearchFilter:
    """Empty collections mean "all"."""

    book_ids: frozenset[uuid.UUID] = frozenset()
    knowledge_types: frozenset[str] = frozenset()
    review_statuses: frozenset[str] = frozenset()
    source_statuses: frozenset[str] = frozenset()
    min_similarity: float = 0.0


@dataclass(frozen=True)
class UnitHit:
    unit_id: uuid.UUID
    book_id: uuid.UUID
    book_title: str
    knowledge_type: str
    title: str
    content: str
    similarity: float
    page_start: int | None
    page_end: int | None
    chapter: str | None
    section: str | None
    excerpt: str | None
    excerpt_is_quote: bool
    source_status: str
    review_status: str
    document_id: uuid.UUID | None = None
    passage_id: uuid.UUID | None = None  # the primary source passage, if it still has the id it had at extraction


def _as_uuid(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


@dataclass
class SearchResult:
    """One idea: the best-matching units of a canonical entry, or a single ungrouped unit."""

    entry_id: uuid.UUID | None
    label: str
    canonical_key: str | None
    hits: list[UnitHit] = field(default_factory=list)
    other_members: int = 0  # units of the entry that did not match closely enough to be listed

    @property
    def score(self) -> float:
        return self.hits[0].similarity

    @property
    def book_title(self) -> str:
        return self.hits[0].book_title

    @property
    def knowledge_types(self) -> list[str]:
        return sorted({hit.knowledge_type for hit in self.hits})


def _primary_source(snapshot: list[dict[str, Any]] | None) -> dict[str, Any]:
    if not snapshot:
        return {}
    return next((s for s in snapshot if s.get("role") == "primary"), snapshot[0])


class SearchService:
    def __init__(self, session: Session, provider: EmbeddingProvider | None = None) -> None:
        self.session = session
        self.provider = provider

    def search(self, query: str, filters: SearchFilter | None = None, *, k: int = 10) -> list[SearchResult]:
        """Embed the question with the provider's model and search. Raises EmbeddingError if that fails."""
        if self.provider is None:
            raise ValueError("A provider is needed to embed the question.")
        vector = self.provider.embed(query).vector
        return self.search_vector(vector, self.provider.model.key, filters, k=k)

    def search_vector(
        self, vector: list[float], model_key: str, filters: SearchFilter | None = None, *, k: int = 10
    ) -> list[SearchResult]:
        filters = filters or SearchFilter()
        distance = KnowledgeUnitEmbedding.embedding.cosine_distance(vector)
        query = (
            select(KnowledgeUnit, Book.title, CanonicalEntry, distance.label("distance"))
            .join(KnowledgeUnitEmbedding, KnowledgeUnitEmbedding.unit_id == KnowledgeUnit.id)
            .join(Book, Book.id == KnowledgeUnit.book_id)
            .outerjoin(
                CanonicalMember,
                and_(CanonicalMember.unit_id == KnowledgeUnit.id, CanonicalMember.decision != MemberDecision.REJECTED),
            )
            .outerjoin(CanonicalEntry, CanonicalEntry.id == CanonicalMember.entry_id)
            .where(KnowledgeUnitEmbedding.model_key == model_key)
            .order_by(distance, KnowledgeUnit.id)
            .limit(max(k * _CANDIDATES_PER_RESULT, _MIN_CANDIDATES))
        )
        if filters.book_ids:
            query = query.where(KnowledgeUnit.book_id.in_(filters.book_ids))
        if filters.knowledge_types:
            query = query.where(KnowledgeUnit.knowledge_type.in_(filters.knowledge_types))
        if filters.review_statuses:
            query = query.where(KnowledgeUnit.review_status.in_(filters.review_statuses))
        if filters.source_statuses:
            query = query.where(KnowledgeUnit.source_status.in_(filters.source_statuses))
        if filters.min_similarity > 0:
            query = query.where(distance <= 1.0 - filters.min_similarity)

        results: dict[uuid.UUID, SearchResult] = {}
        for unit, book_title, entry, unit_distance in self.session.execute(query):
            group = entry.id if entry is not None else unit.id
            result = results.get(group)
            if result is None:
                if len(results) >= k:
                    # The first idea that does not fit ends the page: each group lists its units that are closer
                    # than it, and the rest of the group is counted in `other_members`.
                    break
                result = results[group] = SearchResult(
                    entry.id if entry else None, entry.label if entry else unit.title, entry.canonical_key if entry else None
                )
            source = _primary_source(unit.source_snapshot)
            pages = source.get("pages") or [unit.page_start, unit.page_end]
            result.hits.append(
                UnitHit(
                    unit_id=unit.id, book_id=unit.book_id, book_title=book_title, knowledge_type=unit.knowledge_type,
                    title=unit.title, content=unit.content, similarity=round(1.0 - float(unit_distance), 4),
                    page_start=pages[0] if pages else None, page_end=pages[-1] if pages else None,
                    chapter=source.get("chapter"), section=source.get("section"), excerpt=source.get("excerpt"),
                    excerpt_is_quote=bool(source.get("excerpt_is_quote")), source_status=unit.source_status,
                    review_status=unit.review_status, document_id=unit.document_id,
                    passage_id=_as_uuid(source.get("passage_id")),
                )
            )

        entry_ids = [r.entry_id for r in results.values() if r.entry_id is not None]
        if entry_ids:
            sizes = dict(
                self.session.execute(
                    select(CanonicalMember.entry_id, func.count())
                    .where(CanonicalMember.entry_id.in_(entry_ids), CanonicalMember.decision != MemberDecision.REJECTED)
                    .group_by(CanonicalMember.entry_id)
                ).all()
            )
            for result in results.values():
                if result.entry_id is not None:
                    result.other_members = max(sizes.get(result.entry_id, 0) - len(result.hits), 0)
        return list(results.values())

    def coverage(self, model_key: str) -> list[tuple[uuid.UUID, str, int, int]]:
        """(book id, title, units with a vector for the model, all units) for every book."""
        embedded = dict(
            self.session.execute(
                select(KnowledgeUnitEmbedding.book_id, func.count())
                .where(KnowledgeUnitEmbedding.model_key == model_key)
                .group_by(KnowledgeUnitEmbedding.book_id)
            ).all()
        )
        totals = self.session.execute(
            select(Book.id, Book.title, func.count(KnowledgeUnit.id))
            .outerjoin(KnowledgeUnit, KnowledgeUnit.book_id == Book.id)
            .group_by(Book.id, Book.title)
            .order_by(Book.title)
        ).all()
        return [(book_id, title, embedded.get(book_id, 0), total) for book_id, title, total in totals]
