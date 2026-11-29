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
from app.services.library_link_service import LibraryLinkService, LinkView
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


WITHIN, ACROSS = "Within a book", "Across books"
RELATION_LABELS = {
    "same": "the same idea as", "broader": "broader than", "narrower": "narrower than",
    "related": "related to", "different": "different from",
}


def render_canonical_page() -> None:
    st.header("Canonical concepts")
    mode = st.radio("View", [WITHIN, ACROSS], horizontal=True, key="canonical_mode", label_visibility="collapsed")
    if mode == ACROSS:
        _render_across_books()
        return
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
    if member.reason:
        text.caption("Why the model grouped it: " + verbatim(member.reason))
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


# -- across books ------------------------------------------------------------------------------------


def _render_across_books() -> None:
    st.caption(
        "Ideas in different books that may be the same, or one broader than the other. Same names are linked by "
        "rule; other pairs close in meaning were judged by a model, whose one-line reason is shown. Every link is a "
        "suggestion until you confirm it. Find new pairs with `python -m tools.link_books`."
    )
    if flash := st.session_state.pop(FLASH_KEY, None):
        st.success(flash)
    try:
        with session_scope() as session:
            service = LibraryLinkService(session)
            links = service.links()
            shared = service.shared_ideas()
    except SQLAlchemyError:
        logger.exception("Could not load links across books")
        st.error("Could not load the links. Check the database connection and that migrations have been applied.")
        return
    if not links:
        st.info(
            "No links between books yet. Group each book first (\"Within a book\"), embed the knowledge "
            "(`python -m tools.embed_knowledge --all --yes`), then run `python -m tools.link_books`."
        )
        return

    counts = {r: sum(link.relation == r for link in links) for r in RELATION_LABELS}
    stat_tiles(
        [
            ("Same idea", counts["same"]),
            ("Broader / narrower", counts["broader"] + counts["narrower"]),
            ("Related", counts["related"]),
            ("Judged different", counts["different"]),
            ("Open suggestions", sum(link.decision == "suggested" and link.relation != "different" for link in links)),
        ]
    )
    if shared:
        st.caption(f"{len(shared)} idea(s) are shared by two or more books (same-idea links that are not rejected).")

    columns = st.columns([3, 1.4])
    relations = columns[0].multiselect(
        "Relations", list(RELATION_LABELS), default=["same", "broader", "narrower", "related"],
        format_func=lambda r: r.capitalize(), key="canonical_link_relations",
    )
    only_open = columns[1].toggle("Only open suggestions", value=False, key="canonical_link_open")
    shown = [link for link in links if (not relations or link.relation in relations) and (not only_open or link.decision == "suggested")]
    if not shown:
        st.info("No links match.")
        return
    for link in shown:
        _render_link(link)


def _render_link(link: LinkView) -> None:
    with st.container(border=True):
        text, actions = st.columns([4, 1.3])
        text.markdown(
            f"**{verbatim(link.source_label)}** ({verbatim(link.source_book)})  \n"
            f"is *{RELATION_LABELS[link.relation]}*  \n"
            f"**{verbatim(link.target_label)}** ({verbatim(link.target_book)})"
        )
        how = METHOD_LABELS.get(link.match_method, link.match_method) + (f" ({verbatim(link.model)})" if link.model else "")
        similarity = f"similarity {link.similarity:.2f} · " if link.similarity is not None else ""
        text.caption(f"{similarity}found by {how}" + (f" · {verbatim(link.reason)}" if link.reason else ""))
        actions.markdown(f"*{DECISION_LABELS[link.decision]}*")
        if link.decision == "suggested":
            if actions.button("Confirm", key=f"canonical_link_confirm_{link.link_id}", width="stretch"):
                _decide_link(link.link_id, MemberDecision.CONFIRMED)
            if actions.button("Reject", key=f"canonical_link_reject_{link.link_id}", width="stretch"):
                _decide_link(link.link_id, MemberDecision.REJECTED)
        elif actions.button("Reopen", key=f"canonical_link_reopen_{link.link_id}", width="stretch"):
            _decide_link(link.link_id, MemberDecision.SUGGESTED)


def _decide_link(link_id: uuid.UUID, decision: MemberDecision) -> None:
    try:
        with session_scope() as session:
            LibraryLinkService(session).decide(link_id, decision)
    except LookupError as exc:
        st.error(str(exc))
        return
    st.session_state[FLASH_KEY] = f"Link marked as {DECISION_LABELS[decision].lower()}."
    st.rerun()
