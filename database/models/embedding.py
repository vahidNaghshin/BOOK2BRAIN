"""Phase 3: vector embeddings of knowledge units, for similarity and retrieval.

One row per (unit, embedding model). `model_key` names the provider, model and dimension together, because
vectors from different models (or the same model at another size) cannot be compared; changing the model adds
rows instead of overwriting. `content_hash` is the hash of the text that was embedded, so a unit whose text
changes is re-embedded and an unchanged one is skipped.

The column is an untyped `vector` so several models can live side by side; the dimension is checked against
`dimension`. At the current size (hundreds of units per book) an exact scan is fast; an HNSW index per model
(on `embedding::vector(n)` with `WHERE model_key = ...`) can be added when books reach tens of thousands of units.
"""

from __future__ import annotations

import uuid

from pgvector.sqlalchemy import Vector
from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class KnowledgeUnitEmbedding(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "knowledge_unit_embeddings"

    unit_id: Mapped[uuid.UUID] = mapped_column()
    book_id: Mapped[uuid.UUID] = mapped_column()
    # "<provider>:<model id>@<dimension>", e.g. "bedrock:amazon.titan-embed-text-v2:0@1024".
    model_key: Mapped[str] = mapped_column(String(200))
    dimension: Mapped[int] = mapped_column(Integer)
    content_hash: Mapped[str] = mapped_column(String(64))
    embedding: Mapped[list[float]] = mapped_column(Vector())
    input_tokens: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        ForeignKeyConstraint(
            ["unit_id", "book_id"],
            ["knowledge_units.id", "knowledge_units.book_id"],
            ondelete="CASCADE",
            name="fk_knowledge_unit_embeddings_unit_book",
        ),
        UniqueConstraint("unit_id", "model_key", name="uq_knowledge_unit_embeddings_unit_model"),
        Index("ix_knowledge_unit_embeddings_book_model", "book_id", "model_key"),
        CheckConstraint("dimension > 0", name="dimension_positive"),
        CheckConstraint("vector_dims(embedding) = dimension", name="dimension_matches"),
        CheckConstraint("length(content_hash) = 64", name="content_hash_is_sha256"),
        CheckConstraint("input_tokens IS NULL OR input_tokens >= 0", name="input_tokens_non_negative"),
    )
