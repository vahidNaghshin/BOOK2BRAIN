"""The knowledge of one document as a graph: the book's structure as a tree, knowledge units as its leaves,
and the relationships between units as extra links.

Read-only. The result is plain data (lists of dicts) so any view can draw it; nothing here knows about the
screen that shows it.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.services.errors import DocumentNotFoundError
from database.models import Book, Document, KnowledgeRelationship, KnowledgeUnit, StructuralNode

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
