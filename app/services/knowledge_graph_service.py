"""The knowledge of one document as a graph: the book's structure as a tree, knowledge units as its leaves,
and the relationships between units as extra links. And the library as a graph (Phase 3, step 8): every book's
ideas (canonical entries) below their book, with relationships lifted from units to ideas and the links between
books, plus a few measures of how the ideas connect.

Read-only. The result is plain data (lists of dicts) so any view can draw it; nothing here knows about the
screen that shows it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

import networkx as nx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.errors import DocumentNotFoundError
from database.models import (
    Book,
    CanonicalEntry,
    CanonicalLink,
    CanonicalMember,
    Document,
    KnowledgeRelationship,
    KnowledgeUnit,
    StructuralNode,
)

BOOK = "book"
STRUCTURE = "structure"
UNIT = "unit"
_SUMMARY_LENGTH = 420


@dataclass(frozen=True)
class GraphFilter:
    """Which knowledge to draw. Empty collections mean "everything"."""

    knowledge_types: frozenset[str] = frozenset()
    review_statuses: frozenset[str] = frozenset()
    chapter_id: uuid.UUID | None = None
    include_structure: bool = True


@dataclass
class KnowledgeGraph:
    nodes: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    unit_count: int = 0
    relationship_count: int = 0
    structure_count: int = 0
    type_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {"nodes": self.nodes, "links": self.links}


def _shorten(text: str | None, limit: int = _SUMMARY_LENGTH) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _pages(start: int | None, end: int | None) -> str | None:
    if start is None:
        return None
    return f"p. {start}" if end in (None, start) else f"pp. {start}–{end}"


def build_graph(
    book_title: str,
    structure: Iterable[StructuralNode],
    units: Iterable[KnowledgeUnit],
    relationships: Iterable[KnowledgeRelationship],
    *,
    include_structure: bool = True,
) -> KnowledgeGraph:
    """Assemble the graph from loaded rows.

    With `include_structure` the book is the root, the chapters and sections that contain knowledge hang
    below it and every unit hangs below the deepest section (or chapter, or the book) it belongs to: a tree.
    Relationships are added on top as "relation" links. Without it only units and relationships remain.
    """
    graph = KnowledgeGraph()
    units = list(units)
    unit_ids = {unit.id for unit in units}
    by_id = {node.id: node for node in structure}

    parent_of_unit: dict[uuid.UUID, uuid.UUID | None] = {}
    needed: set[uuid.UUID] = set()
    for unit in units:
        home = next((n for n in (unit.section_node_id, unit.chapter_node_id) if n in by_id), None)
        parent_of_unit[unit.id] = home
        while home is not None and home not in needed:  # the node and all its ancestors
            needed.add(home)
            home = by_id[home].parent_id if by_id[home].parent_id in by_id else None

    if include_structure:
        graph.nodes.append({"id": BOOK, "kind": BOOK, "group": BOOK, "label": book_title, "depth": 0})
        for node in sorted((by_id[i] for i in needed), key=lambda n: n.sequence):
            parent = node.parent_id if node.parent_id in needed else None
            graph.nodes.append(
                {
                    "id": str(node.id),
                    "kind": STRUCTURE,
                    "group": node.node_type,
                    "label": _shorten(node.title, 120),
                    "pages": _pages(node.page_start, node.page_end),
                    "depth": node.level + 1,
                }
            )
            graph.links.append({"source": str(parent) if parent else BOOK, "target": str(node.id), "kind": "contains"})
        graph.structure_count = len(needed)

    for unit in units:
        graph.type_counts[unit.knowledge_type] = graph.type_counts.get(unit.knowledge_type, 0) + 1
        graph.nodes.append(
            {
                "id": str(unit.id),
                "kind": UNIT,
                "group": unit.knowledge_type,
                "label": _shorten(unit.title, 120),
                "summary": _shorten(unit.summary or unit.content),
                "pages": _pages(unit.page_start, unit.page_end),
                "review": unit.review_status,
                "validation": unit.validation_status,
                "source": unit.source_status,
                "uncertain": bool(unit.is_uncertain),
            }
        )
        if include_structure:
            parent = parent_of_unit[unit.id]
            graph.links.append({"source": str(parent) if parent else BOOK, "target": str(unit.id), "kind": "contains"})
    graph.unit_count = len(units)

    for relationship in relationships:
        if relationship.source_unit_id in unit_ids and relationship.target_unit_id in unit_ids:
            graph.links.append(
                {
                    "source": str(relationship.source_unit_id),
                    "target": str(relationship.target_unit_id),
                    "kind": "relation",
                    "label": relationship.relationship_type.replace("_", " "),
                    "origin": relationship.origin,
                }
            )
            graph.relationship_count += 1
    return graph


class KnowledgeGraphService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def chapters(self, document_id: uuid.UUID) -> list[tuple[uuid.UUID, str]]:
        """The chapters of the document that have knowledge, in reading order (for a filter)."""
        rows = self.session.execute(
            select(StructuralNode.id, StructuralNode.title)
            .where(
                StructuralNode.document_id == document_id,
                StructuralNode.id.in_(
                    select(KnowledgeUnit.chapter_node_id).where(KnowledgeUnit.document_id == document_id)
                ),
            )
            .order_by(StructuralNode.sequence)
        ).all()
        return [(row.id, row.title) for row in rows]

    def graph(self, document_id: uuid.UUID, chosen: GraphFilter | None = None) -> KnowledgeGraph:
        chosen = chosen or GraphFilter()
        document = self.session.get(Document, document_id)
        if document is None:
            raise DocumentNotFoundError("The document no longer exists.")
        book = self.session.get(Book, document.book_id)

        query = select(KnowledgeUnit).where(KnowledgeUnit.document_id == document_id)
        if chosen.knowledge_types:
            query = query.where(KnowledgeUnit.knowledge_type.in_(chosen.knowledge_types))
        if chosen.review_statuses:
            query = query.where(KnowledgeUnit.review_status.in_(chosen.review_statuses))
        if chosen.chapter_id is not None:
            query = query.where(KnowledgeUnit.chapter_node_id == chosen.chapter_id)
        units = list(self.session.scalars(query.order_by(KnowledgeUnit.page_start, KnowledgeUnit.title)))

        structure = list(self.session.scalars(select(StructuralNode).where(StructuralNode.document_id == document_id)))
        relationships = list(
            self.session.scalars(select(KnowledgeRelationship).where(KnowledgeRelationship.book_id == document.book_id))
        )
        return build_graph(
            book.title if book else "Book", structure, units, relationships, include_structure=chosen.include_structure
        )


# -- the library: every book's ideas and how they connect (Phase 3, step 8) ------------------------------------

LINK_LABELS = {"same": "same idea as", "broader": "broader than", "narrower": "narrower than", "related": "related to"}


@dataclass(frozen=True)
class LibraryFilter:
    """Which ideas and links to draw. Empty `book_ids` means every book."""

    book_ids: frozenset[uuid.UUID] = frozenset()
    include_related: bool = True  # the vague "related to" links (within and across books)
    reviewed_only: bool = False  # only approved relationships and confirmed links
    connected_only: bool = True  # leave out ideas without any link


@dataclass(frozen=True)
class IdeaStat:
    entry_id: str
    label: str
    book_title: str
    degree: int
    across_books: int = 0


@dataclass
class LibraryGraph:
    nodes: list[dict[str, Any]] = field(default_factory=list)
    links: list[dict[str, Any]] = field(default_factory=list)
    ideas: int = 0  # entries drawn
    relations: int = 0  # entry-to-entry links inside books
    cross_links: int = 0  # links between books
    components: int = 0  # groups of ideas connected to each other
    largest_component: int = 0
    most_connected: list[IdeaStat] = field(default_factory=list)
    bridges: list[IdeaStat] = field(default_factory=list)  # ideas linked to another book
    per_book: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"nodes": self.nodes, "links": self.links}


@dataclass
class _Idea:
    entry_id: uuid.UUID
    book_id: uuid.UUID
    label: str
    types: dict[str, int] = field(default_factory=dict)
    units: int = 0
    verified: int = 0
    confirmed: int = 0
    pages: list[int] = field(default_factory=list)
    sample: str | None = None


def build_library_graph(
    books: dict[uuid.UUID, str],
    ideas: dict[uuid.UUID, _Idea],
    relations: Iterable[tuple[uuid.UUID, uuid.UUID, str, str]],
    cross: Iterable[tuple[uuid.UUID, uuid.UUID, str, str]],
    *,
    connected_only: bool = True,
) -> LibraryGraph:
    """Books as roots, their ideas (canonical entries) below them, relationships and cross-book links across.

    `relations`: (source entry, target entry, relationship type, origin) inside a book, already lifted from units to
    entries; several unit relationships between the same two entries become one link listing their types.
    `cross`: (source entry, target entry, relation, method) between books.
    """
    graph = LibraryGraph()
    edges: dict[tuple[uuid.UUID, uuid.UUID], dict[str, Any]] = {}
    for source, target, kind, origin in relations:
        if source == target or source not in ideas or target not in ideas:
            continue
        edge = edges.setdefault((source, target), {"types": set(), "extracted": False, "cross": False})
        edge["types"].add(kind.replace("_", " "))
        edge["extracted"] |= origin == "extracted"
    for source, target, relation, method in cross:
        if source not in ideas or target not in ideas:
            continue
        edge = edges.setdefault((source, target), {"types": set(), "extracted": False, "cross": True})
        edge["types"].add(LINK_LABELS.get(relation, relation))
        edge["cross"] = True

    undirected = nx.Graph()
    undirected.add_nodes_from(ideas)
    undirected.add_edges_from(edges)
    shown = {i for i in ideas if not connected_only or undirected.degree(i) > 0}

    for book_id, title in books.items():
        if any(ideas[i].book_id == book_id for i in shown):
            graph.nodes.append({"id": f"book:{book_id}", "kind": BOOK, "group": BOOK, "label": title, "depth": 0})
    for entry_id in sorted(shown, key=lambda i: (str(ideas[i].book_id), ideas[i].label.casefold())):
        idea = ideas[entry_id]
        group = max(sorted(idea.types), key=lambda t: idea.types[t]) if idea.types else "concept"
        types = ", ".join(f"{t} {n}" if n > 1 else t for t, n in sorted(idea.types.items()))
        pages = sorted(set(idea.pages))
        graph.nodes.append(
            {
                "id": str(entry_id), "kind": UNIT, "group": group, "label": _shorten(idea.label, 120),
                "summary": _shorten(f"{books.get(idea.book_id, '')}. {idea.units} unit(s): {types}. {idea.sample or ''}"),
                "pages": _pages(pages[0], pages[-1]) if pages else None,
                "review": f"{idea.confirmed} of {idea.units} confirmed in group",
                "source": f"{idea.verified} of {idea.units} verified",
                "uncertain": False,
            }
        )
        graph.links.append({"source": f"book:{idea.book_id}", "target": str(entry_id), "kind": "contains"})
    for (source, target), edge in edges.items():
        if source in shown and target in shown:
            graph.links.append(
                {
                    "source": str(source), "target": str(target), "kind": "relation",
                    "label": " / ".join(sorted(edge["types"])) + (" (across books)" if edge["cross"] else ""),
                    "origin": "across_books" if edge["cross"] else ("extracted" if edge["extracted"] else "ai_suggested"),
                }
            )
            if edge["cross"]:
                graph.cross_links += 1
            else:
                graph.relations += 1
    graph.ideas = len(shown)

    connected = undirected.subgraph(i for i in shown if undirected.degree(i) > 0)
    components = list(nx.connected_components(connected))
    graph.components = len(components)
    graph.largest_component = max((len(c) for c in components), default=0)
    across = {i: 0 for i in ideas}
    for (source, target), edge in edges.items():
        if edge["cross"]:
            across[source] += 1
            across[target] += 1
    stats = [IdeaStat(str(i), ideas[i].label, books.get(ideas[i].book_id, ""), undirected.degree(i), across[i]) for i in shown]
    graph.most_connected = sorted((s for s in stats if s.degree), key=lambda s: (-s.degree, s.label.casefold()))[:10]
    graph.bridges = sorted((s for s in stats if s.across_books), key=lambda s: (-s.across_books, -s.degree, s.label.casefold()))
    for book_id, title in books.items():
        own = [i for i in ideas if ideas[i].book_id == book_id]
        if not own:
            continue
        graph.per_book.append(
            {
                "book": title,
                "ideas": len(own),
                "connected": sum(1 for i in own if undirected.degree(i) > 0),
                "isolated": sum(1 for i in own if undirected.degree(i) == 0),
                "linked_to_other_books": sum(1 for i in own if across[i]),
            }
        )
    return graph


class LibraryGraphService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def graph(self, chosen: LibraryFilter | None = None) -> LibraryGraph:
        chosen = chosen or LibraryFilter()
        books = {
            row.id: row.title
            for row in self.session.execute(select(Book.id, Book.title).order_by(Book.title))
            if not chosen.book_ids or row.id in chosen.book_ids
        }
        rows = self.session.execute(
            select(CanonicalEntry.id, CanonicalEntry.book_id, CanonicalEntry.label, CanonicalMember.unit_id,
                   CanonicalMember.decision, KnowledgeUnit.knowledge_type, KnowledgeUnit.source_status,
                   KnowledgeUnit.page_start, KnowledgeUnit.summary, KnowledgeUnit.content)
            .join(CanonicalMember, CanonicalMember.entry_id == CanonicalEntry.id)
            .join(KnowledgeUnit, KnowledgeUnit.id == CanonicalMember.unit_id)
            .where(CanonicalEntry.scope == "book", CanonicalEntry.book_id.in_(books), CanonicalMember.decision != "rejected")
            .order_by(KnowledgeUnit.page_start.nulls_last())
        ).all()
        ideas: dict[uuid.UUID, _Idea] = {}
        entry_of_unit: dict[uuid.UUID, uuid.UUID] = {}
        for row in rows:
            idea = ideas.setdefault(row.id, _Idea(row.id, row.book_id, row.label))
            idea.units += 1
            idea.types[row.knowledge_type] = idea.types.get(row.knowledge_type, 0) + 1
            idea.verified += row.source_status == "verified"
            idea.confirmed += row.decision == "confirmed"
            if row.page_start:
                idea.pages.append(row.page_start)
            idea.sample = idea.sample or row.summary or row.content
            entry_of_unit[row.unit_id] = row.id

        query = select(KnowledgeRelationship).where(
            KnowledgeRelationship.book_id.in_(books), KnowledgeRelationship.review_status != "rejected"
        )
        if chosen.reviewed_only:
            query = query.where(KnowledgeRelationship.review_status == "approved")
        if not chosen.include_related:
            query = query.where(KnowledgeRelationship.relationship_type != "related_to")
        relations = [
            (entry_of_unit[r.source_unit_id], entry_of_unit[r.target_unit_id], r.relationship_type, r.origin)
            for r in self.session.scalars(query)
            if r.source_unit_id in entry_of_unit and r.target_unit_id in entry_of_unit
        ]
        link_query = select(CanonicalLink).where(CanonicalLink.decision != "rejected", CanonicalLink.relation != "different")
        if chosen.reviewed_only:
            link_query = link_query.where(CanonicalLink.decision == "confirmed")
        if not chosen.include_related:
            link_query = link_query.where(CanonicalLink.relation != "related")
        cross = [(l.source_entry_id, l.target_entry_id, l.relation, l.match_method) for l in self.session.scalars(link_query)]
        return build_library_graph(books, ideas, relations, cross, connected_only=chosen.connected_only)
