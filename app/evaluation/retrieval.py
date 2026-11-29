"""Retrieval evaluation: does a question find the knowledge a reader expects, and how high?

A dataset is one JSON file under `evaluation/retrieval/`. Each question lists the *relevant items*: ideas a
careful reader would want among the results. An item is a list of alternative names ("VICReg",
"variance-invariance-covariance regularization"); it is found when a result's canonical key, or the key of
one of its units' titles, equals the key of any alternative (app.knowledge.normalise, with the book's acronyms).
Names, not unit ids, so a dataset survives re-extraction.

Ground truth must come from a person. A dataset has `status` `draft` until someone has read every question
against the books and set `status: reviewed` and `reviewed_by`; reports of a draft say so on every line that
carries a number.

Metrics, per question and averaged over questions:
* recall@k: share of the relevant items found in the first k results;
* reciprocal rank: 1 / rank of the first relevant result (0 if none in the first k);
* hit@1: the first result is relevant.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.config import PROJECT_ROOT
from app.knowledge.normalise import Glossary, title_key
from app.services.search_service import SearchResult

RETRIEVAL_DIR = PROJECT_ROOT / "evaluation" / "retrieval"

NonEmpty = Annotated[str, Field(min_length=1)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RetrievalQuestion(_Strict):
    id: NonEmpty
    question: NonEmpty
    # Part of a book title to search in; omitted: search every book.
    book: str | None = None
    # Each item is a list of alternative names of one relevant idea.
    relevant: list[Annotated[list[NonEmpty], Field(min_length=1)]] = Field(min_length=1)
    notes: str | None = None


class RetrievalDataset(_Strict):
    name: NonEmpty
    version: int = Field(ge=1)
    status: Literal["draft", "reviewed"]
    author: NonEmpty
    reviewed_by: str | None = None
    notes: str | None = None
    questions: list[RetrievalQuestion] = Field(min_length=1)

    @model_validator(mode="after")
    def _check(self) -> RetrievalDataset:
        if self.status == "reviewed" and not (self.reviewed_by or "").strip():
            raise ValueError("A reviewed dataset names its reviewer (reviewed_by).")
        ids = [q.id for q in self.questions]
        if len(ids) != len(set(ids)):
            raise ValueError("Question ids must be unique.")
        return self

    @property
    def is_draft(self) -> bool:
        return self.status != "reviewed"


def dataset_path(name_or_path: str) -> Path:
    path = Path(name_or_path)
    if path.suffix == ".json" or path.exists():
        return path if path.is_absolute() else PROJECT_ROOT / path
    return RETRIEVAL_DIR / f"{name_or_path}.json"


def load_dataset(name_or_path: str) -> RetrievalDataset:
    return RetrievalDataset.model_validate(json.loads(dataset_path(name_or_path).read_text(encoding="utf-8")))


def item_keys(item: Iterable[str], glossaries: Iterable[Glossary]) -> frozenset[str]:
    """Every key an item can have: each alternative under each book's acronyms."""
    glossaries = list(glossaries) or [Glossary({})]
    return frozenset(title_key(name, glossary).key for name in item for glossary in glossaries)


def result_keys(result: SearchResult, glossary_of: Callable[[uuid.UUID], Glossary]) -> frozenset[str]:
    keys = {title_key(hit.title, glossary_of(hit.book_id)).key for hit in result.hits}
    if result.canonical_key:
        keys.add(result.canonical_key)
    return frozenset(keys)


@dataclass
class QuestionOutcome:
    id: str
    question: str
    items: int
    found: dict[int, int] = field(default_factory=dict)  # item index -> rank (1-based) where it was first found
    top: list[str] = field(default_factory=list)  # labels of the results, in order
    relevant_ranks: list[int] = field(default_factory=list)  # ranks of results that matched any item
    unknown_items: list[str] = field(default_factory=list)  # items no entry of the library is called

    @property
    def recall(self) -> float:
        return len(self.found) / self.items

    @property
    def reciprocal_rank(self) -> float:
        return 1.0 / min(self.relevant_ranks) if self.relevant_ranks else 0.0

    @property
    def hit_at_1(self) -> bool:
        return 1 in self.relevant_ranks


def score_question(
    question: RetrievalQuestion,
    results: list[SearchResult],
    items: list[frozenset[str]],
    glossary_of: Callable[[uuid.UUID], Glossary],
    known_keys: frozenset[str] = frozenset(),
) -> QuestionOutcome:
    outcome = QuestionOutcome(question.id, question.question, len(items), top=[r.label for r in results])
    for rank, result in enumerate(results, start=1):
        keys = result_keys(result, glossary_of)
        matched = [index for index, item in enumerate(items) if item & keys]
        if matched:
            outcome.relevant_ranks.append(rank)
        for index in matched:
            outcome.found.setdefault(index, rank)
    if known_keys:
        outcome.unknown_items = [" / ".join(question.relevant[i]) for i, item in enumerate(items) if not item & known_keys]
    return outcome


@dataclass(frozen=True)
class RetrievalSummary:
    questions: int
    k: int
    recall_at_k: float
    mrr: float
    hit_at_1: float


def summarise(outcomes: list[QuestionOutcome], k: int) -> RetrievalSummary:
    n = len(outcomes)
    return RetrievalSummary(
        questions=n,
        k=k,
        recall_at_k=sum(o.recall for o in outcomes) / n if n else 0.0,
        mrr=sum(o.reciprocal_rank for o in outcomes) / n if n else 0.0,
        hit_at_1=sum(o.hit_at_1 for o in outcomes) / n if n else 0.0,
    )


def report_markdown(dataset: RetrievalDataset, summary: RetrievalSummary, outcomes: list[QuestionOutcome], model_key: str) -> str:
    draft = " (DRAFT dataset: not a quality figure)" if dataset.is_draft else ""
    lines = [
        f"# Retrieval evaluation: {dataset.name} v{dataset.version}",
        "",
        f"Model: `{model_key}` · k = {summary.k} · questions: {summary.questions} · dataset status: **{dataset.status}**"
        + (f", reviewed by {dataset.reviewed_by}" if dataset.reviewed_by else f", written by {dataset.author}"),
        "",
    ]
    if dataset.is_draft:
        lines += [
            "> **Draft.** The relevance judgements have not been reviewed by a person. Use these numbers to check that",
            "> the harness works and to compare changes, never as a statement of retrieval quality.",
            "",
        ]
    lines += [
        "| Metric | Value |",
        "|---|---|",
        f"| recall@{summary.k}{draft} | {summary.recall_at_k:.2f} |",
        f"| MRR{draft} | {summary.mrr:.2f} |",
        f"| hit@1{draft} | {summary.hit_at_1:.2f} |",
        "",
        "| Question | Recall | First relevant rank | Missing items | Top 3 results |",
        "|---|---|---|---|---|",
    ]
    for o, q in zip(outcomes, dataset.questions, strict=True):
        missing = [" / ".join(q.relevant[i]) for i in range(o.items) if i not in o.found]
        first = str(min(o.relevant_ranks)) if o.relevant_ranks else "–"
        cell = lambda text: text.replace("|", "\\|")  # noqa: E731
        lines.append(
            f"| {cell(o.id)}: {cell(o.question)} | {o.recall:.2f} | {first} | {cell('; '.join(missing)) or '–'} | "
            f"{cell('; '.join(o.top[:3]))} |"
        )
    unknown = [(o.id, item) for o in outcomes for item in o.unknown_items]
    if unknown:
        lines += ["", "Relevant items that no canonical entry of the searched books is called (check the spelling, or "
                  "the idea was not extracted):", ""]
        lines += [f"* {qid}: {item}" for qid, item in unknown]
    return "\n".join(lines) + "\n"
