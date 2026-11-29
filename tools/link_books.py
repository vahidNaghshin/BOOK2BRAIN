"""Find the same idea across books and record how the ideas relate (Phase 3, step 6).

    python -m tools.link_books                                     candidate pairs (no model call)
    python -m tools.link_books --model bedrock-us.anthropic.claude-haiku-5-5 --yes      judge and store
    python -m tools.link_books --model ... --yes --limit 5         judge at most 5 pairs
    python -m tools.link_books --links                             the stored links

Needs book-level canonical entries (Canonical screen, "Group this book's knowledge") and unit embeddings
(python -m tools.embed_knowledge). Pairs with the same name are linked by rule without a model; others are judged
by the chosen model. Credentials come from the environment or .env and are never printed or stored.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Mapping

from app.config import get_settings
from app.embeddings.providers import DEFAULT_MODEL
from app.extraction.errors import ExtractionError
from app.extraction.model_config import ModelConfigError
from app.extraction.providers import create_provider
from app.extraction.settings import load_environment, load_model_registry
from app.knowledge.pair_judge import PairJudge
from app.services.library_link_service import DEFAULT_MIN_SIMILARITY, DEFAULT_PER_ENTRY, LibraryLinkService
from database.connection import session_scope

SUGGESTED_MODEL = "bedrock-us.anthropic.claude-haiku-5-5"


def make_judge(model_id: str, environ: Mapping[str, str]) -> PairJudge:
    registry = load_model_registry(get_settings(), environ)
    return PairJudge(create_provider(registry.get(model_id), environ))


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Link the same idea across books.")
    parser.add_argument("--model", help=f"model configuration id for the pair check (e.g. {SUGGESTED_MODEL})")
    parser.add_argument("--yes", action="store_true", help="store links and call the model (without it nothing changes)")
    parser.add_argument("--limit", type=int, help="judge at most this many pairs with the model")
    parser.add_argument("--min-similarity", type=float, default=DEFAULT_MIN_SIMILARITY)
    parser.add_argument("--per-entry", type=int, default=DEFAULT_PER_ENTRY, help="closest entries considered per entry")
    parser.add_argument("--links", action="store_true", help="list the stored links")
    args = parser.parse_args(argv)
    environ = load_environment() if environ is None else environ
    key = DEFAULT_MODEL.key

    with session_scope() as session:
        service = LibraryLinkService(session)
        if args.links:
            for link in service.links():
                print(f"{link.similarity or 0:.3f}  {link.relation:<9} {link.decision:<10} {link.source_label}  [{link.source_book[:25]}]"
                      f"  ~  {link.target_label}  [{link.target_book[:25]}]" + (f"\n        {link.reason}" if link.reason else ""))
            return 0

        if not args.yes:
            candidates, entries = service.candidates(key, min_similarity=args.min_similarity, per_entry=args.per_entry)
            print(f"{entries} entries with vectors; {len(candidates)} candidate pairs across books "
                  f"(similarity >= {args.min_similarity}, {args.per_entry} closest per entry, plus same names):")
            for c in candidates:
                print(f"  {c.similarity:.3f}  {'same name ' if c.same_key else '          '}{c.a.label[:50]}  ~  {c.b.label[:50]}")
            print("Nothing stored. Add --yes (and --model for the pairs that need a model check).")
            return 0

        judge = None
        if args.model:
            try:
                judge = make_judge(args.model, environ)
            except (ModelConfigError, ExtractionError, KeyError) as exc:
                print(f"Cannot use model '{args.model}': {exc}", file=sys.stderr)
                return 2

        def progress(done: int, total: int, candidate, outcome: str) -> None:
            print(f"  [{done}/{total}] {candidate.similarity:.3f} {candidate.a.label[:40]} ~ {candidate.b.label[:40]}: {outcome}", flush=True)

        report = service.suggest(key, judge, min_similarity=args.min_similarity, per_entry=args.per_entry,
                                 limit=args.limit, progress=progress)
        print(
            f"{report.candidates} candidates: {report.already_linked} already linked, {report.linked_by_rule} same by name, "
            f"{report.judged} judged by the model, {report.awaiting_model} awaiting a model check, {report.failed} failed."
        )
        if report.by_relation:
            print("New links: " + ", ".join(f"{k} {v}" for k, v in sorted(report.by_relation.items())))
        if report.judged:
            print(f"Model tokens: {report.input_tokens:,} in / {report.output_tokens:,} out.")
        for error in report.errors[:5]:
            print(f"  error: {error}", file=sys.stderr)
        if report.stopped_early:
            print("  Stopped after repeated failures; nothing was stored for the failed pairs.", file=sys.stderr)
        return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
