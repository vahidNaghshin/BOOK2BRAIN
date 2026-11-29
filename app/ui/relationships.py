"""Relationships screen: review the relationships between knowledge units of a book.

Relationships come from extraction (Phase 2) or from the meaning-based suggestions of Phase 3
(`python -m tools.suggest_relationships`). `extracted` ones carry a quote verified in the book; `ai_suggested` ones
are a model's proposal without verified evidence. Approving or rejecting records a person's decision; nothing else
changes.
"""

import logging
import uuid

import streamlit as st
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.knowledge.relationships import RELATIONSHIP_RULES
from app.services.errors import RelationshipError
from app.services.relationship_service import RelationshipService
from app.ui.formatting import verbatim
from app.ui.selection import render_document_selector, safe_load_library
from app.ui.theme import stat_tiles
from database.connection import session_scope
from database.models import KnowledgeUnit

logger = logging.getLogger(__name__)

PAGE_SIZE = 15
FLASH_KEY = "relationships_flash"
ORIGIN_LABELS = {"extracted": "Quote verified", "ai_suggested": "Model suggestion", "manual": "Manual"}
REVIEW_LABELS = {"unreviewed": "Unreviewed", "approved": "Approved", "rejected": "Rejected", "needs_changes": "Needs changes"}


def render_relationships_page() -> None:
    st.header("Relationships")
    st.caption(
        "How the pieces of knowledge of a book connect: evidence that supports a principle, an example that illustrates "
        "a method, an equation that describes a concept. Quote-verified ones were found in the book's text; model "
        "suggestions are proposals to approve or reject. New suggestions: `python -m tools.suggest_relationships`."
    )
    books = safe_load_library()
    if books is None:
        return
    selection = render_document_selector(books, predicate=lambda d: True, key="relationships")
    if selection is None:
        st.info("No documents yet. Upload a book first.")
        return
    book = selection[0].book
    if flash := st.session_state.pop(FLASH_KEY, None):
        st.success(flash)

    try:
        with session_scope() as session:
            relationships = RelationshipService(session).list_for_book(book.id)
            unit_ids = {r.source_unit_id for r in relationships} | {r.target_unit_id for r in relationships}
            units = {
                row.id: (row.title, row.knowledge_type)
                for row in session.execute(
                    select(KnowledgeUnit.id, KnowledgeUnit.title, KnowledgeUnit.knowledge_type).where(KnowledgeUnit.id.in_(unit_ids))
                )
            }
    except SQLAlchemyError:
        logger.exception("Could not load relationships of book %s", book.id)
        st.error("Could not load the relationships. Check the database connection and the logs.")
        return
    if not relationships:
        st.info("This book has no relationships yet.")
        return

    stat_tiles(
        [
            ("Relationships", len(relationships)),
            ("Quote verified", sum(r.origin == "extracted" for r in relationships)),
            ("Model suggestions", sum(r.origin == "ai_suggested" for r in relationships)),
            ("Approved", sum(r.review_status == "approved" for r in relationships)),
            ("Unreviewed", sum(r.review_status == "unreviewed" for r in relationships)),
        ]
    )
    columns = st.columns(3)
    types = columns[0].multiselect(
        "Relationship", sorted({r.relationship_type.value for r in relationships}),
        format_func=lambda t: t.replace("_", " "), placeholder="All", key=f"relationships_types_{book.id}",
    )
    origins = columns[1].multiselect(
        "Origin", list(ORIGIN_LABELS), format_func=ORIGIN_LABELS.get, placeholder="All", key=f"relationships_origins_{book.id}"
    )
    reviews = columns[2].multiselect(
        "Review", list(REVIEW_LABELS), default=["unreviewed"], format_func=REVIEW_LABELS.get, placeholder="Any",
        key=f"relationships_reviews_{book.id}",
    )
    shown = [
        r for r in relationships
        if (not types or r.relationship_type.value in types) and (not origins or r.origin.value in origins)
        and (not reviews or r.review_status.value in reviews)
    ]
    if not shown:
        st.info("No relationships match.")
        return
    # Typed relationships first, the vague "related to" last; then verified before suggested.
    shown.sort(key=lambda r: (r.relationship_type.value == "related_to", r.origin.value != "extracted", r.created_at))
    pages = (len(shown) - 1) // PAGE_SIZE + 1
    page = st.number_input(f"Page (of {pages})", 1, pages, 1, key=f"relationships_page_{book.id}") if pages > 1 else 1
    st.caption(f"{len(shown)} relationships.")
    for relationship in shown[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]:
        _render(relationship, units)


def _render(relationship, units: dict) -> None:
    source_title, source_type = units.get(relationship.source_unit_id, ("?", "?"))
    target_title, target_type = units.get(relationship.target_unit_id, ("?", "?"))
    kind = relationship.relationship_type.value
    with st.container(border=True):
        text, actions = st.columns([4, 1.3])
        text.markdown(
            f"**{verbatim(source_title)}** ({source_type})  \n*{kind.replace('_', ' ')}*  \n"
            f"**{verbatim(target_title)}** ({target_type})"
        )
        rule = RELATIONSHIP_RULES.get(relationship.relationship_type)
        details = [ORIGIN_LABELS.get(relationship.origin.value, relationship.origin.value)]
        if rule:
            details.append(verbatim(rule.description))
        text.caption(" · ".join(details))
        if relationship.explanation:
            text.markdown(verbatim(relationship.explanation))
        if relationship.evidence_quote:
            text.code(relationship.evidence_quote, language=None, wrap_lines=True)
        actions.markdown(f"*{REVIEW_LABELS.get(relationship.review_status.value, relationship.review_status.value)}*")
        for status, label in (("approved", "Approve"), ("rejected", "Reject"), ("unreviewed", "Reset")):
            if relationship.review_status.value != status and actions.button(
                label, key=f"relationships_{status}_{relationship.id}", width="stretch"
            ):
                _review(relationship.id, status)


def _review(relationship_id: uuid.UUID, status: str) -> None:
    try:
        with session_scope() as session:
            RelationshipService(session).set_review_status(relationship_id, status)
    except RelationshipError as exc:
        st.error(str(exc))
        return
    st.session_state[FLASH_KEY] = f"Marked as {REVIEW_LABELS[status].lower()}."
    st.rerun()
