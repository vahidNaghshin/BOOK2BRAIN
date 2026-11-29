"""Canonical screen: knowledge units of a book that name the same idea, grouped for a person to confirm.

Grouping is a suggestion. Confirming says "these units are about the same idea"; rejecting takes a unit out of
the group for good (re-grouping will not suggest it there again). Units themselves are never changed.
"""

import logging
import uuid

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from app.knowledge.types import MemberDecision
from app.services.canonical_service import CanonicalisationReport, CanonicalService, EntryView, MemberView
from app.services.errors import CanonicalError
from app.ui.formatting import format_pages, verbatim
from app.ui.selection import render_document_selector, safe_load_library
from app.ui.theme import stat_tiles
from database.connection import session_scope

logger = logging.getLogger(__name__)

PAGE_SIZE = 10
FLASH_KEY = "canonical_flash"
_EXCERPT = 280
DECISION_LABELS = {"suggested": "Suggested", "confirmed": "Confirmed", "rejected": "Rejected"}
METHOD_LABELS = {"exact_key": "same name", "alias": "acronym", "embedding": "similar meaning", "llm": "model", "manual": "manual"}


def report_message(report: CanonicalisationReport) -> str:
    parts = [
        f"Grouped {report.units} units: {report.groups} groups of two or more ({report.grouped_units} units).",
        f"{report.members_added} new suggestions, {report.members_moved} moved, {report.members_kept} unchanged.",
    ]
    if report.entries_removed:
        parts.append(f"{report.entries_removed} empty groups removed.")
    if report.unresolved_acronyms:
        parts.append("Acronyms the book never spells out: " + ", ".join(report.unresolved_acronyms) + ".")
    return " ".join(parts)


def render_canonical_page() -> None:
    st.header("Canonical concepts")
    st.caption(
        "Knowledge units of one book that name the same idea, found by their titles (case, plurals, hyphens and "
        "the acronyms the book defines are ignored). Each grouping is a suggestion: confirm it or take a unit out. "
        "The units themselves are never changed or merged."
    )
    books = safe_load_library()
    if books is None:
        return
    selection = render_document_selector(books, predicate=lambda d: True, key="canonical")
    if selection is None:
        st.info("No documents yet. Upload a book first.")
        return
    book = selection[0].book

    if flash := st.session_state.pop(FLASH_KEY, None):
        st.success(flash)

    try:
        with session_scope() as session:
            counts = CanonicalService(session).summary(book.id)
    except SQLAlchemyError:
        logger.exception("Could not load canonical entries of book %s", book.id)
        st.error("Could not load the groups. Check the database connection and that migrations have been applied.")
        return

    if counts["units"] == 0:
        st.info("Nothing has been extracted from this book yet.")
        return

    regroup = "Group again" if counts["entries"] else "Group this book's knowledge"
    if st.button(regroup, key="canonical_run", type="primary" if not counts["entries"] else "secondary",
                 help="Safe to repeat: confirmed and rejected decisions are kept, new units are added."):
        try:
            with session_scope() as session:
                report = CanonicalService(session).canonicalise_book(book.id)
        except (CanonicalError, SQLAlchemyError) as exc:
            logger.exception("Grouping failed for book %s", book.id)
            st.error(str(exc) if isinstance(exc, CanonicalError) else "Grouping failed. See the logs.")
            return
        st.session_state[FLASH_KEY] = report_message(report)
        st.rerun()

    if not counts["entries"]:
        st.info("This book has not been grouped yet.")
        return

    stat_tiles(
        [
            ("Knowledge units", counts["units"]),
            ("Groups of 2+", counts["groups"]),
            ("Suggested", counts["suggested"]),
            ("Confirmed", counts["confirmed"]),
            ("Rejected", counts["rejected"]),
        ]
    )

    columns = st.columns([3, 1.4])
    search = columns[0].text_input("Find a group", key=f"canonical_search_{book.id}", placeholder="Name or acronym")
    only_open = columns[1].toggle("Only open suggestions", value=True, key=f"canonical_open_{book.id}")
    with session_scope() as session:
        groups = CanonicalService(session).groups(book.id, only_open=only_open)
    if search.strip():
        needle = search.strip().casefold()
        groups = [g for g in groups if needle in g.label.casefold() or any(needle in a for a in g.aliases)
                  or any(needle in m.title.casefold() for m in g.members)]
    if not groups:
        st.info("No groups match." if search.strip() or only_open else "No two units of this book share a name.")
        return

    pages = (len(groups) - 1) // PAGE_SIZE + 1
    page = 1
    if pages > 1:
        page = st.number_input(f"Page (of {pages})", 1, pages, 1, key=f"canonical_page_{book.id}")
    st.caption(f"{len(groups)} groups, largest first.")
    for group in groups[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]:
        _render_group(group)


def _render_group(group: EntryView) -> None:
    types = ", ".join(group.knowledge_types)
    title = f"{verbatim(group.label)} · {len(group.members)} units · {types}"
    with st.expander(title, expanded=False):
        if group.aliases:
            st.caption("Also written as: " + ", ".join(a.upper() for a in group.aliases))
        if group.open_suggestions:
            left, right, _ = st.columns([1, 1, 1])
            if left.button("Confirm all", key=f"canonical_confirm_all_{group.entry_id}", type="primary",
                           width="stretch", help="Confirm every unit still marked as suggested."):
                _decide_entry(group.entry_id, MemberDecision.CONFIRMED)
            if right.button("Reject all", key=f"canonical_reject_all_{group.entry_id}", width="stretch",
                            help="Reject every unit still marked as suggested."):
                _decide_entry(group.entry_id, MemberDecision.REJECTED)
        for member in group.members:
            _render_member(member)


def _render_member(member: MemberView) -> None:
    st.divider()
    text, actions = st.columns([4, 1.3])
    pages = format_pages(member.page_start, member.page_end)
    text.markdown(
        f"**{verbatim(member.title)}** · {member.knowledge_type} · {pages} · matched by "
        f"{METHOD_LABELS.get(member.match_method, member.match_method)} · source {member.source_status}"
    )
    excerpt = " ".join(member.content.split())
    text.caption(verbatim(excerpt if len(excerpt) <= _EXCERPT else excerpt[: _EXCERPT - 1] + "…"))
    actions.markdown(f"*{DECISION_LABELS[member.decision]}*")
    if member.decision == MemberDecision.SUGGESTED:
        if actions.button("Confirm", key=f"canonical_confirm_{member.member_id}", width="stretch"):
            _decide(member.member_id, MemberDecision.CONFIRMED)
        if actions.button("Reject", key=f"canonical_reject_{member.member_id}", width="stretch"):
            _decide(member.member_id, MemberDecision.REJECTED)
    elif actions.button("Reopen", key=f"canonical_reopen_{member.member_id}", width="stretch"):
        _decide(member.member_id, MemberDecision.SUGGESTED)


def _decide(member_id: uuid.UUID, decision: MemberDecision) -> None:
    try:
        with session_scope() as session:
            CanonicalService(session).decide(member_id, decision)
    except CanonicalError as exc:
        st.error(str(exc))
        return
    st.session_state[FLASH_KEY] = f"Marked as {DECISION_LABELS[decision].lower()}."
    st.rerun()


def _decide_entry(entry_id: uuid.UUID, decision: MemberDecision) -> None:
    with session_scope() as session:
        changed = CanonicalService(session).decide_entry(entry_id, decision)
    st.session_state[FLASH_KEY] = f"{changed} units marked as {DECISION_LABELS[decision].lower()}."
    st.rerun()
