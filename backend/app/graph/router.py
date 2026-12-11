"""Dependency graphs: build, browse, inspect evidence, blast radius, dependencies, paths."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections.models import DatabaseConnection
from app.core.config import Settings
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import InvalidInput, NotFound
from app.core.pagination import Page, PageParams, page_params
from app.graph import service, traversal
from app.graph.models import DependencyGraph, GraphEdge, GraphNode
from app.graph.schemas import (
    BlastRadiusOut,
    EdgeDetailOut,
    EdgeOut,
    EvidenceOut,
    GraphDetailOut,
    GraphInputOut,
    GraphOut,
    NodeDetailOut,
    NodeOut,
    NodePageOut,
    PathOut,
    QueryOut,
    ReachedOut,
    StepOut,
    SubgraphOut,
    TraversalOut,
)
from app.jobs import service as jobs
from app.jobs.models import JobKind
from app.jobs.router import DispatcherDep
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission, require_permission_detached
from app.projects.service import get_project
from app.snapshots.models import SchemaSnapshot
from app.source.models import SourceRepository, SourceScan

router = APIRouter(tags=["graph"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"
GRAPH = PROJECT + "/graphs/{graph_id}"
NODE = GRAPH + "/nodes/{node_id}"

ReadGraph = Annotated[OrgContext, Depends(require_permission(Permission.GRAPH_READ))]
BuildGraphDetached = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.GRAPH_BUILD))
]
GraphRef = Annotated[str, "a graph id, or 'latest'"]
MAX_EDGES_PER_DIRECTION = 200
MAX_QUERIES = 500


async def _graph(
    db: DbSession, ctx: OrgContext, project_id: uuid.UUID, ref: str
) -> DependencyGraph:
    if ref == "latest":
        return await service.get_graph(db, ctx.organization.id, project_id, None)
    try:
        graph_id = uuid.UUID(ref)
    except ValueError as exc:
        raise NotFound("Dependency graph not found.") from exc
    return await service.get_graph(db, ctx.organization.id, project_id, graph_id)


def _node(n: GraphNode | traversal.GNode) -> NodeOut:
    return NodeOut.model_validate(service.node_summary(n))


def _edge(e: GraphEdge | traversal.GEdge) -> EdgeOut:
    edge_id = e.edge_id if isinstance(e, GraphEdge) else e.id
    return EdgeOut(
        id=edge_id, src=e.src, dst=e.dst, kind=e.kind, certainty=str(e.certainty),
        confidence=e.confidence, attributes=e.attributes,
    )  # fmt: skip


def _source_url(settings: Settings, data: dict[str, Any]) -> str | None:
    repo, sha, path, line = (
        data.get("repository"), data.get("commit_sha"), data.get("path"), data.get("line")
    )  # fmt: skip
    if not (repo and sha and path and isinstance(line, int)):
        return None
    end = data.get("end_line")
    anchor = f"#L{line}" + (f"-L{end}" if isinstance(end, int) and end > line else "")
    return f"{settings.github_web_url.rstrip('/')}/{repo}/blob/{sha}/{path}{anchor}"


def _evidence(settings: Settings, item: dict[str, Any]) -> EvidenceOut:
    detail = item.get("detail") or item.get("reason")
    return EvidenceOut(
        type=item.get("type", "unknown"), certainty=item.get("certainty", "uncertain"),
        detail=detail,
        url=_source_url(settings, item) if item.get("type") in ("source_fact", "call") else None,
        data={k: v for k, v in item.items() if k not in ("type", "certainty")},
    )  # fmt: skip


# -- build and list -------------------------------------------------------------------------
@router.post(PROJECT + "/graphs/build", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def build(
    project_id: uuid.UUID,
    ctx: BuildGraphDetached,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> JobOut:
    """Build a new graph version from the project's latest scans and snapshots. An active
    build of the project is returned instead of starting another one."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await limiter.hit(f"graph-build:project:{project_id}", settings.graph_build_rate_per_hour, 3600)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        await get_project(db, org_id, project_id)
        job, created = await jobs.create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.GRAPH_BUILD.value,
            resource_type="project", resource_id=project_id, params={"trigger": "manual"},
            created_by=user_id, max_attempts=settings.graph_build_max_attempts,
        )  # fmt: skip
        if created:
            await record(
                db, "graph.build.request", meta=meta, org_id=org_id, actor_user_id=user_id,
                resource_type="project", resource_id=project_id, details={"job_id": str(job.id)},
            )  # fmt: skip
        out = JobOut.model_validate(job)
    if created:
        dispatcher.enqueue(job.id, org_id)
    return out


@router.get(PROJECT + "/graphs", response_model=Page[GraphOut])
async def list_graphs(
    project_id: uuid.UUID,
    ctx: ReadGraph,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[GraphOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, cursor = await service.list_graphs(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[GraphOut](items=[GraphOut.model_validate(g) for g in items], next_cursor=cursor)


@router.get(GRAPH, response_model=GraphDetailOut)
async def get_graph(
    project_id: uuid.UUID, graph_id: GraphRef, ctx: ReadGraph, db: DbSession
) -> GraphDetailOut:
    """A graph by id, or ``latest``."""
    graph = await _graph(db, ctx, project_id, graph_id)
    scan_ids, snapshot_ids = await service.graph_inputs(db, graph.id)
    inputs: list[GraphInputOut] = []
    for sid in scan_ids:
        scan = await db.get(SourceScan, sid)
        repo = await db.get(SourceRepository, scan.repository_id) if scan else None
        if scan is not None:
            inputs.append(GraphInputOut(
                kind="source_scan", id=sid, label=repo.full_name if repo else "(deleted)",
                detail=f"commit {scan.commit_sha[:12]}",
            ))  # fmt: skip
    for sid in snapshot_ids:
        snap = await db.get(SchemaSnapshot, sid)
        conn = await db.get(DatabaseConnection, snap.connection_id) if snap else None
        if snap is not None:
            inputs.append(GraphInputOut(
                kind="schema_snapshot", id=sid, label=conn.name if conn else "(deleted)",
                detail=f"{snap.engine} snapshot v{snap.version}",
            ))  # fmt: skip
    latest = await service.latest_inputs(db, ctx.organization.id, project_id)
    return GraphDetailOut(
        **GraphOut.model_validate(graph).model_dump(), limitations=graph.limitations,
        inputs=inputs, stale=latest != (scan_ids, snapshot_ids),
    )  # fmt: skip


# -- nodes and edges ------------------------------------------------------------------------
@router.get(GRAPH + "/nodes", response_model=NodePageOut)
async def search_nodes(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    ctx: ReadGraph,
    db: DbSession,
    q: Annotated[str | None, Query(max_length=200)] = None,
    kind: Annotated[str | None, Query(max_length=64)] = None,
    layer: Annotated[Literal["application", "database"] | None, Query()] = None,
    node_status: Annotated[
        Literal["present", "not_found", "unresolved"] | None, Query(alias="status")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100_000)] = 0,
) -> NodePageOut:
    """Search nodes by label (case-insensitive substring), kind, layer and status."""
    graph = await _graph(db, ctx, project_id, graph_id)
    rows, total = await service.search_nodes(
        db, graph.id, q=q, kind=kind, layer=layer, status=node_status, limit=limit, offset=offset
    )
    return NodePageOut(items=[_node(n) for n in rows], total=total)


@router.get(NODE, response_model=NodeDetailOut)
async def get_node(
    project_id: uuid.UUID, graph_id: GraphRef, node_id: int, ctx: ReadGraph, db: DbSession
) -> NodeDetailOut:
    graph = await _graph(db, ctx, project_id, graph_id)
    loaded = await service.load_graph(db, graph)
    node = loaded.nodes.get(node_id)
    if node is None:
        raise NotFound("Node not found in this graph.")
    incoming = loaded.inc.get(node_id, [])
    outgoing = loaded.out.get(node_id, [])
    truncated = len(incoming) > MAX_EDGES_PER_DIRECTION or len(outgoing) > MAX_EDGES_PER_DIRECTION
    incoming, outgoing = incoming[:MAX_EDGES_PER_DIRECTION], outgoing[:MAX_EDGES_PER_DIRECTION]
    others = {e.src for e in incoming} | {e.dst for e in outgoing}
    parent = loaded.nodes.get(node.parent_id) if node.parent_id is not None else None
    return NodeDetailOut(
        **_node(node).model_dump(), parent=_node(parent) if parent else None,
        incoming=[_edge(e) for e in incoming], outgoing=[_edge(e) for e in outgoing],
        neighbours=[_node(loaded.nodes[i]) for i in sorted(others)], edges_truncated=truncated,
    )  # fmt: skip


@router.get(NODE + "/neighbourhood", response_model=SubgraphOut)
async def neighbourhood(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    node_id: int,
    ctx: ReadGraph,
    db: DbSession,
    depth: Annotated[int, Query(ge=1, le=3)] = 1,
    limit: Annotated[int, Query(ge=2, le=300)] = 120,
) -> SubgraphOut:
    """Nodes within ``depth`` edges of the node and the edges among them."""
    graph = await _graph(db, ctx, project_id, graph_id)
    loaded = await service.load_graph(db, graph)
    if node_id not in loaded.nodes:
        raise NotFound("Node not found in this graph.")
    ids, edge_ids, truncated = traversal.neighbourhood(loaded, node_id, depth, limit)
    return SubgraphOut(
        centre=node_id, nodes=[_node(loaded.nodes[i]) for i in ids],
        edges=[_edge(loaded.edges[e]) for e in edge_ids], truncated=truncated,
    )  # fmt: skip


@router.get(GRAPH + "/edges/{edge_id}", response_model=EdgeDetailOut)
async def get_edge(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    edge_id: int,
    ctx: ReadGraph,
    db: DbSession,
    settings: SettingsDep,
) -> EdgeDetailOut:
    """An edge with the evidence it was derived from (up to 50 items; ``evidence_total``
    counts all of them)."""
    graph = await _graph(db, ctx, project_id, graph_id)
    edge = await service.get_edge(db, graph.id, edge_id)
    ends = {n.node_id: n for n in await service.get_nodes(db, graph.id, [edge.src, edge.dst])}
    return EdgeDetailOut(
        **_edge(edge).model_dump(), evidence=[_evidence(settings, ev) for ev in edge.evidence],
        evidence_total=int(edge.attributes.get("evidence_total", len(edge.evidence))),
        source=_node(ends[edge.src]), target=_node(ends[edge.dst]),
    )  # fmt: skip


# -- traversals -----------------------------------------------------------------------------
def _category(
    node: traversal.GNode,
) -> Literal["database_object", "component", "code", "service", "other"]:
    if node.layer == "database":
        return "database_object"
    if node.kind in traversal.COMPONENT_KINDS:
        return "component"
    if node.kind in traversal.CODE_KINDS:
        return "code"
    if node.kind == "service":
        return "service"
    return "other"


def _steps(loaded: traversal.LoadedGraph, path: list[traversal.Step]) -> list[StepOut]:
    out = []
    for s in path:
        e = loaded.edges[s.edge_id]
        out.append(
            StepOut(
                edge_id=e.id, src=s.src, dst=s.dst, relation=s.relation, kind=e.kind,
                certainty=s.certainty.value, edge_certainty=e.certainty.value,
            )
        )  # fmt: skip
    return out


def _traversal_out(
    graph: DependencyGraph, loaded: traversal.LoadedGraph, result: traversal.TraversalResult,
    limit: int, direct_relations: set[str],
) -> TraversalOut:  # fmt: skip
    rank = {"confirmed": 0, "inferred": 1, "uncertain": 2}
    reached = sorted(
        result.reached,
        key=lambda r: (rank[r.certainty.value], r.depth, loaded.nodes[r.node_id].label),
    )
    counts: dict[str, dict[str, int]] = {}
    items: list[ReachedOut] = []
    for r in reached:
        node = loaded.nodes[r.node_id]
        category = _category(node)
        bucket = counts.setdefault(category, {})
        bucket[r.certainty.value] = bucket.get(r.certainty.value, 0) + 1
        if len(items) < limit:
            calls = sum(1 for s in r.path if s.relation in direct_relations)
            items.append(ReachedOut(
                node=_node(node), category=category, certainty=r.certainty.value,
                depth=r.depth, direct=calls == 0, path=_steps(loaded, r.path),
            ))  # fmt: skip
    return TraversalOut(
        graph_id=graph.id, start=_node(loaded.nodes[result.start]), total=len(reached),
        counts=counts, items=items, truncated=result.truncated or len(reached) > limit,
        notes=result.notes,
    )  # fmt: skip


@router.get(NODE + "/blast-radius", response_model=BlastRadiusOut)
async def blast_radius(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    node_id: int,
    ctx: ReadGraph,
    db: DbSession,
    settings: SettingsDep,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> BlastRadiusOut:
    """What may be affected if this object changes or is removed, each with the path of
    edges that leads to it and the certainty of that path (its weakest edge). ``queries``
    lists the code locations whose database access touches an affected object."""
    graph = await _graph(db, ctx, project_id, graph_id)
    loaded = await service.load_graph(db, graph)
    if node_id not in loaded.nodes:
        raise NotFound("Node not found in this graph.")
    result = traversal.blast_radius(loaded, node_id)
    out = _traversal_out(graph, loaded, result, limit, {"called_by", "enqueued_by"})
    # The edges through which code reaches an affected object carry the query evidence.
    access: dict[int, traversal.Reached] = {}
    for r in result.reached:
        if r.path and r.path[-1].relation in ("accessed_by", "accesses_table"):
            access[r.path[-1].edge_id] = r
    edges = await service.get_edges(db, graph.id, sorted(access))
    queries: list[QueryOut] = []
    total = 0
    for edge in edges:
        r = access[edge.edge_id]
        step = r.path[-1]
        for ev in edge.evidence:
            if ev.get("type") != "source_fact":
                continue
            total += 1
            if len(queries) >= MAX_QUERIES:
                continue
            queries.append(QueryOut(
                node_id=step.dst, edge_id=edge.edge_id, target_id=step.src,
                target=loaded.nodes[step.src].label, operation=str(ev.get("operation", "")),
                certainty=r.certainty.value, path=str(ev.get("path", "")),
                line=int(ev.get("line", 1)), url=_source_url(settings, ev),
                query_sha256=ev.get("query_sha256"), reason=str(ev.get("reason", "")),
            ))  # fmt: skip
    queries.sort(
        key=lambda q: (q.certainty != "confirmed", q.certainty != "inferred", q.path, q.line)
    )
    return BlastRadiusOut(**out.model_dump(), queries=queries, queries_total=total)


@router.get(NODE + "/dependencies", response_model=TraversalOut)
async def dependencies(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    node_id: int,
    ctx: ReadGraph,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=1000)] = 500,
) -> TraversalOut:
    """What this code depends on: database objects it accesses itself (direct) or through
    the functions and jobs it calls or enqueues (indirect)."""
    graph = await _graph(db, ctx, project_id, graph_id)
    loaded = await service.load_graph(db, graph)
    if node_id not in loaded.nodes:
        raise NotFound("Node not found in this graph.")
    result = traversal.dependencies(loaded, node_id)
    return _traversal_out(graph, loaded, result, limit, {"calls", "enqueues"})


@router.get(GRAPH + "/path", response_model=PathOut)
async def path(
    project_id: uuid.UUID,
    graph_id: GraphRef,
    ctx: ReadGraph,
    db: DbSession,
    source: Annotated[int, Query(alias="from")],
    target: Annotated[int, Query(alias="to")],
) -> PathOut:
    """The most certain, then shortest, dependency path between two nodes."""
    graph = await _graph(db, ctx, project_id, graph_id)
    loaded = await service.load_graph(db, graph)
    if source not in loaded.nodes or target not in loaded.nodes:
        raise NotFound("Node not found in this graph.")
    if source == target:
        raise InvalidInput("Choose two different nodes.")
    found = traversal.path_between(loaded, source, target)
    if found is None:
        return PathOut(found=False, certainty=None, nodes=[], steps=[])
    ids = [source, *(s.dst for s in found.path)]
    return PathOut(
        found=True, certainty=found.certainty.value, nodes=[_node(loaded.nodes[i]) for i in ids],
        steps=_steps(loaded, found.path),
    )  # fmt: skip
