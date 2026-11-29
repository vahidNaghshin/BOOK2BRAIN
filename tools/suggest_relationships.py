"""Suggest relationships between the knowledge units of a book from their meaning (Phase 3, step 7).

    python -m tools.suggest_relationships --book Latent                       candidate pairs (no model call)
    python -m tools.suggest_relationships --book Latent --model bedrock-us.anthropic.claude-haiku-5-5 --yes --limit 20
    python -m tools.suggest_relationships --all --model ... --yes             every book

Needs unit embeddings (python -m tools.embed_knowledge) and, to leave out pairs that are the same idea, canonical
groups (Canonical screen). Each pair is judged once; the verdict is remembered. Relationships with a quote verified
in a source passage are stored as `extracted`, others as `ai_suggested` with a review flag.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping

from sqlalchemy import select

from app.config import get_settings
from app.embeddings.providers import DEFAULT_MODEL
from app.extraction.errors import ExtractionError
from app.extraction.model_config import ModelConfigError
from app.extraction.providers import create_provider
from app.extraction.settings import load_environment, load_model_registry
from app.knowledge.relation_judge import RelationJudge
from app.services.errors import ExtractionRunError
from app.services.relationship_suggestion_service import (
    DEFAULT_MIN_SIMILARITY,
    DEFAULT_PER_UNIT,
    RelationshipSuggestionService,
)
from database.connection import session_scope
from database.models import Book, KnowledgeUnit
from tools.extract_knowledge import find_book


def make_judge(model_id: str, environ: Mapping[str, str]) -> RelationJudge:
    registry = load_model_registry(get_settings(), environ)
    return RelationJudge(create_provider(registry.get(model_id), environ))


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Suggest relationships between the units of a book.")
    parser.add_argument("--book", help="book id or part of its title")
    parser.add_argument("--all", action="store_true", help="every book")
    parser.add_argument("--model", help="model configuration id (e.g. bedrock-us.anthropic.claude-haiku-5-5)")
    parser.add_argument("--yes", action="store_true", help="call the model and store (without it nothing changes)")
    parser.add_argument("--limit", type=int, help="judge at most this many pairs per book")
    parser.add_argument("--min-similarity", type=float, default=DEFAULT_MIN_SIMILARITY)
    parser.add_argument("--per-unit", type=int, default=DEFAULT_PER_UNIT, help="nearest units considered per unit")
    args = parser.parse_args(argv)
    if not args.book and not args.all:
        parser.error("choose --book or --all")
    environ = load_environment() if environ is None else environ

    judge = None
    if args.yes:
        if not args.model:
            parser.error("--yes needs --model")
        try:
            judge = make_judge(args.model, environ)
        except (ModelConfigError, ExtractionError) as exc:
            print(f"Cannot use model '{args.model}': {exc}", file=sys.stderr)
            return 2

    exit_code = 0
    with session_scope() as session:
        try:
            books = list(session.scalars(select(Book).order_by(Book.title))) if args.all else [find_book(session, args.book)]
        except ExtractionRunError as exc:
            print(str(exc), file=sys.stderr)
            return 2
        service = RelationshipSuggestionService(session)
        for book in books:
            if judge is None:
                pairs, units = service.candidates(book.id, DEFAULT_MODEL.key, min_similarity=args.min_similarity, per_unit=args.per_unit)
                report = service.suggest(book.id, DEFAULT_MODEL.key, None, min_similarity=args.min_similarity, per_unit=args.per_unit)
                print(f"{book.title}: {units} embedded units, {len(pairs)} candidate pairs, {report.already_checked} already judged.")
                titles = dict(session.execute(select(KnowledgeUnit.id, KnowledgeUnit.title).where(KnowledgeUnit.book_id == book.id)).all())
                for pair in pairs[:10]:
                    print(f"  {pair.similarity:.3f}  {titles[pair.first][:55]}  ~  {titles[pair.second][:55]}")
                continue

            def progress(done: int, total: int, pair, outcome: str) -> None:
                print(f"  [{done}/{total}] {pair.similarity:.3f} {outcome}", flush=True)

            print(f"{book.title}:")
            report = service.suggest(book.id, DEFAULT_MODEL.key, judge, min_similarity=args.min_similarity,
                                     per_unit=args.per_unit, limit=args.limit, progress=progress)
            print(
                f"  {report.candidates} candidates, {report.already_checked} already judged, {report.judged} judged now: "
                f"{report.none} none, {report.same_idea} same idea ({report.grouped} regrouped), "
                f"{report.extracted} extracted (quote verified), {report.suggested} suggested, "
                f"{report.existing} already stored, {report.not_allowed} not allowed, {report.failed} failed."
            )
            if report.by_type:
                print("  By type: " + ", ".join(f"{k} {v}" for k, v in sorted(report.by_type.items())))
            print(f"  Model tokens: {report.input_tokens:,} in / {report.output_tokens:,} out.")
            for error in report.errors[:5]:
                print(f"  error: {error}", file=sys.stderr)
            if report.stopped_early:
                print("  Stopped after repeated failures.", file=sys.stderr)
            if report.failed:
                exit_code = 1
    if judge is None:
        print("Nothing sent. Add --model and --yes to judge the pairs.")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
