"""Application-database dependency graphs.

A graph is an immutable, versioned build for one project from a fixed set of inputs: the
latest source scan of each repository and the latest schema snapshot of each connection at
build time. Nodes and edges are numbered within their graph. Every edge carries its evidence
(the source facts, calls or schema metadata it was derived from) and a certainty:

- ``confirmed``: literal evidence in the code that matches exactly one object in a snapshot,
  or catalog metadata read from the database.
- ``inferred``: derived through a convention, a name-based resolution step or sampling.
- ``uncertain``: built at runtime, ambiguous, or not found in any snapshot.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Float, ForeignKey, Index, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class DependencyGraph(IdMixin, Base):
    __tablename__ = "dependency_graphs"
    __table_args__ = (UniqueConstraint("project_id", "version"),)

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="SET NULL")
    )
    version: Mapped[int]
    builder_version: Mapped[str] = mapped_column(String(32))
    node_count: Mapped[int]
    edge_count: Mapped[int]
    stats: Mapped[dict[str, Any]] = mapped_column(JSONB)
    warnings: Mapped[list[str]] = mapped_column(JSONB)
    limitations: Mapped[list[str]] = mapped_column(JSONB)
    duration_ms: Mapped[float]
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class GraphInput(Base):
    """A scan or snapshot a graph was built from. Deleting the input deletes the graph (a
    database trigger), so a graph never shows evidence that no longer exists."""

    __tablename__ = "graph_inputs"
    __table_args__ = (
        Index("ix_graph_inputs_scan", "scan_id"),
        Index("ix_graph_inputs_snapshot", "snapshot_id"),
    )

    graph_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dependency_graphs.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(16))  # source_scan | schema_snapshot
    scan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_scans.id", ondelete="CASCADE")
    )
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("schema_snapshots.id", ondelete="CASCADE")
    )


class GraphNode(Base):
    __tablename__ = "graph_nodes"
    __table_args__ = (
        UniqueConstraint("graph_id", "key"),
        Index("ix_graph_nodes_kind", "graph_id", "kind"),
    )

    graph_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dependency_graphs.id", ondelete="CASCADE"), primary_key=True
    )
    node_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(Text)
    layer: Mapped[str] = mapped_column(String(16))  # application | database
    kind: Mapped[str] = mapped_column(String(64))
    label: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16))  # present | not_found | unresolved
    parent_id: Mapped[int | None] = mapped_column(Integer)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB)


class GraphEdge(Base):
    __tablename__ = "graph_edges"
    __table_args__ = (
        Index("ix_graph_edges_src", "graph_id", "src"),
        Index("ix_graph_edges_dst", "graph_id", "dst"),
    )

    graph_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("dependency_graphs.id", ondelete="CASCADE"), primary_key=True
    )
    edge_id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    src: Mapped[int] = mapped_column(Integer)
    dst: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(32))
    certainty: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[float] = mapped_column(Float)
    attributes: Mapped[dict[str, Any]] = mapped_column(JSONB)
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
