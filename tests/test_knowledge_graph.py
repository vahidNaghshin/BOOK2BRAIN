"""The knowledge graph: the book's structure as a tree, knowledge units as leaves, relationships across it."""

import json

from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.services.knowledge_graph_service import BOOK, GraphFilter, KnowledgeGraphService
from app.ui.graph import graph_html, script_json
from database.models import KnowledgeRelationship, KnowledgeUnit
from tests.knowledge_helpers import StoredBook, store_book
from tests.ui_helpers import patch_ui


def add_unit(session: Session, stored: StoredBook, title: str, kind: str = "concept", *, section: bool = True, **fields) -> KnowledgeUnit:
    unit = KnowledgeUnit(
        book_id=stored.book.id, document_id=stored.document.id, knowledge_type=kind, title=title,
        content=f"About {title}.", details={"name": title}, chapter_node_id=stored.chapter.id,
        section_node_id=stored.section.id if section else None, page_start=3, page_end=4, **fields,
    )
    session.add(unit)
    session.commit()
    return unit


def links(graph, kind: str) -> set[tuple[str, str]]:
    return {(link["source"], link["target"]) for link in graph.links if link["kind"] == kind}


def test_the_book_is_the_root_and_units_hang_below_their_section(session: Session) -> None:
    stored = store_book(session)
    in_section = add_unit(session, stored, "Entropy")
    in_chapter = add_unit(session, stored, "Second law", "principle", section=False)

    graph = KnowledgeGraphService(session).graph(stored.document.id)

    tree = links(graph, "contains")
    assert (BOOK, str(stored.chapter.id)) in tree
    assert (str(stored.chapter.id), str(stored.section.id)) in tree
    assert (str(stored.section.id), str(in_section.id)) in tree
    assert (str(stored.chapter.id), str(in_chapter.id)) in tree
    assert (graph.unit_count, graph.structure_count, graph.type_counts) == (2, 2, {"concept": 1, "principle": 1})
    assert graph.nodes[0] == {"id": BOOK, "kind": "book", "group": "book", "label": stored.book.title, "depth": 0}
    targets = [link["target"] for link in graph.links if link["kind"] == "contains"]
    assert len(targets) == len(set(targets))  # every node has exactly one parent: it is a tree


def test_relationships_run_across_the_tree_and_need_both_ends(session: Session) -> None:
    stored = store_book(session)
    concept, principle = add_unit(session, stored, "Entropy"), add_unit(session, stored, "Second law", "principle")
    session.add(
        KnowledgeRelationship(
            book_id=stored.book.id, source_unit_id=concept.id, target_unit_id=principle.id,
            relationship_type="part_of", origin="extracted",
        )
    )
    session.commit()
    service = KnowledgeGraphService(session)

    everything = service.graph(stored.document.id)
    only_concepts = service.graph(stored.document.id, GraphFilter(knowledge_types=frozenset({"concept"})))

    assert links(everything, "relation") == {(str(concept.id), str(principle.id))}
    assert everything.relationship_count == 1
    assert next(l for l in everything.links if l["kind"] == "relation")["label"] == "part of"
    assert only_concepts.unit_count == 1 and only_concepts.relationship_count == 0


def test_filters_choose_the_units_and_only_the_structure_they_need(session: Session) -> None:
    stored = store_book(session)
    add_unit(session, stored, "Entropy", review_status="approved")
    add_unit(session, stored, "Heat", section=False)
    service = KnowledgeGraphService(session)

    approved = service.graph(stored.document.id, GraphFilter(review_statuses=frozenset({"approved"})))
    flat = service.graph(stored.document.id, GraphFilter(include_structure=False))
    nothing = service.graph(stored.document.id, GraphFilter(knowledge_types=frozenset({"equation"})))

    assert [n["label"] for n in approved.nodes if n["kind"] == "unit"] == ["Entropy"]
    assert {n["kind"] for n in flat.nodes} == {"unit"} and flat.links == [] and flat.structure_count == 0
    assert nothing.unit_count == 0 and [n["kind"] for n in nothing.nodes] == ["book"]
    assert service.chapters(stored.document.id) == [(stored.chapter.id, "Entropy")]


def test_long_text_is_shortened_for_the_view(session: Session) -> None:
    stored = store_book(session)
    unit = add_unit(session, stored, "T" * 400)
    unit.content = "word " * 400
    session.commit()

    node = next(n for n in KnowledgeGraphService(session).graph(stored.document.id).nodes if n["kind"] == "unit")

    assert len(node["label"]) == 120 and node["label"].endswith("…")
    assert len(node["summary"]) <= 420 and node["pages"] == "pp. 3–4"


def test_book_and_model_text_cannot_break_out_of_the_page() -> None:
    hostile = {"label": "</script><script>alert(1)</script>", "summary": "a & b <img src=x onerror=1> \u2028"}

    embedded = script_json(hostile)

    assert "<" not in embedded and ">" not in embedded and "&" not in embedded and "\u2028" not in embedded
    assert json.loads(embedded) == hostile  # and it is still the same data


def test_the_view_embeds_the_graph_in_the_template(session: Session) -> None:
    stored = store_book(session)
    add_unit(session, stored, "</script>Entropy")

    html = graph_html(KnowledgeGraphService(session).graph(stored.document.id))

    assert "__GRAPH_JSON__" not in html
    assert html.count("</script>") == 2  # the engine and the view: none from the data
    assert "\\u003c/script\\u003eEntropy" in html


# -- the screen --------------------------------------------------------------------------------


def graph_app() -> None:
    from app.ui.graph import render_graph_page

    render_graph_page()


def run_page() -> AppTest:
    at = AppTest.from_function(graph_app, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_the_screen_points_to_extraction_when_there_is_no_knowledge(session: Session, settings, engine: Engine, monkeypatch) -> None:
    store_book(session)
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert any("Nothing has been extracted" in i.value for i in at.info)
    assert any(b.key == "graph_go_extraction" for b in at.button)


def test_the_screen_shows_the_numbers_and_reacts_to_filters(session: Session, settings, engine: Engine, monkeypatch) -> None:
    stored = store_book(session)
    add_unit(session, stored, "Entropy")
    add_unit(session, stored, "Second law", "principle")
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()
    tiles = " ".join(h.proto.body for h in at.get("html"))
    assert "<b>2</b><span>Knowledge units</span>" in tiles and not at.info

    next(m for m in at.multiselect if m.key == f"graph-types-{stored.document.id}").select("equation").run()
    assert not at.exception
    assert any("No knowledge matches these filters" in i.value for i in at.info)
