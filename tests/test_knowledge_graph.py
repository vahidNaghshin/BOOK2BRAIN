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


# -- the library (Phase 3, step 8) ----------------------------------------------------------------------------


def library_book(session: Session, title: str, titles: list[tuple[str, str]]):
    from app.services.canonical_service import CanonicalService

    stored = store_book(session, title)
    units = {name: add_unit(session, stored, name, kind) for name, kind in titles}
    CanonicalService(session).canonicalise_book(stored.book.id)
    return stored, units


def entry(session: Session, unit: KnowledgeUnit):
    from sqlalchemy import select

    from database.models import CanonicalMember

    return session.scalar(select(CanonicalMember.entry_id).where(CanonicalMember.unit_id == unit.id))


def relate(session: Session, stored: StoredBook, source: KnowledgeUnit, target: KnowledgeUnit, kind: str, **fields) -> None:
    session.add(KnowledgeRelationship(book_id=stored.book.id, source_unit_id=source.id, target_unit_id=target.id,
                                      relationship_type=kind, origin=fields.pop("origin", "ai_suggested"), **fields))
    session.commit()


def cross_link(session: Session, a, b, relation: str = "same", **fields) -> None:
    from database.models import CanonicalEntry, CanonicalLink

    first, second = sorted((a, b))
    session.add(CanonicalLink(source_entry_id=first, source_book_id=session.get(CanonicalEntry, first).book_id,
                              target_entry_id=second, target_book_id=session.get(CanonicalEntry, second).book_id,
                              relation=relation, match_method="llm", **fields))
    session.commit()


def test_the_library_draws_ideas_below_their_books_with_links_lifted_to_ideas(session: Session) -> None:
    from app.services.knowledge_graph_service import LibraryGraphService

    ebm, u = library_book(session, "Energy models", [("Entropy", "concept"), ("entropy", "principle"), ("Heat", "evidence"),
                                                     ("Alone", "concept")])
    av, v = library_book(session, "Audio-visual", [("Disorder", "concept")])
    relate(session, ebm, u["Heat"], u["Entropy"], "supports", origin="extracted")
    relate(session, ebm, u["Heat"], u["entropy"], "supports")  # same two ideas: one link
    relate(session, ebm, u["Entropy"], u["entropy"], "related_to")  # inside one idea: not drawn
    cross_link(session, entry(session, u["Entropy"]), entry(session, v["Disorder"]), "broader")

    graph = LibraryGraphService(session).graph()

    ids = {n["id"]: n for n in graph.nodes}
    entropy, heat, disorder = (str(entry(session, x)) for x in (u["Entropy"], u["Heat"], v["Disorder"]))
    assert set(ids) == {f"book:{ebm.book.id}", f"book:{av.book.id}", entropy, heat, disorder}  # "Alone" has no link
    assert ids[entropy]["group"] in ("concept", "principle") and "2 unit(s)" in ids[entropy]["summary"]
    contains = {(l["source"], l["target"]) for l in graph.links if l["kind"] == "contains"}
    assert (f"book:{ebm.book.id}", entropy) in contains and (f"book:{av.book.id}", disorder) in contains
    relations = [l for l in graph.links if l["kind"] == "relation"]
    within = next(l for l in relations if {l["source"], l["target"]} == {heat, entropy})
    assert within["label"] == "supports" and within["origin"] == "extracted"
    across = next(l for l in relations if {l["source"], l["target"]} == {entropy, disorder})
    assert across["label"] == "broader than (across books)" and across["origin"] == "across_books"
    assert (graph.ideas, graph.relations, graph.cross_links, graph.components, graph.largest_component) == (3, 1, 1, 1, 3)
    assert graph.most_connected[0].label == "Entropy" and graph.most_connected[0].degree == 2
    assert [(b.label, b.across_books) for b in graph.bridges] == [("Entropy", 1), ("Disorder", 1)]  # then by links
    assert {r["book"]: (r["ideas"], r["connected"], r["isolated"], r["linked_to_other_books"]) for r in graph.per_book} == {
        "Energy models": (3, 2, 1, 1), "Audio-visual": (1, 1, 0, 1)}


def test_library_filters(session: Session) -> None:
    from app.services.knowledge_graph_service import LibraryFilter, LibraryGraphService

    ebm, u = library_book(session, "Energy models", [("Entropy", "concept"), ("Heat", "evidence"), ("Work", "concept"),
                                                     ("Alone", "concept")])
    av, v = library_book(session, "Audio-visual", [("Disorder", "concept")])
    relate(session, ebm, u["Heat"], u["Entropy"], "supports", review_status="approved")
    relate(session, ebm, u["Work"], u["Entropy"], "related_to")
    relate(session, ebm, u["Alone"], u["Work"], "depends_on", review_status="rejected")  # never drawn
    cross_link(session, entry(session, u["Entropy"]), entry(session, v["Disorder"]), "related")
    service = LibraryGraphService(session)

    def labels(**fields) -> set[str]:
        return {n["label"] for n in service.graph(LibraryFilter(**fields)).nodes if n["kind"] == "unit"}

    assert labels() == {"Entropy", "Heat", "Work", "Disorder"}
    assert labels(include_related=False) == {"Entropy", "Heat"}
    assert labels(reviewed_only=True) == {"Entropy", "Heat"}
    assert labels(connected_only=False) == {"Entropy", "Heat", "Work", "Alone", "Disorder"}
    assert labels(book_ids=frozenset({av.book.id}), connected_only=False) == {"Disorder"}
    assert labels(book_ids=frozenset({av.book.id})) == set()  # its only link goes to a book that is not drawn


def test_the_screen_shows_the_library(session: Session, settings, engine: Engine, monkeypatch) -> None:
    ebm, u = library_book(session, "Energy models", [("Entropy", "concept"), ("Heat", "evidence")])
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()
    at.radio(key="graph_mode").set_value("Library").run()
    assert not at.exception and any("Nothing to draw yet" in i.value for i in at.info)

    relate(session, ebm, u["Heat"], u["Entropy"], "supports")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    tiles = " ".join(h.proto.body for h in at.get("html"))
    assert "<b>2</b><span>Ideas</span>" in tiles and "<b>1</b><span>Links in books</span>" in tiles
    assert len(at.dataframe) == 2  # most connected and per book; no idea is linked to another book
    assert any("None with these settings" in c.value for c in at.caption)
