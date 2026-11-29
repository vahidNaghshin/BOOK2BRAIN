"""Knowledge graph screen: the knowledge of one document as an interactive 3D tree.

The book is the root, its chapters and sections are the branches, knowledge units are the leaves, and the
relationships between units run across the tree. The drawing itself is a self-contained HTML view
(app/ui/assets/knowledge_graph.html); this module chooses what goes into it.
"""

import json
import logging
from pathlib import Path

import streamlit as st
import streamlit.components.v1 as components
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.knowledge.types import KnowledgeType
from app.services.errors import ProcessingServiceError
from app.services.knowledge_graph_service import (
    GraphFilter,
    KnowledgeGraph,
    KnowledgeGraphService,
    LibraryFilter,
    LibraryGraph,
    LibraryGraphService,
)
from app.ui.navigation import goto
from app.ui.selection import render_document_selector, safe_load_library
from app.ui.theme import stat_tiles
from database.connection import session_scope
from database.models import Book

logger = logging.getLogger(__name__)

GRAPH_HEIGHT = 720
ALL_CHAPTERS = "All chapters"
REVIEW_LABELS = {"unreviewed": "Unreviewed", "approved": "Approved", "rejected": "Rejected", "needs_changes": "Needs changes"}
_TEMPLATE = Path(__file__).parent / "assets" / "knowledge_graph.html"
_PLACEHOLDER = "__GRAPH_JSON__"


def _template() -> str:
    return _TEMPLATE.read_text(encoding="utf-8")


def script_json(data: object) -> str:
    """JSON that is safe inside a <script> element.

    Titles and summaries come from books and from a model. Escaping "<", ">" and "&" means no text can end
    the script element or start markup; U+2028/2029 are escaped because JavaScript treats them as line ends.
    """
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026"), (" ", "\\u2028"), (" ", "\\u2029")):
        text = text.replace(char, escaped)
    return text


def graph_html(graph: KnowledgeGraph | LibraryGraph) -> str:
    return _template().replace(_PLACEHOLDER, script_json(graph.to_dict()))


ONE_DOCUMENT, LIBRARY = "One document", "Library"


def render_graph_page() -> None:
    st.header("Knowledge graph")
    mode = st.radio("View", [ONE_DOCUMENT, LIBRARY], horizontal=True, key="graph_mode", label_visibility="collapsed")
    if mode == LIBRARY:
        _render_library()
        return
    st.caption(
        "The book as a living map: chapters and sections branch out from the book, each piece of knowledge is a "
        "node on its branch, and golden links show how pieces of knowledge relate."
    )
    books = safe_load_library()
    if books is None:
        return
    selection = render_document_selector(books, predicate=lambda d: True, key="graph")
    if selection is None:
        st.info("No documents yet. Upload a book first.")
        return
    _, entry = selection
    document = entry.document

    try:
        with session_scope() as session:
            chapters = KnowledgeGraphService(session).chapters(document.id)
    except SQLAlchemyError:
        logger.exception("Could not load the chapters of document %s", document.id)
        st.error("Could not load the knowledge graph. Check the database connection and the logs.")
        return

    chosen = _render_filters(str(document.id), chapters)
    try:
        with session_scope() as session:
            graph = KnowledgeGraphService(session).graph(document.id, chosen)
    except ProcessingServiceError as exc:
        st.error(str(exc))
        return
    except SQLAlchemyError:
        logger.exception("Could not build the knowledge graph of document %s", document.id)
        st.error("Could not load the knowledge graph. Check the database connection and the logs.")
        return

    if graph.unit_count == 0:
        if chosen == GraphFilter():
            st.info("Nothing has been extracted from this document yet.")
            if st.button("Go to Extraction", key="graph_go_extraction"):
                goto("Extraction", document_id=document.id)
        else:
            st.info("No knowledge matches these filters.")
        return

    stat_tiles(
        [
            ("Knowledge units", graph.unit_count),
            ("Relationships", graph.relationship_count),
            ("Chapters & sections", graph.structure_count),
            ("Kinds of knowledge", len(graph.type_counts)),
        ]
    )
    components.html(graph_html(graph), height=GRAPH_HEIGHT, scrolling=False)


def _render_filters(key: str, chapters: list) -> GraphFilter:
    columns = st.columns([3, 2, 2, 1.4])
    types = columns[0].multiselect(
        "Kinds of knowledge",
        [t.value for t in KnowledgeType],
        format_func=str.capitalize,
        placeholder="All kinds",
        key=f"graph-types-{key}",
    )
    titles = {str(chapter_id): title for chapter_id, title in chapters}
    chapter = columns[1].selectbox(
        "Chapter",
        [ALL_CHAPTERS, *titles],
        format_func=lambda value: titles.get(value, value),
        key=f"graph-chapter-{key}",
    )
    review = columns[2].multiselect(
        "Review status",
        list(REVIEW_LABELS),
        format_func=REVIEW_LABELS.get,
        placeholder="Any status",
        key=f"graph-review-{key}",
    )
    structure = columns[3].toggle(
        "Book structure",
        value=True,
        key=f"graph-structure-{key}",
        help="Draw chapters and sections as the branches of the tree. Off: only knowledge and its relationships.",
    )
    return GraphFilter(
        knowledge_types=frozenset(types),
        review_statuses=frozenset(review),
        chapter_id=next((chapter_id for chapter_id, _ in chapters if str(chapter_id) == chapter), None),
        include_structure=structure,
    )


# -- the library ---------------------------------------------------------------------------------------


def _render_library() -> None:
    st.caption(
        "Every book's ideas (the canonical groups of its knowledge) hang below the book; golden links are the "
        "relationships between them and the links between books. Ideas without any link are left out unless you ask "
        "for them. Built from suggestions too, until they are reviewed: switch on \"Reviewed only\" to see what a "
        "person has approved."
    )
    try:
        with session_scope() as session:
            books = dict(session.execute(select(Book.id, Book.title).order_by(Book.title)).all())
    except SQLAlchemyError:
        logger.exception("Could not load the library")
        st.error("Could not load the library. Check the database connection and the logs.")
        return
    if not books:
        st.info("No books yet. Upload a book first.")
        return

    columns = st.columns([3, 1.2, 1.2, 1.2])
    chosen_books = columns[0].multiselect("Books", list(books), format_func=books.get, placeholder="All books", key="graph_library_books")
    related = columns[1].toggle("\"Related\" links", value=True, key="graph_library_related",
                                help="Also draw the vague \"related to\" links.")
    reviewed = columns[2].toggle("Reviewed only", value=False, key="graph_library_reviewed",
                                 help="Only approved relationships and confirmed links between books.")
    isolated = columns[3].toggle("Unlinked ideas", value=False, key="graph_library_isolated",
                                 help="Also draw ideas that have no link.")
    chosen = LibraryFilter(frozenset(chosen_books), include_related=related, reviewed_only=reviewed, connected_only=not isolated)
    try:
        with session_scope() as session:
            graph = LibraryGraphService(session).graph(chosen)
    except SQLAlchemyError:
        logger.exception("Could not build the library graph")
        st.error("Could not build the library graph. Check the database connection and the logs.")
        return
    if not graph.ideas:
        st.info(
            "Nothing to draw yet. Group each book (Canonical screen), then link ideas: "
            "`python -m tools.suggest_relationships` and `python -m tools.link_books`."
            if related and not reviewed and not chosen_books else "No ideas match these settings."
        )
        return

    stat_tiles(
        [
            ("Ideas", graph.ideas),
            ("Links in books", graph.relations),
            ("Links across books", graph.cross_links),
            ("Clusters", graph.components),
            ("Largest cluster", graph.largest_component),
        ]
    )
    components.html(graph_html(graph), height=GRAPH_HEIGHT, scrolling=False)

    left, right = st.columns(2)
    with left:
        st.markdown("**Most connected ideas**")
        st.dataframe(
            [{"Idea": s.label, "Book": s.book_title, "Links": s.degree} for s in graph.most_connected],
            hide_index=True, width="stretch",
        )
    with right:
        st.markdown("**Ideas linked to another book**")
        if graph.bridges:
            st.dataframe(
                [{"Idea": s.label, "Book": s.book_title, "Links across": s.across_books} for s in graph.bridges],
                hide_index=True, width="stretch",
            )
        else:
            st.caption("None with these settings.")
    st.markdown("**Per book**")
    st.dataframe(
        [
            {"Book": row["book"], "Ideas": row["ideas"], "Linked": row["connected"], "Unlinked": row["isolated"],
             "Linked to another book": row["linked_to_other_books"]}
            for row in graph.per_book
        ],
        hide_index=True, width="stretch",
    )
