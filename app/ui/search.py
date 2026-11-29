"""Search screen: ask a question in plain words and find the knowledge that answers it, with its source.

The question is embedded with Titan Text Embeddings v2 (the model the units were embedded with) and compared by
meaning, not by words. Results are grouped by canonical entry, so one idea extracted several times is one result.
"""

import logging

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from app.embeddings.providers import DEFAULT_MODEL, EmbeddingError, EmbeddingProvider, TitanEmbeddingProvider
from app.extraction.settings import load_environment
from app.knowledge.types import KnowledgeType
from app.services.search_service import SearchFilter, SearchResult, SearchService, UnitHit
from app.ui.formatting import format_pages, verbatim
from app.ui.navigation import goto
from database.connection import session_scope

logger = logging.getLogger(__name__)

RESULTS = 10
_VECTORS_KEY = "search_query_vectors"
_EXCERPT = 400
SOURCE_LABELS = {"verified": "Verified", "unverified": "Unverified", "invalid": "Invalid"}


def get_provider() -> EmbeddingProvider:
    return TitanEmbeddingProvider(environ=load_environment())


def query_vector(question: str) -> list[float]:
    """The question's vector, embedded once per session (a rerun of the screen does not call the model again)."""
    cache: dict = st.session_state.setdefault(_VECTORS_KEY, {})
    key = (DEFAULT_MODEL.key, " ".join(question.split()).casefold())
    if key not in cache:
        cache[key] = get_provider().embed(question).vector
    return cache[key]


def render_search_page() -> None:
    st.header("Search")
    st.caption(
        "Ask a question in your own words. The knowledge of your books is compared by meaning, the same idea found "
        "several times is shown once, and every result points to its page and quote."
    )
    try:
        with session_scope() as session:
            coverage = SearchService(session).coverage(DEFAULT_MODEL.key)
    except SQLAlchemyError:
        logger.exception("Could not load search coverage")
        st.error("Could not reach the database. Check the connection and that migrations have been applied.")
        return
    searchable = [(book_id, title) for book_id, title, embedded, _ in coverage if embedded]
    if not searchable:
        st.info(
            "No knowledge has been embedded yet. Run `python -m tools.embed_knowledge --all --yes` "
            "(it uses your AWS Bedrock sign-in)."
        )
        return
    missing = [(title, total - embedded) for _, title, embedded, total in coverage if total > embedded]
    if missing:
        st.caption("Not yet searchable: " + "; ".join(f"{n} unit(s) of {verbatim(t)}" for t, n in missing) + ".")

    with st.form("search_form", border=False):
        question = st.text_input("Question", key="search_question", placeholder="e.g. How do you avoid collapse in a joint embedding architecture?")
        columns = st.columns([3, 2, 1.2])
        titles = dict(searchable)
        books = columns[0].multiselect("Books", list(titles), format_func=titles.get, placeholder="All books", key="search_books")
        types = columns[1].multiselect(
            "Kinds of knowledge", [t.value for t in KnowledgeType], format_func=str.capitalize, placeholder="All kinds", key="search_types"
        )
        verified = columns[2].toggle("Verified sources only", key="search_verified")
        submitted = st.form_submit_button("Search", type="primary")

    if not question.strip():
        return
    if not submitted and not st.session_state.get(_VECTORS_KEY):
        return
    try:
        vector = query_vector(question)
    except EmbeddingError as exc:
        st.error(f"Could not embed the question: {exc}")
        return
    filters = SearchFilter(
        book_ids=frozenset(books), knowledge_types=frozenset(types),
        source_statuses=frozenset({"verified"}) if verified else frozenset(),
    )
    with session_scope() as session:
        results = SearchService(session).search_vector(vector, DEFAULT_MODEL.key, filters, k=RESULTS)
    if not results:
        st.info("Nothing matches these filters.")
        return
    st.caption(
        f"{len(results)} results, closest first. Similarity is the cosine of the two vectors: around 0.5 is already a "
        "close match for a question; it is a ranking signal, not a measure of correctness."
    )
    for rank, result in enumerate(results, start=1):
        _render_result(rank, result)


def _render_result(rank: int, result: SearchResult) -> None:
    with st.container(border=True):
        st.markdown(
            f"**{rank}. {verbatim(result.label)}** · similarity {result.score:.2f}  \n"
            f"{verbatim(result.book_title)} · {', '.join(result.knowledge_types)}"
        )
        _render_hit(result.hits[0], key=f"{rank}-0")
        more = result.hits[1:]
        if more or result.other_members:
            parts = [f"{len(more)} more matching unit(s)"] if more else []
            if result.other_members:
                parts.append(f"{result.other_members} more unit(s) in this group")
            label = ", ".join(parts)
            with st.expander(label):
                for index, hit in enumerate(more, start=1):
                    st.markdown(f"**{verbatim(hit.title)}** · {hit.knowledge_type} · {hit.similarity:.2f}")
                    _render_hit(hit, key=f"{rank}-{index}", show_title=False)
                if result.other_members:
                    st.caption("The rest of the group is on the Canonical screen.")


def _render_hit(hit: UnitHit, key: str, show_title: bool = True) -> None:
    content = " ".join(hit.content.split())
    if show_title and hit.title.casefold() != content.casefold():
        st.markdown(f"*{verbatim(hit.title)}* · {hit.knowledge_type}")
    st.markdown(verbatim(content if len(content) <= _EXCERPT else content[: _EXCERPT - 1] + "…"))
    where = " › ".join(verbatim(p) for p in (hit.chapter, hit.section) if p)
    pages = format_pages(hit.page_start, hit.page_end)
    st.caption(f"{pages}{' · ' + where if where else ''} · source {SOURCE_LABELS.get(hit.source_status, hit.source_status).lower()}")
    if hit.excerpt:
        excerpt = " ".join(hit.excerpt.split())
        excerpt = excerpt if len(excerpt) <= _EXCERPT else excerpt[: _EXCERPT - 1] + "…"
        st.code(excerpt, language=None, wrap_lines=True) if hit.excerpt_is_quote else st.caption(verbatim(excerpt))
    if hit.passage_id and st.button("Open the passage", key=f"search_open_{key}_{hit.unit_id}"):
        goto("Passages", document_id=hit.document_id, passage_id=hit.passage_id)
