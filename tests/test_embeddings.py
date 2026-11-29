"""Phase 3, step 3: embeddings of knowledge units (Titan v2 on Bedrock), stored per model and kept current."""

import hashlib
import io
import json
import math
from contextlib import contextmanager

import pytest
from botocore.exceptions import ClientError
from sqlalchemy import inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.embeddings.providers import (
    TITAN_V2,
    Embedding,
    EmbeddingError,
    EmbeddingModel,
    TitanEmbeddingProvider,
)
from app.services.embedding_service import EmbeddingService, content_hash, embedding_text
from database.models import KnowledgeUnit, KnowledgeUnitEmbedding
from tests.knowledge_helpers import StoredBook, store_book

DIMS = 8


def add_unit(session: Session, stored: StoredBook, title: str, kind: str = "concept", content: str | None = None) -> KnowledgeUnit:
    unit = KnowledgeUnit(
        book_id=stored.book.id, document_id=stored.document.id, knowledge_type=kind, title=title,
        content=content or f"About {title}.", details={"name": title}, page_start=3, page_end=4,
    )
    session.add(unit)
    session.commit()
    return unit


def unit_vector(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in values)) or 1.0
    return [v / norm for v in values]


class FakeProvider:
    """Deterministic vectors from the text; can be told to fail."""

    def __init__(self, fail_on: str | None = None, fail_always: bool = False, key: str = "m", dims: int = DIMS) -> None:
        self.model = EmbeddingModel("fake", key, dims)
        self.calls: list[str] = []
        self.fail_on, self.fail_always = fail_on, fail_always

    def embed(self, text: str) -> Embedding:
        self.calls.append(text)
        if self.fail_always or (self.fail_on and self.fail_on in text):
            raise EmbeddingError("AWS rejected the credentials (ExpiredToken).")
        digest = hashlib.sha256(text.encode()).digest() * (self.model.dimensions // 32 + 1)
        return Embedding(unit_vector([b - 128 for b in digest[: self.model.dimensions]]), input_tokens=len(text.split()))


@pytest.fixture
def stored(session: Session) -> StoredBook:
    return store_book(session)


def vectors(session: Session) -> dict:
    return {row.unit_id: row for row in session.scalars(select(KnowledgeUnitEmbedding))}


# -- what is embedded --------------------------------------------------------------------------------


def test_the_embedded_text_names_type_and_title_and_skips_a_repeated_summary() -> None:
    assert embedding_text("concept", "Free  energy", "The log of a sum.", "The log of a sum.") == "concept: Free energy\nThe log of a sum."
    assert embedding_text("method", "PCA", "Steps.", "Project onto components.") == "method: PCA\nProject onto components.\nSteps."
    assert len(content_hash("x")) == 64


# -- embedding a book --------------------------------------------------------------------------------


def test_every_unit_of_the_book_gets_one_vector_for_the_model(session: Session, stored: StoredBook) -> None:
    units = [add_unit(session, stored, t) for t in ("Entropy", "Second law", "Heat")]
    other = store_book(session, "Other")
    add_unit(session, other, "Not this one")
    provider = FakeProvider()

    report = EmbeddingService(session).embed_book(stored.book.id, provider)

    stored_vectors = vectors(session)
    assert set(stored_vectors) == {u.id for u in units}
    row = stored_vectors[units[0].id]
    assert (row.model_key, row.dimension, len(row.embedding), row.book_id) == ("fake:m@8", 8, 8, stored.book.id)
    assert (report.units, report.embedded, report.unchanged, report.failed) == (3, 3, 0, 0)
    assert report.input_tokens == sum(len(t.split()) for t in provider.calls)


def test_embedding_again_sends_nothing_for_unchanged_units(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy")
    service = EmbeddingService(session)
    service.embed_book(stored.book.id, FakeProvider())
    provider = FakeProvider()

    report = service.embed_book(stored.book.id, provider)

    assert provider.calls == [] and (report.embedded, report.unchanged) == (0, 1)
    assert service.pending(stored.book.id, "fake:m@8") == (0, 0)


def test_a_unit_whose_text_changed_is_embedded_again_in_place(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    service = EmbeddingService(session)
    service.embed_book(stored.book.id, FakeProvider())
    first = vectors(session)[unit.id]
    old_hash, row_id = first.content_hash, first.id

    unit.content = "Entropy measures disorder."
    session.commit()
    report = service.embed_book(stored.book.id, FakeProvider())
    session.expire_all()

    again = vectors(session)[unit.id]
    assert report.refreshed == 1 and again.id == row_id and again.content_hash != old_hash


def test_another_model_adds_vectors_beside_the_first(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    service = EmbeddingService(session)
    service.embed_book(stored.book.id, FakeProvider(key="a"))
    service.embed_book(stored.book.id, FakeProvider(key="b"))

    keys = set(session.scalars(select(KnowledgeUnitEmbedding.model_key).where(KnowledgeUnitEmbedding.unit_id == unit.id)))
    assert keys == {"fake:a@8", "fake:b@8"}


def test_a_failed_unit_is_reported_and_retried_next_time(session: Session, stored: StoredBook) -> None:
    add_unit(session, stored, "Entropy")
    bad = add_unit(session, stored, "Broken")
    service = EmbeddingService(session)

    report = service.embed_book(stored.book.id, FakeProvider(fail_on="Broken"))
    assert (report.embedded, report.failed, report.errors) == (1, 1, ["AWS rejected the credentials (ExpiredToken)."])

    retry = service.embed_book(stored.book.id, FakeProvider())
    assert (retry.embedded, retry.unchanged) == (1, 1) and bad.id in vectors(session)


def test_repeated_failures_stop_the_run(session: Session, stored: StoredBook) -> None:
    for i in range(8):
        add_unit(session, stored, f"Unit {i}")
    provider = FakeProvider(fail_always=True)

    report = EmbeddingService(session).embed_book(stored.book.id, provider)

    assert report.stopped_early and report.failed == 5 and len(provider.calls) == 5


def test_a_limit_embeds_only_that_many(session: Session, stored: StoredBook) -> None:
    for i in range(4):
        add_unit(session, stored, f"Unit {i}")

    service = EmbeddingService(session)
    count, characters = service.pending(stored.book.id, "fake:m@8", limit=2)
    report = service.embed_book(stored.book.id, FakeProvider(), limit=2)

    assert report.embedded == 2 and len(vectors(session)) == 2
    assert count == 2 and characters == len(embedding_text("concept", "Unit 0", "About Unit 0.")) * 2


def test_embedding_never_changes_a_unit(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    before = (unit.title, unit.content, unit.updated_at)

    EmbeddingService(session).embed_book(stored.book.id, FakeProvider())
    session.expire_all()

    again = session.get(KnowledgeUnit, unit.id)
    assert (again.title, again.content, again.updated_at) == before


def test_a_missing_book_says_so(session: Session) -> None:
    import uuid

    with pytest.raises(EmbeddingError):
        EmbeddingService(session).embed_book(uuid.uuid4(), FakeProvider())


# -- similarity --------------------------------------------------------------------------------------


def put(session: Session, unit: KnowledgeUnit, vector: list[float], key: str = "fake:m@8") -> None:
    session.add(
        KnowledgeUnitEmbedding(
            unit_id=unit.id, book_id=unit.book_id, model_key=key, dimension=len(vector),
            content_hash="0" * 64, embedding=unit_vector(vector),
        )
    )
    session.commit()


def test_neighbours_are_ordered_by_cosine_similarity_and_can_be_limited_to_a_book(session: Session, stored: StoredBook) -> None:
    other = store_book(session, "Other")
    query = add_unit(session, stored, "Entropy")
    close = add_unit(session, stored, "Disorder")
    far = add_unit(session, stored, "Heat engine")
    elsewhere = add_unit(session, other, "Entropy (statistical)")
    put(session, query, [1, 0, 0, 0, 0, 0, 0, 0])
    put(session, close, [0.9, 0.1, 0, 0, 0, 0, 0, 0])
    put(session, far, [0, 0, 1, 0, 0, 0, 0, 0])
    put(session, elsewhere, [0.95, 0.05, 0, 0, 0, 0, 0, 0])
    put(session, far, [1, 0, 0, 0], key="other:model@4")  # another model is never compared
    service = EmbeddingService(session)

    everywhere = service.neighbours(query.id, "fake:m@8")
    assert [n.title for n in everywhere] == ["Entropy (statistical)", "Disorder", "Heat engine"]
    assert everywhere[0].similarity > everywhere[1].similarity > 0.9 > everywhere[2].similarity == 0.0
    assert [n.title for n in service.neighbours(query.id, "fake:m@8", same_book=True)] == ["Disorder", "Heat engine"]
    assert [n.title for n in service.neighbours(query.id, "fake:m@8", same_book=False)] == ["Entropy (statistical)"]
    assert service.neighbours(query.id, "fake:m@8", k=1)[0].title == "Entropy (statistical)"
    assert service.neighbours(query.id, "missing@1") == []


def test_coverage_counts_vectors_of_the_model(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    add_unit(session, stored, "Heat")
    put(session, unit, [1, 0, 0, 0, 0, 0, 0, 0])

    assert EmbeddingService(session).coverage(stored.book.id, "fake:m@8") == (1, 2)


# -- the database ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [{"dimension": 3}, {"dimension": 0, "embedding": []}, {"content_hash": "short"}, {"input_tokens": -1}],
)
def test_the_database_rejects_invalid_vectors(session: Session, stored: StoredBook, fields) -> None:
    unit = add_unit(session, stored, "Entropy")
    base = {"unit_id": unit.id, "book_id": unit.book_id, "model_key": "k", "dimension": 2, "content_hash": "0" * 64, "embedding": [1.0, 0.0]}
    session.add(KnowledgeUnitEmbedding(**(base | fields)))
    with pytest.raises(Exception):  # IntegrityError, or DataError for an empty vector
        session.commit()


def test_one_vector_per_unit_and_model(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    put(session, unit, [1, 0, 0, 0, 0, 0, 0, 0])
    with pytest.raises(IntegrityError):
        put(session, unit, [0, 1, 0, 0, 0, 0, 0, 0])


def test_a_vector_must_carry_its_unit_s_book(session: Session, stored: StoredBook) -> None:
    other = store_book(session, "Other")
    unit = add_unit(session, stored, "Entropy")
    session.add(KnowledgeUnitEmbedding(unit_id=unit.id, book_id=other.book.id, model_key="k", dimension=1, content_hash="0" * 64, embedding=[1.0]))
    with pytest.raises(IntegrityError):
        session.commit()


def test_deleting_a_unit_deletes_its_vectors(session: Session, stored: StoredBook) -> None:
    unit = add_unit(session, stored, "Entropy")
    put(session, unit, [1, 0, 0, 0, 0, 0, 0, 0])

    session.delete(unit)
    session.commit()

    assert vectors(session) == {}


def test_the_foreign_key_cascades(engine: Engine) -> None:
    keys = inspect(engine).get_foreign_keys("knowledge_unit_embeddings")
    assert [(sorted(k["constrained_columns"]), k["options"].get("ondelete")) for k in keys] == [(["book_id", "unit_id"], "CASCADE")]


# -- the Titan provider ------------------------------------------------------------------------------


class FakeBedrock:
    def __init__(self, responses: list) -> None:
        self.responses = responses
        self.requests: list[dict] = []

    def invoke_model(self, **kwargs):
        self.requests.append(kwargs)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return {"body": io.BytesIO(json.dumps(response).encode())}


def client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": "nope"}}, "InvokeModel")


def test_titan_is_called_with_the_text_size_and_normalisation() -> None:
    client = FakeBedrock([{"embedding": [0.5] * 256, "inputTextTokenCount": 7}])
    provider = TitanEmbeddingProvider(256, environ={}, client=client)

    result = provider.embed("  concept:   Entropy \n About it. ")

    request = client.requests[0]
    assert request["modelId"] == TITAN_V2 == "amazon.titan-embed-text-v2:0"
    assert json.loads(request["body"]) == {"inputText": "concept: Entropy About it.", "dimensions": 256, "normalize": True}
    assert (len(result.vector), result.input_tokens) == (256, 7)
    assert provider.model.key == "bedrock:amazon.titan-embed-text-v2:0@256"


def test_titan_throttling_is_retried_with_back_off() -> None:
    waits: list[float] = []
    client = FakeBedrock([client_error("ThrottlingException"), client_error("ThrottlingException"), {"embedding": [0.0] * 1024}])

    result = TitanEmbeddingProvider(environ={}, client=client, sleep=waits.append).embed("text")

    assert waits == [1.0, 2.0] and len(result.vector) == 1024 and result.input_tokens is None


@pytest.mark.parametrize(
    "response, message",
    [
        (client_error("AccessDeniedException"), "rejected the credentials"),
        (client_error("ValidationException"), "rejected the request"),
        ({"embedding": [0.1] * 3}, "expected 1024"),
        ({"message": "no embedding"}, "returned no values"),
    ],
)
def test_titan_failures_become_embedding_errors(response, message) -> None:
    with pytest.raises(EmbeddingError, match=message):
        TitanEmbeddingProvider(environ={}, client=FakeBedrock([response]), retries=0).embed("text")


def test_titan_gives_up_on_throttling_after_the_retries() -> None:
    client = FakeBedrock([client_error("ThrottlingException")] * 3)
    with pytest.raises(EmbeddingError, match="Rate limited"):
        TitanEmbeddingProvider(environ={}, client=client, retries=2, sleep=lambda s: None).embed("text")


def test_titan_refuses_an_unsupported_size_and_empty_text() -> None:
    with pytest.raises(ValueError):
        TitanEmbeddingProvider(300, environ={})
    with pytest.raises(EmbeddingError):
        TitanEmbeddingProvider(environ={}, client=FakeBedrock([])).embed("   ")


def test_titan_without_an_aws_profile_says_so() -> None:
    with pytest.raises(EmbeddingError, match="AWS_PROFILE"):
        TitanEmbeddingProvider(environ={}).embed("text")


# -- the command-line tool ---------------------------------------------------------------------------


@pytest.fixture
def tool(monkeypatch, engine: Engine):
    import tools.embed_knowledge as module

    @contextmanager
    def scope():
        local = Session(bind=engine, autoflush=False, expire_on_commit=False)
        try:
            yield local
        finally:
            local.close()

    monkeypatch.setattr(module, "session_scope", scope)
    created: list[FakeProvider] = []

    def fake_titan(dimensions, environ=None):
        provider = FakeProvider(dims=dimensions)
        provider.model = EmbeddingModel("bedrock", TITAN_V2, dimensions)
        created.append(provider)
        return provider

    monkeypatch.setattr(module, "TitanEmbeddingProvider", lambda dimensions, environ=None: fake_titan(dimensions, environ))
    module.created = created
    return module


def test_the_tool_sends_nothing_without_yes(session: Session, stored: StoredBook, tool, capsys) -> None:
    add_unit(session, stored, "Entropy")

    assert tool.main(["--book", "Thermo"], environ={}) == 0

    out = capsys.readouterr().out
    assert "1 unit(s) to embed" in out and "Nothing sent" in out
    assert all(not p.calls for p in tool.created) and vectors(session) == {}


def test_the_tool_embeds_with_yes_and_lists_coverage(session: Session, stored: StoredBook, tool, capsys) -> None:
    add_unit(session, stored, "Entropy")
    add_unit(session, stored, "Heat")

    assert tool.main(["--book", stored.book.title, "--dimensions", "256", "--yes"], environ={}) == 0
    assert "2 embedded, 0 refreshed, 0 unchanged, 0 failed" in capsys.readouterr().out

    assert tool.main([], environ={}) == 0
    listing = capsys.readouterr().out
    assert "bedrock:amazon.titan-embed-text-v2:0@1024" in listing  # the listing uses the default size
    assert tool.main(["--dimensions", "256"], environ={}) == 0
    assert f"{stored.book.id!s:<38}{2:>7}{2:>10}" in capsys.readouterr().out
