from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CertaintyLiteral = Literal["confirmed", "inferred", "uncertain"]


class GraphOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    job_id: uuid.UUID | None
    version: int
    builder_version: str
    node_count: int
    edge_count: int
    stats: dict[str, Any]
    warnings: list[str]
    duration_ms: float
    created_at: datetime


class GraphInputOut(BaseModel):
    kind: Literal["source_scan", "schema_snapshot"]
    id: uuid.UUID
    label: str
    detail: str


class GraphDetailOut(GraphOut):
    limitations: list[str]
    inputs: list[GraphInputOut]
    # Whether newer scans or snapshots exist than the ones this graph was built from.
    stale: bool


class NodeOut(BaseModel):
    id: int
    key: str
    layer: Literal["application", "database"]
    kind: str
    label: str
    status: Literal["present", "not_found", "unresolved"]
    parent_id: int | None
    attributes: dict[str, Any]


class NodePageOut(BaseModel):
    items: list[NodeOut]
    total: int


class EdgeOut(BaseModel):
    id: int
    src: int
    dst: int
    kind: str
    certainty: CertaintyLiteral
    confidence: float
    attributes: dict[str, Any]


class EvidenceOut(BaseModel):
    """One piece of evidence behind an edge. ``type`` is source_fact (a database access
    found in code), call (a static call or enqueue), schema (database metadata from a
    snapshot), manifest (service grouping) or derived (aggregated from other edges)."""

    type: str
    certainty: CertaintyLiteral
    detail: str | None = None
    url: str | None = Field(None, description="Link to the source lines at the scanned commit")
    data: dict[str, Any]


class EdgeDetailOut(EdgeOut):
    evidence: list[EvidenceOut]
    evidence_total: int
    source: NodeOut
    target: NodeOut


class NodeDetailOut(NodeOut):
    parent: NodeOut | None
    incoming: list[EdgeOut]
    outgoing: list[EdgeOut]
    neighbours: list[NodeOut]
    edges_truncated: bool


class SubgraphOut(BaseModel):
    centre: int
    nodes: list[NodeOut]
    edges: list[EdgeOut]
    truncated: bool


class StepOut(BaseModel):
    edge_id: int
    src: int
    dst: int
    relation: str
    kind: str
    certainty: CertaintyLiteral = Field(description="What this edge counts for on this path")
    edge_certainty: CertaintyLiteral = Field(description="The edge's own certainty")


class ReachedOut(BaseModel):
    node: NodeOut
    category: Literal["database_object", "component", "code", "service", "other"]
    certainty: CertaintyLiteral
    depth: int
    direct: bool
    path: list[StepOut]


class QueryOut(BaseModel):
    """A code location whose database access touches an affected object."""

    node_id: int
    edge_id: int
    target_id: int
    target: str
    operation: str
    certainty: CertaintyLiteral
    path: str
    line: int
    url: str | None
    query_sha256: str | None
    reason: str


class TraversalOut(BaseModel):
    graph_id: uuid.UUID
    start: NodeOut
    total: int
    counts: dict[str, dict[str, int]] = Field(
        description="category -> certainty -> number of nodes"
    )
    items: list[ReachedOut]
    truncated: bool
    notes: list[str]


class BlastRadiusOut(TraversalOut):
    queries: list[QueryOut]
    queries_total: int


class PathOut(BaseModel):
    found: bool
    certainty: CertaintyLiteral | None
    nodes: list[NodeOut]
    steps: list[StepOut]
