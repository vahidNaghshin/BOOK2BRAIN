"""Measure semantic search against a question set (evaluation/retrieval/*.json).

    python -m tools.evaluate_retrieval --dataset library_v1              what would run (no call is made)
    python -m tools.evaluate_retrieval --dataset library_v1 --yes        embed the questions, search, report
    python -m tools.evaluate_retrieval --dataset library_v1 --yes -k 5

Each question is embedded once with Titan Text Embeddings v2 (the units' model). Reports go to
evaluation/results/retrieval-<dataset>-<UTC time>.{md,json}. A draft dataset is reported as a draft.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import select

from app.config import PROJECT_ROOT
from app.embeddings.providers import DEFAULT_MODEL, EmbeddingError, TitanEmbeddingProvider
from app.evaluation.retrieval import (
    dataset_path,
    item_keys,
    load_dataset,
    report_markdown,
    score_question,
    summarise,
)
from app.extraction.settings import load_environment
from app.services.canonical_service import book_glossary
from app.services.search_service import SearchFilter, SearchService
from database.connection import session_scope
from database.models import Book, CanonicalEntry

RESULTS_DIR = PROJECT_ROOT / "evaluation" / "results"


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate semantic search against a question set.")
    parser.add_argument("--dataset", required=True, help="name under evaluation/retrieval/ or a path to a JSON file")
    parser.add_argument("-k", type=int, default=10, help="results per question (default 10)")
    parser.add_argument("--yes", action="store_true", help="embed the questions (without it nothing is sent)")
    args = parser.parse_args(argv)

    try:
        dataset = load_dataset(args.dataset)
    except FileNotFoundError:
        print(f"No dataset at {dataset_path(args.dataset)}.", file=sys.stderr)
        return 2
    except (ValidationError, json.JSONDecodeError) as exc:
        print(f"The dataset is not valid: {exc}", file=sys.stderr)
        return 2

    print(f"{dataset.name} v{dataset.version}: {len(dataset.questions)} questions, status {dataset.status}.")
    if dataset.is_draft:
        print("DRAFT: the relevance judgements have not been reviewed by a person; the numbers are not a quality figure.")
    if not args.yes:
        print(f"Nothing sent. Add --yes to embed {len(dataset.questions)} questions with {DEFAULT_MODEL.key}.")
        return 0

    provider = TitanEmbeddingProvider(DEFAULT_MODEL.dimensions, environ=load_environment() if environ is None else environ)
    with session_scope() as session:
        books = list(session.scalars(select(Book)))
        glossaries: dict[uuid.UUID, object] = {book.id: book_glossary(session, book.id) for book in books}
        service = SearchService(session, provider)
        outcomes = []
        for question in dataset.questions:
            scope = [b for b in books if question.book is None or question.book.casefold() in b.title.casefold()]
            if not scope:
                print(f"{question.id}: no book matches '{question.book}'.", file=sys.stderr)
                return 2
            book_ids = frozenset(b.id for b in scope)
            known = frozenset(session.scalars(select(CanonicalEntry.canonical_key).where(CanonicalEntry.book_id.in_(book_ids))))
            items = [item_keys(item, (glossaries[b.id] for b in scope)) for item in question.relevant]
            try:
                results = service.search(question.question, SearchFilter(book_ids=book_ids), k=args.k)
            except EmbeddingError as exc:
                print(f"{question.id}: could not embed the question: {exc}", file=sys.stderr)
                return 1
            outcome = score_question(question, results, items, lambda book_id: glossaries[book_id], known)
            outcomes.append(outcome)
            print(f"  {question.id:<6} recall {outcome.recall:.2f}  first relevant "
                  f"{min(outcome.relevant_ranks) if outcome.relevant_ranks else '-'}")

    summary = summarise(outcomes, args.k)
    label = " (draft)" if dataset.is_draft else ""
    print(f"recall@{args.k} {summary.recall_at_k:.2f}  MRR {summary.mrr:.2f}  hit@1 {summary.hit_at_1:.2f}{label}")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    base = RESULTS_DIR / f"retrieval-{dataset.name}-{stamp}"
    base.with_suffix(".md").write_text(report_markdown(dataset, summary, outcomes, provider.model.key), encoding="utf-8")
    base.with_suffix(".json").write_text(
        json.dumps(
            {
                "dataset": dataset.name, "version": dataset.version, "status": dataset.status, "model": provider.model.key,
                "summary": asdict(summary),
                "questions": [
                    {"id": o.id, "recall": o.recall, "reciprocal_rank": o.reciprocal_rank, "found": o.found,
                     "relevant_ranks": o.relevant_ranks, "top": o.top, "unknown_items": o.unknown_items}
                    for o in outcomes
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"Report: {base.with_suffix('.md').relative_to(PROJECT_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
