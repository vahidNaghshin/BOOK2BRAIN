"""Embed the knowledge units of stored books with Amazon Titan Text Embeddings v2 (AWS Bedrock).

    python -m tools.embed_knowledge                          books, units and how many have a vector
    python -m tools.embed_knowledge --book Latent            what would be sent (no call is made)
    python -m tools.embed_knowledge --book Latent --yes      embed the units that need it
    python -m tools.embed_knowledge --all --yes              every book
    python -m tools.embed_knowledge --book Latent --limit 5 --yes
    python -m tools.embed_knowledge --neighbours UNIT_ID     the most similar units (no call is made)

Credentials come from AWS_PROFILE / AWS_REGION in the environment or .env, as for the Bedrock chat models; they
are never printed or stored. Units already embedded with the same model and unchanged text are skipped.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from collections.abc import Mapping

from sqlalchemy import select

from app.embeddings.providers import DEFAULT_DIMENSIONS, TITAN_V2_DIMENSIONS, EmbeddingError, TitanEmbeddingProvider
from app.extraction.settings import load_environment
from app.services.embedding_service import EmbeddingService
from app.services.errors import ExtractionRunError
from database.connection import session_scope
from database.models import Book, KnowledgeUnit
from tools.extract_knowledge import find_book

# Rough token estimate for the confirmation message only; the model reports the real count.
_CHARACTERS_PER_TOKEN = 4


def _model_key(dimensions: int) -> str:
    return TitanEmbeddingProvider(dimensions, environ={}).model.key


def main(argv: list[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Embed knowledge units with Titan Text Embeddings v2.")
    parser.add_argument("--book", help="book id or part of its title")
    parser.add_argument("--all", action="store_true", help="every book")
    parser.add_argument("--dimensions", type=int, default=DEFAULT_DIMENSIONS, choices=TITAN_V2_DIMENSIONS)
    parser.add_argument("--limit", type=int, help="embed at most this many units per book")
    parser.add_argument("--yes", action="store_true", help="call the model (without it nothing is sent)")
    parser.add_argument("--neighbours", type=uuid.UUID, metavar="UNIT_ID", help="show the units most similar to this one")
    parser.add_argument("-k", type=int, default=10, help="how many neighbours (default 10)")
    args = parser.parse_args(argv)
    key = _model_key(args.dimensions)

    with session_scope() as session:
        service = EmbeddingService(session)
        if args.neighbours:
            unit = session.get(KnowledgeUnit, args.neighbours)
            if unit is None:
                print("No such unit.", file=sys.stderr)
                return 2
            print(f"{unit.knowledge_type}: {unit.title}  [{key}]")
            for label, same in (("same book", True), ("other books", False)):
                found = service.neighbours(unit.id, key, k=args.k, same_book=same)
                print(f"  {label}:" + ("" if found else " none (not embedded yet?)"))
                for n in found:
                    print(f"    {n.similarity:.3f}  {n.knowledge_type:<10} {n.title}")
            return 0

        if not args.book and not args.all:
            print(f"{'BOOK ID':<38}{'UNITS':>7}{'EMBEDDED':>10}  TITLE   [{key}]")
            for book in session.scalars(select(Book).order_by(Book.title)):
                done, total = service.coverage(book.id, key)
                print(f"{book.id!s:<38}{total:>7}{done:>10}  {book.title}")
            return 0

        try:
            books = list(session.scalars(select(Book).order_by(Book.title))) if args.all else [find_book(session, args.book)]
        except ExtractionRunError as exc:
            print(str(exc), file=sys.stderr)
            return 2

        plan = [(book, *service.pending(book.id, key, args.limit)) for book in books]
        for book, count, characters in plan:
            print(f"{book.title}: {count} unit(s) to embed, about {characters // _CHARACTERS_PER_TOKEN:,} tokens.")
        if not args.yes:
            print(f"Nothing sent. Add --yes to embed with {key}.")
            return 0

        provider = TitanEmbeddingProvider(args.dimensions, environ=load_environment() if environ is None else environ)
        exit_code = 0
        for book, count, _ in plan:
            if not count:
                continue

            def progress(done: int, total: int) -> None:
                if done % 25 == 0 or done == total:
                    print(f"  {done}/{total}", flush=True)

            try:
                report = service.embed_book(book.id, provider, limit=args.limit, progress=progress)
            except EmbeddingError as exc:
                print(f"{book.title}: {exc}", file=sys.stderr)
                return 1
            print(
                f"{book.title}: {report.embedded} embedded, {report.refreshed} refreshed, {report.unchanged} unchanged, "
                f"{report.failed} failed, {report.input_tokens:,} input tokens."
            )
            for error in report.errors[:5]:
                print(f"  error: {error}", file=sys.stderr)
            if report.stopped_early:
                print("  Stopped after repeated failures (check the AWS sign-in: 'aws sso login').", file=sys.stderr)
            if report.failed:
                exit_code = 1
        return exit_code


if __name__ == "__main__":
    sys.exit(main())
