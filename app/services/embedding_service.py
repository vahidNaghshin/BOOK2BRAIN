"""Embedding the knowledge units of a book, and finding similar units (Phase 3, step 3).

`embed_book` is idempotent and resumable: a unit whose text was already embedded with the same model is
skipped (matched by content hash), a unit whose text changed is embedded again, and work is committed in
batches so an interruption loses at most one batch. A unit that fails is reported and left for the next run.
Units are never changed.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.embeddings.providers import EmbeddingError, EmbeddingProvider
from database.models import Book, KnowledgeUnit, KnowledgeUnitEmbedding

logger = logging.getLogger(__name__)

BATCH_SIZE = 25
_STOP_AFTER_CONSECUTIVE_FAILURES = 5


def embedding_text(knowledge_type: str, title: str, content: str, summary: str | None = None) -> str:
    """What is embedded for a unit: its type and title, then its summary and content. Quotes are not included,
    so the vector says what the unit claims, not how the book worded the passage."""
    parts = [f"{knowledge_type}: {' '.join(title.split())}"]
    if summary and summary.strip() and summary.strip() != content.strip():
        parts.append(" ".join(summary.split()))
    parts.append(" ".join(content.split()))
    return "\n".join(parts)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass
class EmbeddingReport:
    model_key: str
    units: int = 0
    embedded: int = 0  # new vectors
    refreshed: int = 0  # the unit's text had changed
    unchanged: int = 0
    failed: int = 0
    input_tokens: int = 0
    errors: list[str] = field(default_factory=list)
    stopped_early: bool = False


@dataclass(frozen=True)
class Neighbour:
    unit_id: uuid.UUID
    book_id: uuid.UUID
    title: str
    knowledge_type: str
    similarity: float  # cosine similarity, 1.0 = same direction


class EmbeddingService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def pending(self, book_id: uuid.UUID, model_key: str, limit: int | None = None) -> tuple[int, int]:
        """(units that need a vector, characters to send), at most `limit` units: for an estimate before calling
        the model. The same units, in the same order, as `embed_book` would take."""
        units, existing = self._load(book_id, model_key)
        texts = [text for unit_id, text in units if existing.get(unit_id) != content_hash(text)][:limit]
        return len(texts), sum(len(t) for t in texts)

    def _load(self, book_id: uuid.UUID, model_key: str) -> tuple[list[tuple[uuid.UUID, str]], dict[uuid.UUID, str]]:
        rows = self.session.execute(
            select(KnowledgeUnit.id, KnowledgeUnit.knowledge_type, KnowledgeUnit.title, KnowledgeUnit.content, KnowledgeUnit.summary)
            .where(KnowledgeUnit.book_id == book_id)
            .order_by(KnowledgeUnit.page_start.nulls_last(), KnowledgeUnit.id)
        ).all()
        units = [(row.id, embedding_text(row.knowledge_type, row.title, row.content, row.summary)) for row in rows]
        existing = dict(
            self.session.execute(
                select(KnowledgeUnitEmbedding.unit_id, KnowledgeUnitEmbedding.content_hash).where(
                    KnowledgeUnitEmbedding.book_id == book_id, KnowledgeUnitEmbedding.model_key == model_key
                )
            ).all()
        )
        return units, existing

    def embed_book(
        self,
        book_id: uuid.UUID,
        provider: EmbeddingProvider,
        *,
        limit: int | None = None,
        progress: Callable[[int, int], None] | None = None,
    ) -> EmbeddingReport:
        if self.session.get(Book, book_id) is None:
            raise EmbeddingError("The book no longer exists.")
        model = provider.model
        report = EmbeddingReport(model.key)
        units, existing = self._load(book_id, model.key)
        report.units = len(units)
        todo = [(unit_id, text) for unit_id, text in units if existing.get(unit_id) != content_hash(text)]
        report.unchanged = len(units) - len(todo)
        if limit is not None:
            todo = todo[:limit]

        consecutive = 0
        for done, (unit_id, text) in enumerate(todo, start=1):
            try:
                result = provider.embed(text)
            except EmbeddingError as exc:
                report.failed += 1
                consecutive += 1
                if len(report.errors) < 20:
                    report.errors.append(str(exc))
                logger.warning("Could not embed unit %s: %s", unit_id, exc)
                if consecutive >= _STOP_AFTER_CONSECUTIVE_FAILURES:
                    report.stopped_early = True  # e.g. expired credentials: no point in trying every unit
                    break
                continue
            consecutive = 0
            digest = content_hash(text)
            row = self.session.scalar(
                select(KnowledgeUnitEmbedding).where(
                    KnowledgeUnitEmbedding.unit_id == unit_id, KnowledgeUnitEmbedding.model_key == model.key
                )
            )
            if row is None:
                self.session.add(
                    KnowledgeUnitEmbedding(
                        unit_id=unit_id, book_id=book_id, model_key=model.key, dimension=model.dimensions,
                        content_hash=digest, embedding=result.vector, input_tokens=result.input_tokens,
                    )
                )
                report.embedded += 1
            else:
                row.content_hash, row.embedding, row.input_tokens = digest, result.vector, result.input_tokens
                report.refreshed += 1
            report.input_tokens += result.input_tokens or 0
            if done % BATCH_SIZE == 0:
                self.session.commit()
            if progress:
                progress(done, len(todo))
        self.session.commit()
        return report

    def coverage(self, book_id: uuid.UUID, model_key: str) -> tuple[int, int]:
        """(units with a vector for this model, all units of the book)."""
        embedded = self.session.scalar(
            select(func.count()).select_from(KnowledgeUnitEmbedding).where(
                KnowledgeUnitEmbedding.book_id == book_id, KnowledgeUnitEmbedding.model_key == model_key
            )
        )
        total = self.session.scalar(select(func.count()).where(KnowledgeUnit.book_id == book_id))
        return embedded or 0, total or 0

    def neighbours(
        self, unit_id: uuid.UUID, model_key: str, *, k: int = 10, same_book: bool | None = None
    ) -> list[Neighbour]:
        """The units whose vectors are closest to this unit's (cosine), excluding itself.

        `same_book`: True for this unit's book only, False for other books only, None for all books.
        """
        own = self.session.scalar(
            select(KnowledgeUnitEmbedding).where(
                KnowledgeUnitEmbedding.unit_id == unit_id, KnowledgeUnitEmbedding.model_key == model_key
            )
        )
        if own is None:
            return []
        return self.nearest(own.embedding, model_key, k=k, exclude=unit_id,
                            book_id=own.book_id if same_book else None,
                            other_than_book=own.book_id if same_book is False else None)

    def nearest(
        self,
        vector: list[float],
        model_key: str,
        *,
        k: int = 10,
        exclude: uuid.UUID | None = None,
        book_id: uuid.UUID | None = None,
        other_than_book: uuid.UUID | None = None,
    ) -> list[Neighbour]:
        distance = KnowledgeUnitEmbedding.embedding.cosine_distance(vector)
        query = (
            select(KnowledgeUnit.id, KnowledgeUnit.book_id, KnowledgeUnit.title, KnowledgeUnit.knowledge_type, distance.label("distance"))
            .join(KnowledgeUnit, KnowledgeUnit.id == KnowledgeUnitEmbedding.unit_id)
            .where(KnowledgeUnitEmbedding.model_key == model_key)
            .order_by(distance)
            .limit(k)
        )
        if exclude is not None:
            query = query.where(KnowledgeUnitEmbedding.unit_id != exclude)
        if book_id is not None:
            query = query.where(KnowledgeUnitEmbedding.book_id == book_id)
        if other_than_book is not None:
            query = query.where(KnowledgeUnitEmbedding.book_id != other_than_book)
        return [
            Neighbour(row.id, row.book_id, row.title, row.knowledge_type, round(1.0 - float(row.distance), 4))
            for row in self.session.execute(query)
        ]
