"""Phase 3: canonical entries group the units of a book that name the same idea, without touching the units."""

import uuid

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.knowledge.types import CanonicalScope, MatchMethod, MemberDecision
from app.services.canonical_service import CanonicalService
from app.services.errors import CanonicalError
from database.models import (
    CANONICAL_SCOPES,
    MATCH_METHODS,
    MEMBER_DECISIONS,
    Book,
    CanonicalEntry,
    CanonicalMember,
    KnowledgeUnit,
)
from tests.knowledge_helpers import StoredBook, store_book
from tests.ui_helpers import patch_ui


def add_unit(session: Session, stored: StoredBook, title: str, kind: str = "concept", content: str | None = None) -> KnowledgeUnit:
    unit = KnowledgeUnit(
        book_id=stored.book.id, document_id=stored.document.id, knowledge_type=kind, title=title,
        content=content or f"About {title}.", details={"name": title}, page_start=3, page_end=4,
    )
    session.add(unit)
    session.commit()
    return unit


def members_of(session: Session, unit: KnowledgeUnit) -> CanonicalMember:
    return session.scalar(select(CanonicalMember).where(CanonicalMember.unit_id == unit.id))


def entry_of(session: Session, unit: KnowledgeUnit) -> CanonicalEntry:
    return session.get(CanonicalEntry, members_of(session, unit).entry_id)


@pytest.fixture
def stored(session: Session) -> StoredBook:
    return store_book(session)


def test_the_vocabularies_match_the_database() -> None:
    assert {v.value for v in CanonicalScope} == set(CANONICAL_SCOPES)
    assert {v.value for v in MatchMethod} == set(MATCH_METHODS)
    assert {v.value for v in MemberDecision} == set(MEMBER_DECISIONS)


# -- grouping ----------------------------------------------------------------------------------------


def test_units_with_the_same_name_are_suggested_as_one_group(session: Session, stored: StoredBook) -> None:
    a = add_unit(session, stored, "Contrastive methods")
    b = add_unit(session, stored, "contrastive method", "principle")
    c = add_unit(session, stored, "Contrastive methods", "framework")
    other = add_unit(session, stored, "Regularized methods")

    report = CanonicalService(session).canonicalise_book(stored.book.id)

    assert entry_of(session, a).id == entry_of(session, b).id == entry_of(session, c).id != entry_of(session, other).id
    assert (report.units, report.entries_created, report.members_added, report.groups, report.grouped_units) == (4, 2, 4, 1, 3)
    assert entry_of(session, a).label == "Contrastive methods"  # the most common title
    assert {members_of(session, u).decision for u in (a, b, c, other)} == {"suggested"}
    assert members_of(session, a).match_method == "exact_key" and members_of(session, a).decided_at is None


def test_an_acronym_joins_the_long_form_the_book_defines(session: Session, stored: StoredBook) -> None:
    long = add_unit(session, stored, "Energy-based models (EBMs)", "framework")
    bare = add_unit(session, stored, "EBM")
    inside = add_unit(session, stored, "Training EBMs", "method")
    spelled = add_unit(session, stored, "Training energy-based models", "method")
    defined_in_text = add_unit(session, stored, "SSL", content="Self-supervised learning (SSL) learns from the data itself.")
    named = add_unit(session, stored, "self-supervised learning")
    unknown = add_unit(session, stored, "AI")

    report = CanonicalService(session).canonicalise_book(stored.book.id)

    assert entry_of(session, bare).id == entry_of(session, long).id
    assert members_of(session, bare).match_method == "alias"
    assert entry_of(session, long).aliases == ["ebm"] and entry_of(session, long).label == "Energy-based models (EBMs)"
    assert entry_of(session, inside).id == entry_of(session, spelled).id
    assert entry_of(session, defined_in_text).id == entry_of(session, named).id
    assert report.unresolved_acronyms == ["AI"] and members_of(session, unknown) is not None


def test_grouping_never_changes_a_unit(session: Session, stored: StoredBook) -> None:
    units = [add_unit(session, stored, title) for title in ("Entropy", "entropy", "Entropies", "EBM")]
    before = {u.id: (u.title, u.content, u.updated_at, u.review_status) for u in units}

    CanonicalService(session).canonicalise_book(stored.book.id)
    session.expire_all()

    after = {u.id: (u.title, u.content, u.updated_at, u.review_status) for u in session.scalars(select(KnowledgeUnit))}
    assert after == before


def test_grouping_again_changes_nothing(session: Session, stored: StoredBook) -> None:
    for title in ("Entropy", "entropy", "Second law"):
        add_unit(session, stored, title)
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    ids = set(session.scalars(select(CanonicalEntry.id)))

    report = service.canonicalise_book(stored.book.id)

    assert (report.entries_created, report.members_added, report.members_moved, report.members_kept) == (0, 0, 0, 3)
    assert set(session.scalars(select(CanonicalEntry.id))) == ids


def test_new_units_join_the_existing_groups(session: Session, stored: StoredBook) -> None:
    first = add_unit(session, stored, "Entropy")
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)

    later = add_unit(session, stored, "entropy", "principle")
    report = service.canonicalise_book(stored.book.id)

    assert entry_of(session, later).id == entry_of(session, first).id
    assert (report.entries_created, report.members_added, report.groups) == (0, 1, 1)


def test_decisions_survive_grouping_again_and_a_rejected_unit_is_not_suggested_again(session: Session, stored: StoredBook) -> None:
    a, b, c = (add_unit(session, stored, t) for t in ("Entropy", "entropy", "ENTROPY"))
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    service.decide(members_of(session, a).id, MemberDecision.CONFIRMED, reviewer="vn")
    service.decide(members_of(session, b).id, MemberDecision.REJECTED)

    report = service.canonicalise_book(stored.book.id)
    session.expire_all()

    assert members_of(session, a).decision == "confirmed" and members_of(session, a).decided_by == "vn"
    assert members_of(session, b).decision == "rejected" and members_of(session, b).decided_at is not None
    assert members_of(session, c).decision == "suggested"
    assert report.members_kept == 3 and report.members_added == 0
    assert report.groups == 1 and report.grouped_units == 2  # the rejected unit no longer counts


def test_a_decision_can_be_reopened(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    member = members_of(session, unit)
    service.decide(member.id, MemberDecision.REJECTED, reviewer="vn")

    service.decide(member.id, MemberDecision.SUGGESTED)
    session.expire_all()

    assert (members_of(session, unit).decision, members_of(session, unit).decided_at, members_of(session, unit).decided_by) == ("suggested", None, None)


def test_a_whole_group_can_be_decided_at_once_without_overriding_decided_members(session: Session, stored: StoredBook) -> None:
    a, b, c = (add_unit(session, stored, t) for t in ("Entropy", "entropy", "ENTROPY"))
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    service.decide(members_of(session, a).id, MemberDecision.REJECTED)

    changed = service.decide_entry(entry_of(session, b).id, MemberDecision.CONFIRMED)
    session.expire_all()

    assert changed == 2
    assert [members_of(session, u).decision for u in (a, b, c)] == ["rejected", "confirmed", "confirmed"]


def test_deciding_a_missing_membership_says_so(session: Session) -> None:
    with pytest.raises(CanonicalError):
        CanonicalService(session).decide(uuid.uuid4(), MemberDecision.CONFIRMED)


def test_grouping_a_missing_book_says_so(session: Session) -> None:
    with pytest.raises(CanonicalError):
        CanonicalService(session).canonicalise_book(uuid.uuid4())


def test_a_deleted_unit_leaves_its_group_and_an_empty_group_disappears(session: Session, stored: StoredBook) -> None:
    lonely = add_unit(session, stored, "Entropy")
    add_unit(session, stored, "Second law")
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    entry_id = entry_of(session, lonely).id

    session.delete(lonely)
    session.commit()
    report = service.canonicalise_book(stored.book.id)

    assert session.get(CanonicalEntry, entry_id) is None and report.entries_removed == 1


def test_books_are_grouped_separately(session: Session, stored: StoredBook) -> None:
    other = store_book(session, "Statistical mechanics")
    here = add_unit(session, stored, "Entropy")
    there = add_unit(session, other, "Entropy")
    service = CanonicalService(session)

    service.canonicalise_book(stored.book.id)
    service.canonicalise_book(other.book.id)

    assert entry_of(session, here).id != entry_of(session, there).id
    assert entry_of(session, here).book_id == stored.book.id and entry_of(session, there).book_id == other.book.id


# -- reading -----------------------------------------------------------------------------------------


def test_groups_and_summary_for_the_screen(session: Session, stored: StoredBook) -> None:
    for title in ("Entropy", "entropy", "Entropies", "Second law", "second law", "Heat"):
        add_unit(session, stored, title)
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)

    groups = service.groups(stored.book.id)

    assert [(g.label, len(g.members)) for g in groups] == [("Entropy", 3), ("Second law", 2)]
    assert service.summary(stored.book.id) == {
        "entries": 3, "groups": 2, "units": 6, "suggested": 6, "confirmed": 0, "rejected": 0,
    }
    service.decide_entry(groups[1].entry_id, MemberDecision.CONFIRMED)
    assert [g.label for g in service.groups(stored.book.id, only_open=True)] == ["Entropy"]


# -- the database ------------------------------------------------------------------------------------


def test_a_unit_belongs_to_one_book_group_only(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    CanonicalService(session).canonicalise_book(stored.book.id)
    second = CanonicalEntry(scope="book", book_id=stored.book.id, canonical_key="other", key_version=1, label="Other")
    session.add(second)
    session.commit()

    session.add(CanonicalMember(entry_id=second.id, book_id=stored.book.id, unit_id=unit.id, match_method="manual"))
    with pytest.raises(IntegrityError):
        session.commit()


def test_a_unit_cannot_join_a_group_of_another_book(session: Session, stored: StoredBook) -> None:
    other = store_book(session, "Statistical mechanics")
    unit = add_unit(session, stored, "Entropy")
    foreign = CanonicalEntry(scope="book", book_id=other.book.id, canonical_key="entropy", key_version=1, label="Entropy")
    session.add(foreign)
    session.commit()

    for book_id in (stored.book.id, other.book.id):
        session.add(CanonicalMember(entry_id=foreign.id, book_id=book_id, unit_id=unit.id, match_method="manual"))
        with pytest.raises(IntegrityError):
            session.commit()
        session.rollback()


@pytest.mark.parametrize(
    "fields",
    [
        {"scope": "shelf"},
        {"scope": "library"},  # a library entry has no book
        {"canonical_key": "  "},
        {"label": ""},
        {"key_version": 0},
        {"aliases": {"ebm": 1}},
    ],
)
def test_the_database_rejects_invalid_entries(session: Session, stored: StoredBook, fields) -> None:
    session.add(CanonicalEntry(**({"scope": "book", "book_id": stored.book.id, "canonical_key": "k", "key_version": 1, "label": "K"} | fields)))
    with pytest.raises(IntegrityError):
        session.commit()


@pytest.mark.parametrize(
    "fields",
    [
        {"match_method": "guess"},
        {"decision": "maybe"},
        {"decision": "confirmed"},  # a decision needs a time
        {"decided_at": func.now()},  # a suggestion has none
        {"score": 1.5},
    ],
)
def test_the_database_rejects_invalid_members(session: Session, stored: StoredBook, fields) -> None:
    unit = add_unit(session, stored, "Entropy")
    entry = CanonicalEntry(scope="book", book_id=stored.book.id, canonical_key="entropy", key_version=1, label="Entropy")
    session.add(entry)
    session.commit()
    base = {"entry_id": entry.id, "book_id": stored.book.id, "unit_id": unit.id, "match_method": "manual"}
    session.add(CanonicalMember(**(base | fields)))
    with pytest.raises(IntegrityError):
        session.commit()


def test_deleting_a_book_deletes_its_groups(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy")
    CanonicalService(session).canonicalise_book(stored.book.id)

    session.delete(session.get(Book, stored.book.id))
    session.commit()

    assert session.scalar(select(func.count()).select_from(CanonicalEntry)) == 0
    assert session.scalar(select(func.count()).select_from(CanonicalMember)) == 0


def test_every_foreign_key_cascades(engine: Engine) -> None:
    inspector = inspect(engine)
    found = {
        (table, tuple(sorted(fk["constrained_columns"]))): (fk.get("options") or {}).get("ondelete")
        for table in ("canonical_entries", "canonical_members")
        for fk in inspector.get_foreign_keys(table)
    }
    assert found == {
        ("canonical_entries", ("book_id",)): "CASCADE",
        ("canonical_members", ("book_id", "entry_id")): "CASCADE",
        ("canonical_members", ("book_id", "unit_id")): "CASCADE",
    }


# -- the screen --------------------------------------------------------------------------------------


def canonical_app() -> None:
    from app.ui.canonical import render_canonical_page

    render_canonical_page()


def run_page() -> AppTest:
    at = AppTest.from_function(canonical_app, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def click(at: AppTest, key: str) -> AppTest:
    next(b for b in at.button if b.key == key).click().run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_the_screen_groups_a_book_and_records_decisions(session: Session, settings, engine: Engine, monkeypatch) -> None:
    stored = store_book(session)
    a = add_unit(session, stored, "Entropy")
    add_unit(session, stored, "entropy", "principle")
    add_unit(session, stored, "AI")
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()
    assert any("not been grouped yet" in i.value for i in at.info)

    click(at, "canonical_run")
    assert any("1 groups of two or more" in s.value and "never spells out: AI" in s.value for s in at.success)
    tiles = " ".join(h.proto.body for h in at.get("html"))
    assert "<b>1</b><span>Groups of 2+</span>" in tiles and "<b>3</b><span>Suggested</span>" in tiles
    assert len(at.expander) == 1 and "Entropy" in at.expander[0].label

    click(at, f"canonical_reject_{members_of(session, a).id}")
    session.expire_all()
    assert members_of(session, a).decision == "rejected"
    assert any("Marked as rejected" in s.value for s in at.success)


def test_the_screen_says_when_there_is_nothing_to_group(session: Session, settings, engine: Engine, monkeypatch) -> None:
    store_book(session)
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert any("Nothing has been extracted" in i.value for i in at.info)
