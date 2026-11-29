"""Grouping the knowledge units of a book that name the same idea (Phase 3, within one book).

`canonicalise_book` computes a canonical key for every unit title (app.knowledge.normalise) and makes each
unit a *suggested* member of the entry for its key. It is idempotent and safe to re-run after new
extractions:

* units are never changed, merged or deleted;
* a confirmed or rejected membership is never touched, so a person's decision survives re-runs (a rejected
  unit is not suggested for that entry again);
* a suggested membership whose key no longer matches (the rules changed) is moved to the right entry;
* an entry left without members is removed.

Only rule-based matches are made here; embedding and model matches come later and use the same tables.
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.knowledge.normalise import KEY_VERSION, Glossary, looks_like_acronym, title_key
from app.knowledge.types import CanonicalScope, MemberDecision
from app.services.errors import CanonicalError
from database.models import Book, CanonicalEntry, CanonicalMember, KnowledgeUnit
from database.models.base import utcnow


@dataclass
class CanonicalisationReport:
    units: int = 0
    entries_created: int = 0
    entries_removed: int = 0
    members_added: int = 0
    members_moved: int = 0
    members_kept: int = 0  # already in the right entry, or decided by a person
    groups: int = 0  # entries with at least two members after the run
    grouped_units: int = 0  # units in those entries
    unresolved_acronyms: list[str] = field(default_factory=list)  # bare-acronym titles the book never defines


@dataclass(frozen=True)
class MemberView:
    member_id: uuid.UUID
    unit_id: uuid.UUID
    title: str
    knowledge_type: str
    content: str
    page_start: int | None
    page_end: int | None
    source_status: str
    review_status: str
    match_method: str
    decision: str


@dataclass(frozen=True)
class EntryView:
    entry_id: uuid.UUID
    label: str
    aliases: list[str]
    members: list[MemberView]

    @property
    def knowledge_types(self) -> list[str]:
        return sorted({m.knowledge_type for m in self.members})

    @property
    def open_suggestions(self) -> int:
        return sum(m.decision == MemberDecision.SUGGESTED for m in self.members)


def _label(titles: list[str]) -> str:
    """The most common title. On a tie: one that names its acronym ("Energy-based models (EBMs)"), then not a bare
    acronym, then capitalised, then the shortest (usually the singular), then alphabetical."""
    counts = Counter(" ".join(title.split()) for title in titles)
    return min(counts, key=lambda t: (-counts[t], "(" not in t, looks_like_acronym(t), not t[:1].isupper(), len(t), t))


def book_glossary(session: Session, book_id: uuid.UUID) -> Glossary:
    """The acronyms a book defines anywhere in its knowledge (titles, content, summaries)."""
    rows = session.execute(
        select(KnowledgeUnit.title, KnowledgeUnit.content, KnowledgeUnit.summary).where(KnowledgeUnit.book_id == book_id)
    ).all()
    return Glossary.from_texts(text for row in rows for text in (row.title, row.content, row.summary or ""))


class CanonicalService:
    def __init__(self, session: Session) -> None:
        self.session = session

    # -- grouping --------------------------------------------------------------------------------------

    def canonicalise_book(self, book_id: uuid.UUID) -> CanonicalisationReport:
        if self.session.get(Book, book_id) is None:
            raise CanonicalError("The book no longer exists.")
        units = list(
            self.session.execute(
                select(KnowledgeUnit.id, KnowledgeUnit.title, KnowledgeUnit.content, KnowledgeUnit.summary).where(
                    KnowledgeUnit.book_id == book_id
                )
            )
        )
        glossary = book_glossary(self.session, book_id)
        keys = {unit.id: title_key(unit.title, glossary) for unit in units}
        titles = {unit.id: unit.title for unit in units}

        entries = {
            entry.canonical_key: entry
            for entry in self.session.scalars(
                select(CanonicalEntry).where(
                    CanonicalEntry.scope == CanonicalScope.BOOK, CanonicalEntry.book_id == book_id
                )
            )
        }
        entry_key = {entry.id: key for key, entry in entries.items()}
        members = {m.unit_id: m for m in self.session.scalars(select(CanonicalMember).where(CanonicalMember.book_id == book_id))}

        report = CanonicalisationReport(units=len(units))
        report.unresolved_acronyms = sorted({titles[u] for u, k in keys.items() if k.is_bare_acronym and k.method == "exact_key"})

        def entry_for(key: str) -> CanonicalEntry:
            entry = entries.get(key)
            if entry is None:
                entry = CanonicalEntry(
                    id=uuid.uuid4(), scope=CanonicalScope.BOOK, book_id=book_id, canonical_key=key,
                    key_version=KEY_VERSION, label=key,
                )
                self.session.add(entry)
                entries[key] = entry
                entry_key[entry.id] = key
                report.entries_created += 1
            return entry

        for unit in units:
            found = keys[unit.id]
            member = members.get(unit.id)
            if member is not None:
                if member.decision != MemberDecision.SUGGESTED or entry_key.get(member.entry_id) == found.key:
                    report.members_kept += 1
                    continue
                member.entry_id = entry_for(found.key).id
                member.match_method = found.method
                report.members_moved += 1
                continue
            entry = entry_for(found.key)
            self.session.add(
                CanonicalMember(
                    entry_id=entry.id, book_id=book_id, unit_id=unit.id, match_method=found.method,
                    decision=MemberDecision.SUGGESTED,
                )
            )
            report.members_added += 1
        self.session.flush()

        member_rows = list(self.session.scalars(select(CanonicalMember).where(CanonicalMember.book_id == book_id)))
        by_entry: dict[uuid.UUID, list[CanonicalMember]] = {}
        for member in member_rows:
            by_entry.setdefault(member.entry_id, []).append(member)
        for key, entry in list(entries.items()):
            current = by_entry.get(entry.id, [])
            if not current:
                self.session.delete(entry)
                report.entries_removed += 1
                continue
            active = [m for m in current if m.decision != MemberDecision.REJECTED] or current
            entry.label = _label([titles[m.unit_id] for m in active if m.unit_id in titles]) or entry.label
            entry.aliases = glossary.aliases_of(key)
            entry.key_version = KEY_VERSION
            if len(active) >= 2:
                report.groups += 1
                report.grouped_units += len(active)
        self.session.commit()
        return report

    # -- reading ---------------------------------------------------------------------------------------

    def summary(self, book_id: uuid.UUID) -> dict[str, int]:
        """Counts for the screen: entries, groups of two or more, and memberships by decision."""
        decisions = dict(
            self.session.execute(
                select(CanonicalMember.decision, func.count()).where(CanonicalMember.book_id == book_id).group_by(
                    CanonicalMember.decision
                )
            ).all()
        )
        sizes = self.session.execute(
            select(func.count()).select_from(CanonicalMember).where(
                CanonicalMember.book_id == book_id, CanonicalMember.decision != MemberDecision.REJECTED
            ).group_by(CanonicalMember.entry_id)
        ).scalars().all()
        return {
            "entries": len(sizes),
            "groups": sum(size >= 2 for size in sizes),
            "units": self.session.scalar(select(func.count()).where(KnowledgeUnit.book_id == book_id)) or 0,
            **{decision.value: decisions.get(decision.value, 0) for decision in MemberDecision},
        }

    def groups(self, book_id: uuid.UUID, *, min_members: int = 2, only_open: bool = False) -> list[EntryView]:
        """Entries with at least `min_members` members (rejected ones included in the view, not in the count),
        largest first."""
        rows = self.session.execute(
            select(CanonicalEntry, CanonicalMember, KnowledgeUnit)
            .join(CanonicalMember, CanonicalMember.entry_id == CanonicalEntry.id)
            .join(KnowledgeUnit, KnowledgeUnit.id == CanonicalMember.unit_id)
            .where(CanonicalEntry.book_id == book_id, CanonicalEntry.scope == CanonicalScope.BOOK)
            .order_by(KnowledgeUnit.page_start.nulls_last(), KnowledgeUnit.title)
        ).all()
        grouped: dict[uuid.UUID, tuple[CanonicalEntry, list[MemberView]]] = {}
        for entry, member, unit in rows:
            grouped.setdefault(entry.id, (entry, []))[1].append(
                MemberView(
                    member_id=member.id, unit_id=unit.id, title=unit.title, knowledge_type=unit.knowledge_type,
                    content=unit.content, page_start=unit.page_start, page_end=unit.page_end,
                    source_status=unit.source_status, review_status=unit.review_status,
                    match_method=member.match_method, decision=member.decision,
                )
            )
        views = []
        for entry, member_views in grouped.values():
            active = [m for m in member_views if m.decision != MemberDecision.REJECTED]
            view = EntryView(entry.id, entry.label, list(entry.aliases or []), member_views)
            if len(active) >= min_members and (not only_open or view.open_suggestions):
                views.append(view)
        return sorted(views, key=lambda v: (-len(v.members), v.label.casefold()))

    # -- decisions -------------------------------------------------------------------------------------

    def decide(self, member_id: uuid.UUID, decision: MemberDecision, reviewer: str | None = None) -> None:
        """Confirm or reject one suggested membership, or reopen a decided one (`suggested`)."""
        member = self.session.get(CanonicalMember, member_id)
        if member is None:
            raise CanonicalError("This grouping no longer exists. Group the book again.")
        decision = MemberDecision(decision)
        member.decision = decision
        member.decided_at = None if decision == MemberDecision.SUGGESTED else utcnow()
        member.decided_by = None if decision == MemberDecision.SUGGESTED else (reviewer or None)
        self.session.commit()

    def decide_entry(self, entry_id: uuid.UUID, decision: MemberDecision, reviewer: str | None = None) -> int:
        """Apply a decision to every still-suggested member of an entry. Returns how many changed."""
        members = list(
            self.session.scalars(
                select(CanonicalMember).where(
                    CanonicalMember.entry_id == entry_id, CanonicalMember.decision == MemberDecision.SUGGESTED
                )
            )
        )
        decision = MemberDecision(decision)
        for member in members:
            member.decision = decision
            member.decided_at = None if decision == MemberDecision.SUGGESTED else utcnow()
            member.decided_by = None if decision == MemberDecision.SUGGESTED else (reviewer or None)
        self.session.commit()
        return len(members)
