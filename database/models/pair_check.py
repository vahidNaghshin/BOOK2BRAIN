"""Phase 3, step 7: which pairs of units of a book a model has already judged for a relationship.

One row per pair (stored with the smaller unit id first), whatever the verdict: a relationship type, `none`, or
`not_allowed` when the model proposed a type the two knowledge types cannot have. The relationship itself lives in
knowledge_relationships; this table only remembers the question was asked, so a pair is never paid for twice.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Float, ForeignKey, ForeignKeyConstraint, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from database.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class UnitPairCheck(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "unit_pair_checks"

    book_id: Mapped[uuid.UUID] = mapped_column()
    first_unit_id: Mapped[uuid.UUID] = mapped_column()
    second_unit_id: Mapped[uuid.UUID] = mapped_column()
    similarity: Mapped[float | None] = mapped_column(Float)
    # A relationship type, "none", or "not_allowed".
    verdict: Mapped[str] = mapped_column(String(20))
    relationship_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("knowledge_relationships.id", ondelete="SET NULL"), index=True
    )
    reason: Mapped[str | None] = mapped_column(Text)
    judged_by_model: Mapped[str | None] = mapped_column(String(200))
    prompt_version: Mapped[str] = mapped_column(String(20))

    __table_args__ = (
        ForeignKeyConstraint(
            ["first_unit_id", "book_id"], ["knowledge_units.id", "knowledge_units.book_id"],
            ondelete="CASCADE", name="fk_unit_pair_checks_first_unit",
        ),
        ForeignKeyConstraint(
            ["second_unit_id", "book_id"], ["knowledge_units.id", "knowledge_units.book_id"],
            ondelete="CASCADE", name="fk_unit_pair_checks_second_unit",
        ),
        UniqueConstraint("first_unit_id", "second_unit_id", name="uq_unit_pair_checks_pair"),
        Index("ix_unit_pair_checks_book_verdict", "book_id", "verdict"),
        CheckConstraint("first_unit_id < second_unit_id", name="pair_in_order"),
        CheckConstraint("length(btrim(verdict)) > 0", name="verdict_not_blank"),
        CheckConstraint("similarity IS NULL OR (similarity >= -1 AND similarity <= 1)", name="similarity_range"),
    )
