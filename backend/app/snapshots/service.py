"""Snapshot storage, object browsing and snapshot comparison."""

from __future__ import annotations

import json
import uuid
from typing import Any

from dbchangelab_connectors.sdk.metadata import ObjectOrigin, SchemaObject, Snapshot
from dbchangelab_connectors.sdk.schema_diff import diff_objects, possible_renames, summarize
from sqlalchemy import delete, exists, func, insert, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.audit.service import record
from app.changes.models import ChangeAnalysis
from app.compatibility.models import CompatibilityReport
from app.core.errors import InvalidInput, NotFound
from app.graph.models import DependencyGraph, GraphInput
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot, SnapshotSchedule
from app.snapshots.schemas import (
    DiffOut,
    DiffSummaryOut,
    ObjectChangeOut,
    PossibleRenameOut,
    SchemaObjectOut,
    SnapshotOut,
    SnapshotRef,
)

INSERT_BATCH = 2000


async def store_snapshot(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    job_id: uuid.UUID | None,
    created_by: uuid.UUID | None,
    snapshot: Snapshot,
) -> SchemaSnapshot:
    # Serialise version allocation per connection (one transaction-scoped lock).
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
        {"k": f"schema_snapshot:{connection_id}"},
    )
    current = await db.scalar(
        select(func.max(SchemaSnapshot.version)).where(
            SchemaSnapshot.connection_id == connection_id
        )
    )
    previous = await latest_snapshot(db, connection_id)
    comparable = previous is not None and previous.complete and snapshot.complete
    stored = SchemaSnapshot(
        changed_from_previous=(previous.fingerprint != snapshot.fingerprint)
        if previous is not None and comparable
        else None,
        org_id=org_id,
        project_id=project_id,
        connection_id=connection_id,
        job_id=job_id,
        version=(current or 0) + 1,
        adapter_id=snapshot.adapter_id,
        engine=snapshot.engine,
        server_version=snapshot.server.version[:128],
        fingerprint=snapshot.fingerprint,
        fingerprint_algorithm=snapshot.fingerprint_algorithm,
        format_version=snapshot.format_version,
        complete=snapshot.complete,
        object_count=len(snapshot.objects),
        kinds=snapshot.kinds(),
        server=snapshot.server.model_dump(mode="json"),
        scope=snapshot.scope,
        options=snapshot.options.model_dump(mode="json"),
        canonicalization=snapshot.canonicalization,
        warnings=snapshot.warnings,
        limitations=snapshot.limitations,
        adapter_version=snapshot.adapter_version,
        sdk_version=snapshot.sdk_version,
        started_at=snapshot.started_at,
        duration_ms=snapshot.duration_ms,
        created_by=created_by,
    )
    db.add(stored)
    await db.flush()
    rows = [
        {
            "snapshot_id": stored.id,
            "org_id": org_id,
            "key": o.key,
            "kind": o.kind,
            "name": o.name,
            "path": o.path,
            "parent_key": o.parent_key,
            "origin": o.origin.value,
            "fingerprint": o.fingerprint(),
            "definition": o.definition,
            "details": o.details,
            "statistics": o.statistics,
        }
        for o in snapshot.objects
    ]
    for start in range(0, len(rows), INSERT_BATCH):
        await db.execute(insert(SchemaObjectRecord), rows[start : start + INSERT_BATCH])
    return stored


async def apply_retention(db: AsyncSession, org_id: uuid.UUID, connection_id: uuid.UUID) -> int:
    """Delete versions beyond the schedule's limit. Deleting a snapshot deletes the analyses made
    from it, so those that have any are kept whatever their age."""
    schedule = await db.get(SnapshotSchedule, connection_id)
    if schedule is None or schedule.keep_versions is None:
        return 0
    newest = (
        select(SchemaSnapshot.id)
        .where(SchemaSnapshot.connection_id == connection_id)
        .order_by(SchemaSnapshot.version.desc())
        .limit(schedule.keep_versions)
    )
    graph = (  # deleting an input deletes the graph: the current one must stay
        select(DependencyGraph.id)
        .where(DependencyGraph.project_id == schedule.project_id)
        .order_by(DependencyGraph.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    removed = list(
        await db.scalars(
            delete(SchemaSnapshot)
            .where(
                SchemaSnapshot.connection_id == connection_id,
                SchemaSnapshot.id.not_in(newest),
                ~exists().where(ChangeAnalysis.snapshot_id == SchemaSnapshot.id),
                ~exists().where(
                    GraphInput.snapshot_id == SchemaSnapshot.id, GraphInput.graph_id == graph
                ),
                ~exists().where(CompatibilityReport.snapshot_id == SchemaSnapshot.id),
            )
            .returning(SchemaSnapshot.version)
        )
    )
    if removed:
        await record(
            db,
            "schema.snapshot.retention",
            org_id=org_id,
            resource_type="connection",
            resource_id=connection_id,
            details={"versions": sorted(removed), "keep": schedule.keep_versions},
        )
    return len(removed)


async def latest_snapshot(db: AsyncSession, connection_id: uuid.UUID) -> SchemaSnapshot | None:
    return await db.scalar(
        select(SchemaSnapshot)
        .where(SchemaSnapshot.connection_id == connection_id)
        .order_by(SchemaSnapshot.version.desc())
        .limit(1)
    )


async def list_snapshots(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    *,
    limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[SchemaSnapshot], uuid.UUID | None]:
    stmt = select(SchemaSnapshot).where(
        SchemaSnapshot.org_id == org_id,
        SchemaSnapshot.project_id == project_id,
        SchemaSnapshot.connection_id == connection_id,
    )
    if cursor is not None:
        stmt = stmt.where(SchemaSnapshot.id < cursor)
    rows = list((await db.scalars(stmt.order_by(SchemaSnapshot.id.desc()).limit(limit + 1))).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor


async def get_snapshot(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, snapshot_id: uuid.UUID
) -> SchemaSnapshot:
    snap = await db.scalar(
        select(SchemaSnapshot).where(
            SchemaSnapshot.id == snapshot_id,
            SchemaSnapshot.org_id == org_id,
            SchemaSnapshot.project_id == project_id,
        )
    )
    if snap is None:
        raise NotFound("Snapshot not found.")
    return snap


def snapshot_out(snap: SchemaSnapshot) -> SnapshotOut:
    return SnapshotOut.model_validate(snap)


def _children_count(snapshot_id: uuid.UUID) -> Any:
    child = aliased(SchemaObjectRecord)
    return (
        select(func.count())
        .where(child.snapshot_id == snapshot_id, child.parent_key == SchemaObjectRecord.key)
        .correlate(SchemaObjectRecord)
        .scalar_subquery()
    )


def _object_out(row: SchemaObjectRecord, children: int) -> SchemaObjectOut:
    return SchemaObjectOut(
        key=row.key,
        kind=row.kind,
        name=row.name,
        path=row.path,
        parent_key=row.parent_key,
        origin=row.origin,
        fingerprint=row.fingerprint,
        definition=row.definition,
        details=row.details,
        statistics=row.statistics,
        children=children,
    )


async def list_objects(
    db: AsyncSession,
    snapshot: SchemaSnapshot,
    *,
    parent_key: str | None,
    kind: str | None,
    query: str | None,
    limit: int,
    cursor: str | None,
) -> tuple[list[SchemaObjectOut], str | None]:
    """Without ``parent_key`` or ``query``: the top-level objects. With ``query``: a
    case-insensitive name search over the whole snapshot."""
    stmt = select(SchemaObjectRecord, _children_count(snapshot.id)).where(
        SchemaObjectRecord.snapshot_id == snapshot.id
    )
    if query:
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(SchemaObjectRecord.name.ilike(f"%{escaped}%", escape="\\"))
    elif parent_key is not None:
        stmt = stmt.where(SchemaObjectRecord.parent_key == parent_key)
    else:
        stmt = stmt.where(SchemaObjectRecord.parent_key.is_(None))
    if kind:
        stmt = stmt.where(SchemaObjectRecord.kind == kind)
    if cursor is not None:
        stmt = stmt.where(SchemaObjectRecord.key > cursor)
    result = await db.execute(stmt.order_by(SchemaObjectRecord.key).limit(limit + 1))
    rows = [(row[0], int(row[1])) for row in result.all()]
    items = [_object_out(rec, count) for rec, count in rows[:limit]]
    next_cursor = rows[limit - 1][0].key if len(rows) > limit else None
    return items, next_cursor


async def get_object(db: AsyncSession, snapshot: SchemaSnapshot, key: str) -> SchemaObjectOut:
    row = (
        await db.execute(
            select(SchemaObjectRecord, _children_count(snapshot.id)).where(
                SchemaObjectRecord.snapshot_id == snapshot.id, SchemaObjectRecord.key == key
            )
        )
    ).first()
    if row is None:
        raise NotFound("Object not found in this snapshot.")
    return _object_out(row[0], int(row[1]))


async def export_json(db: AsyncSession, snapshot: SchemaSnapshot) -> str:
    rows = await db.scalars(
        select(SchemaObjectRecord)
        .where(SchemaObjectRecord.snapshot_id == snapshot.id)
        .order_by(SchemaObjectRecord.key)
    )
    fields = ("key", "kind", "path", "parent_key", "origin", "fingerprint", "definition",
              "details", "statistics")  # fmt: skip
    return json.dumps(
        {
            "format": "dbchangelab-snapshot-v1",
            "snapshot": snapshot_out(snapshot).model_dump(mode="json"),
            "objects": [{f: getattr(row, f) for f in fields} for row in rows],
        },
        ensure_ascii=False,
    )


def _to_sdk(row: SchemaObjectRecord) -> SchemaObject:
    return SchemaObject(
        kind=row.kind,
        path=row.path,
        parent_key=row.parent_key,
        origin=ObjectOrigin(row.origin),
        definition=row.definition,
        details=row.details,
    )


def _ref(snap: SchemaSnapshot) -> SnapshotRef:
    return SnapshotRef(
        id=snap.id,
        connection_id=snap.connection_id,
        version=snap.version,
        fingerprint=snap.fingerprint,
        server_version=snap.server_version,
        created_at=snap.created_at,
        complete=snap.complete,
    )


async def diff_snapshots(
    db: AsyncSession, base: SchemaSnapshot, target: SchemaSnapshot, *, max_changes: int
) -> DiffOut:
    if base.adapter_id != target.adapter_id:
        raise InvalidInput(
            f"Snapshots of different engines cannot be compared ({base.adapter_id} vs "
            f"{target.adapter_id})."
        )
    # Find candidate keys in SQL (JSONB equality ignores key order, like the canonical
    # form), then compare only those objects attribute by attribute.
    b = aliased(SchemaObjectRecord)
    t = aliased(SchemaObjectRecord)
    b_sub = select(b).where(b.snapshot_id == base.id).subquery("b")
    t_sub = select(t).where(t.snapshot_id == target.id).subquery("t")
    candidates = (
        select(func.coalesce(t_sub.c.key, b_sub.c.key))
        .select_from(t_sub.join(b_sub, t_sub.c.key == b_sub.c.key, full=True))
        .where(
            or_(
                t_sub.c.key.is_(None),
                b_sub.c.key.is_(None),
                t_sub.c.definition.is_distinct_from(b_sub.c.definition),
                t_sub.c.details.is_distinct_from(b_sub.c.details),
                t_sub.c.origin.is_distinct_from(b_sub.c.origin),
            )
        )
    )
    before: list[SchemaObject] = []
    after: list[SchemaObject] = []
    rows = await db.scalars(
        select(SchemaObjectRecord).where(
            SchemaObjectRecord.snapshot_id.in_([base.id, target.id]),
            SchemaObjectRecord.key.in_(candidates),
        )
    )
    for row in rows:
        (before if row.snapshot_id == base.id else after).append(_to_sdk(row))
    changes = diff_objects(before, after)
    renames = possible_renames(before, after)
    summary = summarize(changes)
    return DiffOut(
        base=_ref(base),
        target=_ref(target),
        same_fingerprint=base.fingerprint == target.fingerprint,
        comparable=base.complete and target.complete,
        summary=DiffSummaryOut.model_validate(summary.model_dump()),
        total_changes=len(changes),
        truncated=len(changes) > max_changes,
        changes=[ObjectChangeOut.model_validate(c.model_dump()) for c in changes[:max_changes]],
        possible_renames=[PossibleRenameOut.model_validate(r.model_dump()) for r in renames],
    )
