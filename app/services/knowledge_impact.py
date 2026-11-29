"""What extracted knowledge a destructive document operation would touch.

Passages are regenerable, but knowledge units point at them: replacing the passages of a document
removes every source link (quote, character range, verification) of the knowledge extracted from
it, and deleting the document removes the knowledge itself. The services that do either ask here
first, so the loss is never silent.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.repositories.extraction_repository import ExtractionRepository
from database.models import (
    Document,
    KnowledgeRelationshipPassage,
    KnowledgeUnit,
    KnowledgeUnitPassage,
    Passage,
)
from database.models.base import utcnow


@dataclass(frozen=True)
class KnowledgeImpact:
    """Knowledge that depends on one document."""

    units: int  # knowledge units extracted from the document
    reviewed_units: int  # of those, units a person has already approved, rejected or sent back
    linked_units: int  # units with at least one source link to a passage of the document
    source_links: int  # unit-to-passage and relationship-to-passage links to those passages
    extraction_active: bool  # an extraction run of the book is pending or processing right now

    @property
    def has_knowledge(self) -> bool:
        return self.units > 0

    @property
    def has_source_links(self) -> bool:
        return self.source_links > 0

    def describe_links(self) -> str:
        """'12 knowledge units (3 already reviewed)', for messages about losing source links."""
        return _describe(self.linked_units, self.reviewed_units)

    def describe_units(self) -> str:
        """The same for messages about losing the units themselves."""
        return _describe(self.units, self.reviewed_units)


def _describe(units: int, reviewed: int) -> str:
    text = f"{units} knowledge unit{'' if units == 1 else 's'}"
    return f"{text} ({reviewed} already reviewed)" if reviewed else text


def knowledge_impact(session: Session, document_id: uuid.UUID) -> KnowledgeImpact:
    """Count the knowledge that depends on `document_id`. Read-only."""
    # Imported here: the extraction service is heavy and the timeout is patched in tests.
    from app.services import knowledge_extraction_service as extraction

    def count(query) -> int:
        return session.scalar(query) or 0

    passages = select(Passage.id).where(Passage.document_id == document_id)
    units = count(select(func.count()).select_from(KnowledgeUnit).where(KnowledgeUnit.document_id == document_id))
    reviewed = count(
        select(func.count())
        .select_from(KnowledgeUnit)
        .where(KnowledgeUnit.document_id == document_id, KnowledgeUnit.review_status != "unreviewed")
    )
    unit_links = count(
        select(func.count()).select_from(KnowledgeUnitPassage).where(KnowledgeUnitPassage.passage_id.in_(passages))
    )
    linked_units = count(
        select(func.count(func.distinct(KnowledgeUnitPassage.knowledge_unit_id))).where(
            KnowledgeUnitPassage.passage_id.in_(passages)
        )
    )
    relationship_links = count(
        select(func.count())
        .select_from(KnowledgeRelationshipPassage)
        .where(KnowledgeRelationshipPassage.passage_id.in_(passages))
    )
    book_id = session.scalar(select(Document.book_id).where(Document.id == document_id))
    active = book_id is not None and ExtractionRepository(session).has_active_run(
        book_id, utcnow() - extraction.ACTIVE_RUN_TIMEOUT
    )
    return KnowledgeImpact(
        units=units,
        reviewed_units=reviewed,
        linked_units=linked_units,
        source_links=unit_links + relationship_links,
        extraction_active=active,
    )
