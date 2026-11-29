"""Phase 3, step 4: semantic search grouped by canonical entry, and its evaluation."""

import json
import math
from contextlib import contextmanager

import pytest
from pydantic import ValidationError
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from streamlit.testing.v1 import AppTest

from app.embeddings.providers import DEFAULT_MODEL, Embedding, EmbeddingError, EmbeddingModel
from app.evaluation.retrieval import (
    RetrievalDataset,
    RetrievalQuestion,
    item_keys,
    report_markdown,
    score_question,
    summarise,
)
from app.knowledge.normalise import Glossary
from app.knowledge.types import MemberDecision
from app.services.canonical_service import CanonicalService
from app.services.search_service import SearchFilter, SearchResult, SearchService, UnitHit
from database.models import KnowledgeUnit, KnowledgeUnitEmbedding
from tests.knowledge_helpers import StoredBook, store_book
from tests.ui_helpers import patch_ui

KEY = DEFAULT_MODEL.key
DIMS = DEFAULT_MODEL.dimensions


def direction(*values: float) -> list[float]:
    """A unit vector of the model's size pointing along the given leading values."""
    vector = list(values) + [0.0] * (DIMS - len(values))
    norm = math.sqrt(sum(v * v for v in vector))
    return [v / norm for v in vector]


def add_unit(session: Session, stored: StoredBook, title: str, vector: list[float] | None, kind: str = "concept", **fields) -> KnowledgeUnit:
    unit = KnowledgeUnit(
        book_id=stored.book.id, document_id=stored.document.id, knowledge_type=kind, title=title,
        content=f"About {title}.", details={"name": title}, page_start=3, page_end=4,
        source_snapshot=[{"role": "primary", "pages": [7, 8], "chapter": "Entropy", "section": "The second law",
                          "excerpt": f"The book on {title}.", "excerpt_is_quote": True,
                          "passage_id": str(stored.passages[0].id), "document_id": str(stored.document.id)}],
        **fields,
    )
    session.add(unit)
    session.commit()
    if vector is not None:
        session.add(KnowledgeUnitEmbedding(unit_id=unit.id, book_id=unit.book_id, model_key=KEY, dimension=DIMS,
                                           content_hash="0" * 64, embedding=vector))
        session.commit()
    return unit


@pytest.fixture
def stored(session: Session) -> StoredBook:
    return store_book(session)


def search(session: Session, vector, filters=None, k=10) -> list[SearchResult]:
    return SearchService(session).search_vector(vector, KEY, filters, k=k)


# -- search ------------------------------------------------------------------------------------------


def test_results_are_ordered_by_similarity_with_provenance(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0.1))
    add_unit(session, stored, "Heat engine", direction(0, 1))
    add_unit(session, stored, "Not embedded", None)

    results = search(session, direction(1, 0))

    assert [r.label for r in results] == ["Entropy", "Heat engine"]
    assert results[0].score > 0.99 and abs(results[1].score) < 1e-6
    hit = results[0].hits[0]
    assert (hit.page_start, hit.page_end, hit.chapter, hit.section, hit.excerpt, hit.excerpt_is_quote) == (
        7, 8, "Entropy", "The second law", "The book on Entropy.", True)
    assert hit.book_title == stored.book.title and hit.passage_id == stored.passages[0].id
    assert results[0].entry_id is None  # not grouped yet: a result of its own


def test_units_of_one_canonical_entry_are_one_result(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0.05))
    add_unit(session, stored, "entropy", direction(1, 0.1), "principle")
    add_unit(session, stored, "Entropies", direction(0.2, 1), "method")  # same group, far from the question
    add_unit(session, stored, "Heat", direction(0.9, 0.5))
    add_unit(session, stored, "Cold", direction(0.6, 0.8))  # the first idea that does not fit on the page
    CanonicalService(session).canonicalise_book(stored.book.id)

    results = search(session, direction(1, 0), k=2)

    assert [r.label for r in results] == ["Entropy", "Heat"]
    assert [h.knowledge_type for h in results[0].hits] == ["concept", "principle"]
    assert results[0].knowledge_types == ["concept", "principle"]
    assert results[0].canonical_key == "entropy" and results[0].other_members == 1  # the distant method


def test_a_single_result_still_lists_its_group_s_close_units(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    add_unit(session, stored, "entropy", direction(1, 0.1), "principle")
    add_unit(session, stored, "Heat", direction(1, 0.5))
    CanonicalService(session).canonicalise_book(stored.book.id)

    (result,) = search(session, direction(1, 0), k=1)

    assert [h.title for h in result.hits] == ["Entropy", "entropy"] and result.other_members == 0


def test_the_rest_of_a_group_is_counted_when_it_did_not_match(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    add_unit(session, stored, "entropy", direction(0, 1), "principle")
    for i in range(60):  # enough closer units that the second member is not among the candidates
        add_unit(session, stored, f"Filler {i}", direction(1, 0.5 + i / 100))
    CanonicalService(session).canonicalise_book(stored.book.id)

    result = next(r for r in search(session, direction(1, 0), k=1))

    assert result.label == "Entropy" and len(result.hits) == 1 and result.other_members == 1


def test_a_rejected_member_is_a_result_of_its_own(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    outsider = add_unit(session, stored, "entropy", direction(1, 0.1), "principle")
    service = CanonicalService(session)
    service.canonicalise_book(stored.book.id)
    member = next(m for g in service.groups(stored.book.id) for m in g.members if m.unit_id == outsider.id)
    service.decide(member.member_id, MemberDecision.REJECTED)

    results = search(session, direction(1, 0))

    assert len(results) == 2 and results[1].entry_id is None and results[1].hits[0].unit_id == outsider.id
    assert results[0].other_members == 0


def test_filters_narrow_the_search(session: Session, stored: StoredBook) -> None:
    other = store_book(session, "Statistical mechanics")
    add_unit(session, stored, "Entropy", direction(1, 0), source_status="verified")
    add_unit(session, stored, "Second law", direction(1, 0.2), "principle", review_status="approved")
    add_unit(session, other, "Boltzmann entropy", direction(1, 0.1))

    def labels(**filters) -> list[str]:
        return [r.label for r in search(session, direction(1, 0), SearchFilter(**filters))]

    assert labels(book_ids=frozenset({other.book.id})) == ["Boltzmann entropy"]
    assert labels(knowledge_types=frozenset({"principle"})) == ["Second law"]
    assert labels(source_statuses=frozenset({"verified"})) == ["Entropy"]
    assert labels(review_statuses=frozenset({"approved"})) == ["Second law"]
    assert labels(min_similarity=0.99) == ["Entropy", "Boltzmann entropy"]


def test_other_models_are_ignored_and_k_limits_the_results(session: Session, stored: StoredBook) -> None:
    for i in range(5):
        add_unit(session, stored, f"Unit {i}", direction(1, i / 10))

    assert len(search(session, direction(1, 0), k=3)) == 3
    assert SearchService(session).search_vector(direction(1, 0), "other@1024") == []


class FakeProvider:
    def __init__(self, vector=None, fail=False) -> None:
        self.model = DEFAULT_MODEL
        self.vector, self.fail, self.calls = vector, fail, []

    def embed(self, text: str) -> Embedding:
        self.calls.append(text)
        if self.fail:
            raise EmbeddingError("AWS rejected the credentials (ExpiredToken).")
        return Embedding(self.vector, 3)


def test_a_question_is_embedded_with_the_provider(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    provider = FakeProvider(direction(1, 0))

    results = SearchService(session, provider).search("What is entropy?")

    assert provider.calls == ["What is entropy?"] and results[0].label == "Entropy"
    with pytest.raises(ValueError):
        SearchService(session).search("no provider")


def test_coverage_per_book(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    add_unit(session, stored, "Heat", None)
    store_book(session, "Empty")

    coverage = {title: (done, total) for _, title, done, total in SearchService(session).coverage(KEY)}

    assert coverage == {stored.book.title: (1, 2), "Empty": (0, 0)}


# -- evaluation --------------------------------------------------------------------------------------


def hit(title: str, book_id) -> UnitHit:
    return UnitHit(None, book_id, "Book", "concept", title, "c", 0.5, 1, 1, None, None, None, False, "verified", "unreviewed")


def result(label: str, book_id, key=None, *titles: str) -> SearchResult:
    return SearchResult(None, label, key, [hit(t, book_id) for t in (titles or (label,))])


def dataset(**overrides) -> dict:
    return {
        "name": "t", "version": 1, "status": "draft", "author": "me",
        "questions": [{"id": "q1", "question": "What is an EBM?", "relevant": [["EBM", "energy-based model"], ["free energy"]]}],
    } | overrides


def test_a_dataset_is_validated() -> None:
    RetrievalDataset.model_validate(dataset())
    for bad in (
        dataset(status="reviewed"),  # needs a reviewer
        dataset(questions=[]),
        dataset(questions=[{"id": "q", "question": "?", "relevant": []}]),
        dataset(questions=[{"id": "q", "question": "?", "relevant": [[]]}]),
        dataset(questions=[{"id": "q", "question": "?", "relevant": [["a"]]}] * 2),  # duplicate id
        dataset(extra="field"),
    ):
        with pytest.raises(ValidationError):
            RetrievalDataset.model_validate(bad)
    assert not RetrievalDataset.model_validate(dataset(status="reviewed", reviewed_by="VN")).is_draft


def test_items_are_matched_by_key_with_the_book_s_acronyms() -> None:
    import uuid

    book = uuid.uuid4()
    glossary = Glossary.from_texts(["energy-based models (EBMs)"])
    question = RetrievalQuestion.model_validate(dataset()["questions"][0])
    items = [item_keys(item, [glossary]) for item in question.relevant]
    results = [
        result("Heat", book),
        result("Energy-based models (EBMs)", book, "energybased model"),
        result("unrelated label", book, None, "EBM"),  # a unit title that resolves through the glossary
        result("The free energy", book),
    ]

    outcome = score_question(question, results, items, lambda _: glossary, frozenset({"energybased model"}))

    assert outcome.found == {0: 2, 1: 4} and outcome.relevant_ranks == [2, 3, 4]
    assert (outcome.recall, outcome.reciprocal_rank, outcome.hit_at_1) == (1.0, 0.5, False)
    assert outcome.unknown_items == ["free energy"]  # no entry of the library is called that


def test_the_summary_averages_over_questions_and_a_draft_is_labelled() -> None:
    import uuid

    book = uuid.uuid4()
    data = RetrievalDataset.model_validate(dataset(questions=[
        {"id": "a", "question": "?", "relevant": [["heat"]]},
        {"id": "b", "question": "?", "relevant": [["cold"], ["ice"]]},
    ]))
    outcomes = [
        score_question(data.questions[0], [result("Heat", book)], [frozenset({"heat"})], lambda _: Glossary({})),
        score_question(data.questions[1], [result("x", book), result("Ice", book)], [frozenset({"cold"}), frozenset({"ice"})], lambda _: Glossary({})),
    ]

    summary = summarise(outcomes, 10)

    assert (summary.recall_at_k, summary.mrr, summary.hit_at_1) == (0.75, 0.75, 0.5)
    report = report_markdown(data, summary, outcomes, KEY)
    assert "**Draft.**" in report and "recall@10 (DRAFT dataset: not a quality figure) | 0.75" in report
    assert "| b: ? | 0.50 | 2 | cold |" in report


# -- the command-line tool ---------------------------------------------------------------------------


@pytest.fixture
def tool(monkeypatch, engine: Engine, tmp_path):
    import tools.evaluate_retrieval as module

    @contextmanager
    def scope():
        local = Session(bind=engine, autoflush=False, expire_on_commit=False)
        try:
            yield local
        finally:
            local.close()

    monkeypatch.setattr(module, "session_scope", scope)
    monkeypatch.setattr(module, "RESULTS_DIR", tmp_path / "results")
    monkeypatch.setattr(module, "PROJECT_ROOT", tmp_path)
    provider = FakeProvider(direction(1, 0))
    monkeypatch.setattr(module, "TitanEmbeddingProvider", lambda *a, **k: provider)
    module.provider = provider
    return module


def test_the_tool_sends_nothing_without_yes_and_reports_with_it(session: Session, stored: StoredBook, tool, tmp_path, capsys) -> None:
    add_unit(session, stored, "Entropy", direction(1, 0))
    add_unit(session, stored, "Heat", direction(0, 1))
    CanonicalService(session).canonicalise_book(stored.book.id)
    path = tmp_path / "set.json"
    path.write_text(json.dumps(dataset(questions=[{"id": "q1", "book": "Thermo", "question": "What is entropy?", "relevant": [["entropy"], ["heat"]]}])))

    assert tool.main(["--dataset", str(path)], environ={}) == 0
    assert "Nothing sent" in capsys.readouterr().out and tool.provider.calls == []

    assert tool.main(["--dataset", str(path), "--yes", "-k", "1"], environ={}) == 0
    out = capsys.readouterr().out
    assert "recall@1 0.50  MRR 1.00  hit@1 1.00 (draft)" in out
    report = next((tmp_path / "results").glob("retrieval-t-*.md")).read_text()
    assert "DRAFT" in report and "| q1: What is entropy? | 0.50 | 1 | heat |" in report


def test_the_tool_refuses_an_invalid_dataset(tool, tmp_path, capsys) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps(dataset(questions=[])))

    assert tool.main(["--dataset", str(path)], environ={}) == 2
    assert tool.main(["--dataset", str(tmp_path / "missing.json")], environ={}) == 2


def test_the_shipped_dataset_is_valid_and_marked_as_a_draft() -> None:
    from app.evaluation.retrieval import load_dataset

    shipped = load_dataset("library_v1")
    assert shipped.is_draft and shipped.reviewed_by is None


# -- the screen --------------------------------------------------------------------------------------


def search_app() -> None:
    from app.ui.search import render_search_page

    render_search_page()


def run_page() -> AppTest:
    at = AppTest.from_function(search_app, default_timeout=30)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def test_the_screen_explains_when_nothing_is_embedded(session: Session, settings, engine: Engine, monkeypatch) -> None:
    stored = store_book(session)
    add_unit(session, stored, "Entropy", None)
    patch_ui(monkeypatch, engine, settings, None)

    at = run_page()

    assert any("tools.embed_knowledge" in i.value for i in at.info)


def test_the_screen_searches_and_shows_sources(session: Session, settings, engine: Engine, monkeypatch) -> None:
    stored = store_book(session)
    add_unit(session, stored, "Entropy", direction(1, 0))
    add_unit(session, stored, "Heat", None)
    patch_ui(monkeypatch, engine, settings, None)
    provider = FakeProvider(direction(1, 0))
    monkeypatch.setattr("app.ui.search.get_provider", lambda: provider)

    at = run_page()
    assert any("Not yet searchable: 1 unit(s)" in c.value for c in at.caption)
    at.text_input(key="search_question").input("What is entropy?")
    next(b for b in at.button if b.label == "Search").click().run()

    assert not at.exception, [e.value for e in at.exception]
    assert any("1. Entropy" in m.value and "similarity 1.00" in m.value for m in at.markdown)
    assert any("The book on Entropy." == c.value for c in at.code)
    assert provider.calls == ["What is entropy?"]

    at.run()  # a rerun reuses the question's vector
    assert provider.calls == ["What is entropy?"]


def test_the_screen_reports_an_embedding_failure(session: Session, settings, engine: Engine, monkeypatch) -> None:
    stored = store_book(session)
    add_unit(session, stored, "Entropy", direction(1, 0))
    patch_ui(monkeypatch, engine, settings, None)
    monkeypatch.setattr("app.ui.search.get_provider", lambda: FakeProvider(fail=True))

    at = run_page()
    at.text_input(key="search_question").input("What is entropy?")
    next(b for b in at.button if b.label == "Search").click().run()

    assert any("Could not embed the question" in e.value for e in at.error)
