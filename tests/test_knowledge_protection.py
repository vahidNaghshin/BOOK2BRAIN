"""Extracted knowledge is never lost silently: replacing passages or deleting a document says what is at stake.

Passages are regenerable and knowledge units cite them, so replacing the passages removes the units' source
links. The services refuse that unless the caller confirms it, and refuse it outright while an extraction
run is active.
"""

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.config import Settings
from app.services.document_service import DocumentService
from app.services.errors import KnowledgeAtRiskError, ProcessingNotAllowedError, StructureNotAllowedError
from app.services.knowledge_impact import knowledge_impact
from app.services.structure_service import StructureService
from app.structure.segmentation import SegmentationConfig
from database.models import (
    Document,
    ExtractionRun,
    KnowledgeUnit,
    KnowledgeUnitPassage,
    Passage,
)
from tests.structure_helpers import numbered_textbook, persist_document
from tests.ui_helpers import patch_ui


def count(session: Session, model) -> int:
    return session.scalar(select(func.count()).select_from(model)) or 0


def add_unit(session: Session, document: Document, *, title: str = "Entropy", review_status: str = "unreviewed") -> KnowledgeUnit:
    """A knowledge unit that cites the first passage of the document, with a quote."""
    passage = session.scalars(
        select(Passage).where(Passage.document_id == document.id).order_by(Passage.document_sequence)
    ).first()
    unit = KnowledgeUnit(
        book_id=document.book_id, document_id=document.id, knowledge_type="concept", title=title,
        content="A measure of disorder.", details={"name": title}, review_status=review_status,
    )
    session.add(unit)
    session.flush()
    session.add(
        KnowledgeUnitPassage(
            knowledge_unit_id=unit.id, passage_id=passage.id, position=0, role="primary", quote=passage.text[:20]
        )
    )
    session.commit()
    return unit


@pytest.fixture
def document(session: Session, settings: Settings) -> Document:
    """A processed book whose structure and passages exist."""
    stored = persist_document(session, numbered_textbook().build())
    StructureService(session, settings).detect_structure(stored.id)
    return stored


# -- what is at stake --------------------------------------------------------------------------


def test_a_document_without_knowledge_has_nothing_at_stake(session: Session, document: Document) -> None:
    impact = knowledge_impact(session, document.id)

    assert (impact.units, impact.source_links, impact.reviewed_units, impact.extraction_active) == (0, 0, 0, False)
    assert not impact.has_knowledge and not impact.has_source_links


def test_the_impact_counts_units_links_and_reviews(session: Session, document: Document) -> None:
    add_unit(session, document)
    add_unit(session, document, title="Second law", review_status="approved")

    impact = knowledge_impact(session, document.id)

    assert (impact.units, impact.linked_units, impact.source_links, impact.reviewed_units) == (2, 2, 2, 1)
    assert impact.describe_links() == "2 knowledge units (1 already reviewed)"


# -- replacing passages ------------------------------------------------------------------------


def test_structure_can_still_be_detected_again_when_no_knowledge_cites_it(
    session: Session, settings: Settings, document: Document
) -> None:
    before = count(session, Passage)

    StructureService(session, settings).detect_structure(document.id)
    StructureService(session, settings).regenerate_passages(document.id)

    assert count(session, Passage) == before


@pytest.mark.parametrize("action", ["detect", "regenerate"])
def test_replacing_cited_passages_is_refused_and_nothing_changes(
    session: Session, settings: Settings, document: Document, action: str
) -> None:
    add_unit(session, document, review_status="approved")
    passages = set(session.scalars(select(Passage.id)))
    service = StructureService(session, settings)

    with pytest.raises(KnowledgeAtRiskError, match="1 knowledge unit \\(1 already reviewed\\)") as error:
        if action == "detect":
            service.detect_structure(document.id)
        else:
            service.regenerate_passages(document.id, SegmentationConfig(target_tokens=200, min_tokens=100, max_tokens=300))

    assert error.value.impact.source_links == 1
    assert set(session.scalars(select(Passage.id))) == passages  # the same passages, not new ones
    assert count(session, KnowledgeUnitPassage) == 1


def test_the_refusal_is_a_structure_error_so_existing_callers_report_it(
    session: Session, settings: Settings, document: Document
) -> None:
    add_unit(session, document)

    with pytest.raises(StructureNotAllowedError):
        StructureService(session, settings).regenerate_passages(document.id)


@pytest.mark.parametrize("action", ["detect", "regenerate"])
def test_confirmed_replacement_goes_ahead_and_the_units_survive_without_links(
    session: Session, settings: Settings, document: Document, action: str
) -> None:
    unit = add_unit(session, document)
    service = StructureService(session, settings)

    if action == "detect":
        service.detect_structure(document.id, allow_knowledge_loss=True)
    else:
        service.regenerate_passages(document.id, allow_knowledge_loss=True)

    session.expire_all()
    assert session.get(KnowledgeUnit, unit.id) is not None
    assert count(session, KnowledgeUnitPassage) == 0
    assert count(session, Passage) > 0


def test_nothing_is_replaced_while_knowledge_is_being_extracted_even_when_confirmed(
    session: Session, settings: Settings, document: Document
) -> None:
    session.add(ExtractionRun(book_id=document.book_id, document_id=document.id, status="processing"))
    session.commit()
    passages = set(session.scalars(select(Passage.id)))

    with pytest.raises(StructureNotAllowedError, match="being extracted"):
        StructureService(session, settings).detect_structure(document.id, allow_knowledge_loss=True)
    with pytest.raises(StructureNotAllowedError, match="being extracted"):
        StructureService(session, settings).regenerate_passages(document.id, allow_knowledge_loss=True)

    assert set(session.scalars(select(Passage.id))) == passages


def test_a_refused_replacement_releases_the_document_lock(
    session: Session, settings: Settings, document: Document, engine: Engine
) -> None:
    add_unit(session, document)
    with pytest.raises(KnowledgeAtRiskError):
        StructureService(session, settings).detect_structure(document.id)

    with Session(bind=engine) as other:  # would wait forever if the row were still locked
        locked = other.execute(
            select(Document.id).where(Document.id == document.id).with_for_update(nowait=True)
        ).scalar_one()
    assert locked == document.id


# -- deleting a document -----------------------------------------------------------------------


def test_deleting_reports_the_knowledge_it_removes(session: Session, settings: Settings, storage, document: Document) -> None:
    add_unit(session, document, review_status="rejected")
    session.expire_all()  # as on the Library screen: the deletion starts from a fresh session
    service = DocumentService(session, storage, settings)

    impact = service.deletion_impact(document.id)

    assert impact.describe_units() == "1 knowledge unit (1 already reviewed)"
    service.delete_document(document.id)
    assert count(session, KnowledgeUnit) == 0


def test_a_document_cannot_be_deleted_while_knowledge_is_being_extracted(
    session: Session, settings: Settings, storage, document: Document
) -> None:
    add_unit(session, document)
    session.add(ExtractionRun(book_id=document.book_id, status="pending"))
    session.commit()

    with pytest.raises(ProcessingNotAllowedError, match="being extracted"):
        DocumentService(session, storage, settings).delete_document(document.id)

    assert count(session, Document) == 1 and count(session, KnowledgeUnit) == 1


# -- the Structure screen ----------------------------------------------------------------------


def structure_app() -> None:
    from app.ui.structure import render_structure_page

    render_structure_page()


def run_page() -> AppTest:
    at = AppTest.from_function(structure_app, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def by_key(elements, key: str):
    return next(e for e in elements if e.key == key)


def test_the_screen_needs_no_confirmation_when_no_knowledge_is_cited(
    session: Session, settings: Settings, engine: Engine, monkeypatch, document: Document
) -> None:
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert not by_key(at.button, f"structure-detect-{document.id}").disabled
    assert not any(c.key == f"structure-detect-confirm-{document.id}" for c in at.checkbox)


def test_the_screen_explains_the_loss_and_waits_for_confirmation(
    session: Session, settings: Settings, engine: Engine, monkeypatch, document: Document
) -> None:
    add_unit(session, document)
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert any("1 knowledge unit cite the current passages" in w.value for w in at.warning)
    assert by_key(at.button, f"structure-detect-{document.id}").disabled
    assert by_key(at.button, f"ps-run-{document.id}").disabled
    assert count(session, KnowledgeUnitPassage) == 1

    by_key(at.checkbox, f"structure-detect-confirm-{document.id}").check().run()
    assert not by_key(at.button, f"structure-detect-{document.id}").disabled
    assert by_key(at.button, f"ps-run-{document.id}").disabled  # each action is confirmed on its own

    by_key(at.button, f"structure-detect-{document.id}").click().run()
    assert not at.exception and not at.error
    session.expire_all()
    assert count(session, KnowledgeUnitPassage) == 0 and count(session, KnowledgeUnit) == 1


def test_the_screen_offers_no_replacement_during_an_extraction_run(
    session: Session, settings: Settings, engine: Engine, monkeypatch, document: Document
) -> None:
    session.add(ExtractionRun(book_id=document.book_id, status="processing"))
    session.commit()
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert any("being extracted" in w.value for w in at.warning)
    assert by_key(at.button, f"structure-detect-{document.id}").disabled
    assert not any("confirm" in (c.key or "") for c in at.checkbox)  # confirming is not on offer either
