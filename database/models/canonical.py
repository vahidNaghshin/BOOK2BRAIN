"""Phase 3: canonical entries, the layer that groups knowledge units naming the same idea.

Grouping never changes or merges a unit. An entry is a separate row; a unit joins it through a member row
that says how the match was found and whether a person has confirmed it. A unit belongs to at most one
book-level entry. A rejected membership is kept, so the grouping job does not suggest it again.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

# These must match app.knowledge.types (a test enforces it).
CANONICAL_SCOPES = ("book", "library")
MATCH_METHODS = ("exact_key", "alias", "embedding", "llm", "manual")
MEMBER_DECISIONS = ("suggested", "confirmed", "rejected")


def _in_list(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class CanonicalEntry(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One idea as named across the units of a book (scope `book`) or, later, across books (`library`)."""

    __tablename__ = "canonical_entries"

    scope: Mapped[str] = mapped_column(String(10), default="book", server_default="book")
    book_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"))
    # The grouping key (app.knowledge.normalise) and the version of the rules that produced it.
    canonical_key: Mapped[str] = mapped_column(String(500))
    key_version: Mapped[int] = mapped_column(Integer)
    # The name shown for the entry: the members' most common title. Never written back to a unit.
    label: Mapped[str] = mapped_column(String(500))
    # Acronyms the book defines for this idea, e.g. ["ebm"].
    aliases: Mapped[list[str]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    description: Mapped[str | None] = mapped_column(Text)

    # Read-only: members reference (entry, book) and the ids are set explicitly, as for relationships.
    members: Mapped[list[CanonicalMember]] = relationship(
        primaryjoin="CanonicalEntry.id == CanonicalMember.entry_id",
        foreign_keys="[CanonicalMember.entry_id]",
        viewonly=True,
    )

    __table_args__ = (
        UniqueConstraint("scope", "book_id", "canonical_key", name="uq_canonical_entries_scope_book_key"),
        # Lets members reference (entry, book) so an entry and its units are guaranteed to share a book.
        UniqueConstraint("id", "book_id", name="uq_canonical_entries_id_book_id"),
        Index("ix_canonical_entries_book_id", "book_id"),
        CheckConstraint(_in_list("scope", CANONICAL_SCOPES), name="scope_valid"),
        CheckConstraint("(scope = 'book') = (book_id IS NOT NULL)", name="book_scope_has_book"),
        CheckConstraint("length(btrim(canonical_key)) > 0", name="key_not_blank"),
        CheckConstraint("length(btrim(label)) > 0", name="label_not_blank"),
        CheckConstraint("key_version >= 1", name="key_version_positive"),
        CheckConstraint("jsonb_typeof(aliases) = 'array'", name="aliases_is_array"),
    )


class CanonicalMember(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A knowledge unit's place in a book-level canonical entry."""

    __tablename__ = "canonical_members"

    entry_id: Mapped[uuid.UUID] = mapped_column()
    book_id: Mapped[uuid.UUID] = mapped_column()
    unit_id: Mapped[uuid.UUID] = mapped_column()
    match_method: Mapped[str] = mapped_column(String(20))
    # Similarity for model-based matches; empty for rule-based ones.
    score: Mapped[float | None] = mapped_column(Float)
    decision: Mapped[str] = mapped_column(String(10), default="suggested", server_default="suggested")
    decided_by: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))

    entry: Mapped[CanonicalEntry] = relationship(
        primaryjoin="CanonicalMember.entry_id == CanonicalEntry.id",
        foreign_keys="[CanonicalMember.entry_id]",
        viewonly=True,
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["entry_id", "book_id"],
            ["canonical_entries.id", "canonical_entries.book_id"],
            ondelete="CASCADE",
            name="fk_canonical_members_entry_book",
        ),
        ForeignKeyConstraint(
            ["unit_id", "book_id"],
            ["knowledge_units.id", "knowledge_units.book_id"],
            ondelete="CASCADE",
            name="fk_canonical_members_unit_book",
        ),
        UniqueConstraint("unit_id", name="uq_canonical_members_unit_id"),
        Index("ix_canonical_members_entry_id", "entry_id"),
        Index("ix_canonical_members_book_decision", "book_id", "decision"),
        CheckConstraint(_in_list("match_method", MATCH_METHODS), name="match_method_valid"),
        CheckConstraint(_in_list("decision", MEMBER_DECISIONS), name="decision_valid"),
        CheckConstraint("score IS NULL OR (score >= 0 AND score <= 1)", name="score_range"),
        CheckConstraint("(decision = 'suggested') = (decided_at IS NULL)", name="decision_has_time"),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_is_object"),
    )


# These must match app.knowledge.types (a test enforces it).
LINK_RELATIONS = ("same", "broader", "narrower", "related", "different")


class CanonicalLink(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A judged relation between two book-level entries of *different* books (Phase 3, step 6).

    Read as "source <relation> target": `broader` means the source is the more general idea. Each pair is stored
    once, with the smaller entry id as the source, so a pair cannot be judged twice in opposite directions.
    `different` verdicts are kept too, so a pair the model already rejected is not sent again.

    Entries of the same idea across books are the connected components of the non-rejected `same` links; they are
    computed when read, so they never fall out of step with the links.
    """

    __tablename__ = "canonical_links"

    source_entry_id: Mapped[uuid.UUID] = mapped_column()
    source_book_id: Mapped[uuid.UUID] = mapped_column()
    target_entry_id: Mapped[uuid.UUID] = mapped_column()
    target_book_id: Mapped[uuid.UUID] = mapped_column()
    relation: Mapped[str] = mapped_column(String(10))
    match_method: Mapped[str] = mapped_column(String(20))
    # Cosine similarity of the two entries' mean unit vectors, when known.
    similarity: Mapped[float | None] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(Text)
    # The model and prompt that judged the pair (empty for rule-based links).
    judged_by_model: Mapped[str | None] = mapped_column(String(200))
    prompt_version: Mapped[str | None] = mapped_column(String(20))
    decision: Mapped[str] = mapped_column(String(10), default="suggested", server_default="suggested")
    decided_by: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_entry_id", "source_book_id"],
            ["canonical_entries.id", "canonical_entries.book_id"],
            ondelete="CASCADE",
            name="fk_canonical_links_source_entry",
        ),
        ForeignKeyConstraint(
            ["target_entry_id", "target_book_id"],
            ["canonical_entries.id", "canonical_entries.book_id"],
            ondelete="CASCADE",
            name="fk_canonical_links_target_entry",
        ),
        UniqueConstraint("source_entry_id", "target_entry_id", name="uq_canonical_links_pair"),
        Index("ix_canonical_links_target_entry_id", "target_entry_id"),
        Index("ix_canonical_links_relation_decision", "relation", "decision"),
        CheckConstraint("source_entry_id < target_entry_id", name="pair_in_order"),
        CheckConstraint("source_book_id <> target_book_id", name="across_books"),
        CheckConstraint(_in_list("relation", LINK_RELATIONS), name="relation_valid"),
        CheckConstraint(_in_list("match_method", MATCH_METHODS), name="match_method_valid"),
        CheckConstraint(_in_list("decision", MEMBER_DECISIONS), name="decision_valid"),
        CheckConstraint("similarity IS NULL OR (similarity >= -1 AND similarity <= 1)", name="similarity_range"),
        CheckConstraint("(decision = 'suggested') = (decided_at IS NULL)", name="decision_has_time"),
        CheckConstraint("jsonb_typeof(details) = 'object'", name="details_is_object"),
    )
