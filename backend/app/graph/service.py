"""Load graph inputs, store built graphs, and serve queries on stored graphs."""

from __future__ import annotations

import threading
import uuid
from collections import OrderedDict
from typing import Any

from sqlalchemy import delete, func, insert, select, text
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.connections.models import DatabaseConnection
from app.core.errors import NotFound
from app.graph.builder import (
    BUILDER_VERSION,
    BuiltGraph,
    CallIn,
    Certainty,
    ComponentIn,
    FactIn,
    ScanIn,
    SnapshotIn,
)
from app.graph.models import DependencyGraph, GraphEdge, GraphInput, GraphNode
from app.graph.resolver import SnapshotObject
from app.graph.traversal import GEdge, GNode, LoadedGraph
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot
from app.source.models import (
    SourceCall,
    SourceComponent,
    SourceFact,
    SourceFile,
    SourceRepository,
    SourceScan,
)
from app.source.providers import code_url

INSERT_BATCH = 2000


# -- inputs ---------------------------------------------------------------------------------
async def latest_inputs(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """The newest scan of each repository and the newest snapshot of each connection."""
    scans = (
        await db.scalars(
            select(SourceScan.id)
            .where(SourceScan.org_id == org_id, SourceScan.project_id == project_id)
            .ext(distinct_on(SourceScan.repository_id))
            .order_by(SourceScan.repository_id, SourceScan.created_at.desc(), SourceScan.id.desc())
        )
    ).all()
    snapshots = (
        await db.scalars(
            select(SchemaSnapshot.id)
            .where(SchemaSnapshot.org_id == org_id, SchemaSnapshot.project_id == project_id)
            .ext(distinct_on(SchemaSnapshot.connection_id))
            .order_by(SchemaSnapshot.connection_id, SchemaSnapshot.version.desc())
        )
    ).all()
    return sorted(scans), sorted(snapshots)


async def graph_inputs(
    db: AsyncSession, graph_id: uuid.UUID
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    rows = (await db.execute(
        select(GraphInput.scan_id, GraphInput.snapshot_id).where(GraphInput.graph_id == graph_id)
    )).all()  # fmt: skip
    return (
        sorted(r.scan_id for r in rows if r.scan_id is not None),
        sorted(r.snapshot_id for r in rows if r.snapshot_id is not None),
    )


async def load_scan(db: AsyncSession, scan_id: uuid.UUID) -> ScanIn:
    scan = await db.get(SourceScan, scan_id)
    if scan is None:
        raise NotFound("Source scan not found.")
    repo = await db.get(SourceRepository, scan.repository_id)
    components = (
        await db.scalars(select(SourceComponent).where(SourceComponent.scan_id == scan_id))
    ).all()
    facts = (await db.scalars(select(SourceFact).where(SourceFact.scan_id == scan_id))).all()
    calls = (await db.scalars(select(SourceCall).where(SourceCall.scan_id == scan_id))).all()
    paths = (await db.scalars(select(SourceFile.path).where(SourceFile.scan_id == scan_id))).all()
    return ScanIn(
        scan_id=str(scan.id),
        repository_id=str(scan.repository_id),
        repository=repo.full_name if repo else "(deleted repository)",
        commit_sha=scan.commit_sha,
        complete=scan.complete,
        file_paths=list(paths),
        components=[
            ComponentIn(
                id=str(c.id), analyzer_id=c.analyzer_id, kind=c.kind, name=c.name,
                framework=c.framework, language=c.language, certainty=c.certainty, path=c.path,
                line=c.line, end_line=c.end_line, symbol=c.symbol, attributes=c.attributes,
            )
            for c in components
        ],
        facts=[
            FactIn(
                id=str(f.id), component_id=str(f.component_id) if f.component_id else None,
                detector=f.detector, target_kind=f.target_kind, target_name=f.target_name,
                target_family=f.target_family, target_engine=f.target_engine,
                fields=tuple(f.fields or []), operation=f.operation, certainty=f.certainty,
                reason=f.reason, path=f.path, line=f.line, end_line=f.end_line, symbol=f.symbol,
                query_sha256=f.query_sha256,
            )
            for f in facts
        ],
        calls=[
            CallIn(
                id=str(c.id), kind=c.kind, caller_path=c.caller_path, caller_symbol=c.caller_symbol,
                caller_component_id=str(c.caller_component_id) if c.caller_component_id else None,
                callee_path=c.callee_path, callee_symbol=c.callee_symbol,
                callee_component_id=str(c.callee_component_id) if c.callee_component_id else None,
                reason=c.reason, path=c.path, line=c.line, end_line=c.end_line,
            )
            for c in calls
        ],
    )  # fmt: skip


async def load_snapshot(db: AsyncSession, snapshot_id: uuid.UUID) -> SnapshotIn:
    snap = await db.get(SchemaSnapshot, snapshot_id)
    if snap is None:
        raise NotFound("Schema snapshot not found.")
    conn = await db.get(DatabaseConnection, snap.connection_id)
    stmt = select(SchemaObjectRecord).where(SchemaObjectRecord.snapshot_id == snapshot_id)
    rows = (await db.scalars(stmt)).all()
    sid, cid = str(snap.id), str(snap.connection_id)
    return SnapshotIn(
        snapshot_id=sid,
        connection_id=cid,
        connection_name=conn.name if conn else "(deleted connection)",
        engine=snap.engine,
        version=snap.version,
        complete=snap.complete,
        objects=[
            SnapshotObject(
                snapshot_id=sid, connection_id=cid, engine=snap.engine, key=o.key, kind=o.kind,
                name=o.name, path=tuple(o.path), parent_key=o.parent_key, origin=o.origin,
                definition=o.definition or {},
            )
            for o in rows
        ],
    )  # fmt: skip


# -- storage --------------------------------------------------------------------------------
async def store_graph(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    job_id: uuid.UUID | None,
    created_by: uuid.UUID | None,
    scan_ids: list[uuid.UUID],
    snapshot_ids: list[uuid.UUID],
    built: BuiltGraph,
    duration_ms: float,
) -> DependencyGraph:
    # Versions are per project; the unique constraint settles concurrent builds.
    version = (
        await db.scalar(
            select(func.coalesce(func.max(DependencyGraph.version), 0)).where(
                DependencyGraph.project_id == project_id
            )
        )
        or 0
    ) + 1
    graph = DependencyGraph(
        org_id=org_id, project_id=project_id, job_id=job_id, version=version,
        builder_version=BUILDER_VERSION, node_count=len(built.nodes),
        edge_count=len(built.edges), stats=built.stats, warnings=built.warnings,
        limitations=built.limitations, duration_ms=duration_ms, created_by=created_by,
    )  # fmt: skip
    db.add(graph)
    await db.flush()
    inputs = [
        {"graph_id": graph.id, "position": i, "org_id": org_id, "kind": kind,
         "scan_id": sid if kind == "source_scan" else None,
         "snapshot_id": sid if kind == "schema_snapshot" else None}
        for i, (kind, sid) in enumerate(
            [("source_scan", s) for s in scan_ids] + [("schema_snapshot", s) for s in snapshot_ids]
        )
    ]  # fmt: skip
    if inputs:
        await db.execute(insert(GraphInput), inputs)
    nodes = [
        {"graph_id": graph.id, "node_id": n.id, "org_id": org_id, "key": n.key, "layer": n.layer,
         "kind": n.kind, "label": n.label, "status": n.status, "parent_id": n.parent_id,
         "attributes": n.attributes}
        for n in built.nodes
    ]  # fmt: skip
    for i in range(0, len(nodes), INSERT_BATCH):
        await db.execute(insert(GraphNode), nodes[i : i + INSERT_BATCH])
    edges = [
        {"graph_id": graph.id, "edge_id": e.id, "org_id": org_id, "src": e.src, "dst": e.dst,
         "kind": e.kind, "certainty": e.certainty.value, "confidence": e.confidence,
         "attributes": e.attributes, "evidence": e.evidence}
        for e in built.edges
    ]  # fmt: skip
    for i in range(0, len(edges), INSERT_BATCH):
        await db.execute(insert(GraphEdge), edges[i : i + INSERT_BATCH])
    return graph


# -- queries --------------------------------------------------------------------------------
async def list_graphs(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[DependencyGraph], uuid.UUID | None]:  # fmt: skip
    stmt = select(DependencyGraph).where(
        DependencyGraph.org_id == org_id, DependencyGraph.project_id == project_id
    )
    if cursor is not None:
        stmt = stmt.where(DependencyGraph.id < cursor)
    rows = list((await db.scalars(stmt.order_by(DependencyGraph.id.desc()).limit(limit + 1))).all())
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_graph(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, graph_id: uuid.UUID | None
) -> DependencyGraph:
    """A graph of the project by id, or its newest graph when ``graph_id`` is None."""
    stmt = select(DependencyGraph).where(
        DependencyGraph.org_id == org_id, DependencyGraph.project_id == project_id
    )
    if graph_id is not None:
        stmt = stmt.where(DependencyGraph.id == graph_id)
    graph = await db.scalar(stmt.order_by(DependencyGraph.version.desc()).limit(1))
    if graph is None:
        raise NotFound(
            "Dependency graph not found."
            if graph_id
            else "No dependency graph has been built for this project yet."
        )
    return graph


async def search_nodes(
    db: AsyncSession, graph_id: uuid.UUID, *, q: str | None, kind: str | None,
    layer: str | None, status: str | None, limit: int, offset: int,
) -> tuple[list[GraphNode], int]:  # fmt: skip
    stmt = select(GraphNode).where(GraphNode.graph_id == graph_id)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(GraphNode.label.ilike(f"%{escaped}%", escape="\\"))
    if kind:
        stmt = stmt.where(GraphNode.kind == kind)
    if layer:
        stmt = stmt.where(GraphNode.layer == layer)
    if status:
        stmt = stmt.where(GraphNode.status == status)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = (
        await db.scalars(
            stmt.order_by(func.length(GraphNode.label), GraphNode.label, GraphNode.node_id)
            .offset(offset)
            .limit(limit)
        )
    ).all()
    return list(rows), total


async def get_nodes(db: AsyncSession, graph_id: uuid.UUID, ids: list[int]) -> list[GraphNode]:
    if not ids:
        return []
    rows = (
        await db.scalars(
            select(GraphNode).where(GraphNode.graph_id == graph_id, GraphNode.node_id.in_(ids))
        )
    ).all()
    return list(rows)


async def get_edges(db: AsyncSession, graph_id: uuid.UUID, ids: list[int]) -> list[GraphEdge]:
    if not ids:
        return []
    rows = (
        await db.scalars(
            select(GraphEdge).where(GraphEdge.graph_id == graph_id, GraphEdge.edge_id.in_(ids))
        )
    ).all()
    return list(rows)


async def get_node(db: AsyncSession, graph_id: uuid.UUID, node_id: int) -> GraphNode:
    rows = await get_nodes(db, graph_id, [node_id])
    if not rows:
        raise NotFound("Node not found in this graph.")
    return rows[0]


async def get_edge(db: AsyncSession, graph_id: uuid.UUID, edge_id: int) -> GraphEdge:
    rows = await get_edges(db, graph_id, [edge_id])
    if not rows:
        raise NotFound("Edge not found in this graph.")
    return rows[0]


# -- loaded graphs (immutable, cached per process) --------------------------------------------
class _GraphCache:
    """Small LRU of loaded graphs. Keys include the organization; callers must have
    authorised access to the graph (through the RLS-scoped lookup) before using it."""

    def __init__(self, size: int = 4) -> None:
        self.size = size
        self._items: OrderedDict[tuple[uuid.UUID, uuid.UUID], LoadedGraph] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: tuple[uuid.UUID, uuid.UUID]) -> LoadedGraph | None:
        with self._lock:
            item = self._items.get(key)
            if item is not None:
                self._items.move_to_end(key)
            return item

    def put(self, key: tuple[uuid.UUID, uuid.UUID], graph: LoadedGraph) -> None:
        with self._lock:
            self._items[key] = graph
            self._items.move_to_end(key)
            while len(self._items) > self.size:
                self._items.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


graph_cache = _GraphCache()


async def load_graph(db: AsyncSession, graph: DependencyGraph) -> LoadedGraph:
    key = (graph.org_id, graph.id)
    cached = graph_cache.get(key)
    if cached is not None:
        return cached
    node_rows = (
        await db.execute(
            select(
                GraphNode.node_id, GraphNode.key, GraphNode.layer, GraphNode.kind,
                GraphNode.label, GraphNode.status, GraphNode.parent_id, GraphNode.attributes,
            ).where(GraphNode.graph_id == graph.id)
        )
    ).all()  # fmt: skip
    edge_rows = (
        await db.execute(
            select(
                GraphEdge.edge_id, GraphEdge.src, GraphEdge.dst, GraphEdge.kind,
                GraphEdge.certainty, GraphEdge.confidence, GraphEdge.attributes,
            ).where(GraphEdge.graph_id == graph.id)
        )
    ).all()  # fmt: skip
    loaded = LoadedGraph(
        [GNode(r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]) for r in node_rows],
        [GEdge(r[0], r[1], r[2], r[3], Certainty(r[4]), r[5], r[6]) for r in edge_rows],
    )
    graph_cache.put(key, loaded)
    return loaded


def source_url(web_url: str, data: dict[str, Any]) -> str | None:
    """The link to a code location (repository, commit, path and line)."""
    repo, sha, path, line = (
        data.get("repository"), data.get("commit_sha"), data.get("path"), data.get("line")
    )  # fmt: skip
    if not (repo and sha and path and isinstance(line, int)):
        return None
    end = data.get("end_line")
    return code_url(web_url, repo, sha, path, line, end if isinstance(end, int) else None)


def node_summary(n: GNode | GraphNode) -> dict[str, Any]:
    node_id = n.id if isinstance(n, GNode) else n.node_id
    return {
        "id": node_id, "key": n.key, "layer": n.layer, "kind": n.kind, "label": n.label,
        "status": n.status, "parent_id": n.parent_id, "attributes": n.attributes,
    }  # fmt: skip


async def apply_retention(db: AsyncSession, project_id: uuid.UUID, keep: int | None) -> list[int]:
    """Delete graphs beyond the newest ``keep``. Deleting a graph deletes the change analyses
    made from it, so a graph that has any is kept."""
    if keep is None:
        return []
    newest = (
        select(DependencyGraph.id)
        .where(DependencyGraph.project_id == project_id)
        .order_by(DependencyGraph.version.desc())
        .limit(keep)
    )
    versions = await db.scalars(
        delete(DependencyGraph)
        .where(
            DependencyGraph.project_id == project_id,
            DependencyGraph.id.not_in(newest),
            text("NOT EXISTS (SELECT 1 FROM change_analyses a "
                 "WHERE a.graph_id = dependency_graphs.id)"),
        )
        .returning(DependencyGraph.version)
        .execution_options(synchronize_session=False)
    )  # fmt: skip
    return sorted(versions)
