from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Response, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, VaultDep, require_permission_detached
from app.core.config import Settings
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import InvalidInput
from app.core.mail import mail_configured
from app.core.pagination import Page, PageParams, page_params
from app.jobs import service as jobs
from app.jobs.models import JobKind
from app.jobs.router import DispatcherDep
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project
from app.snapshots import alerts, service
from app.snapshots.models import SchemaSnapshot, SnapshotSchedule
from app.snapshots.schemas import (
    DiffOut,
    ObjectPage,
    ScheduleOut,
    ScheduleRequest,
    SchemaObjectOut,
    SnapshotOut,
    SnapshotRequest,
)

router = APIRouter(tags=["schemas"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"
SNAPSHOT = PROJECT + "/snapshots/{snapshot_id}"

ReadSchemas = Annotated[OrgContext, Depends(require_permission(Permission.CONNECTION_READ))]
DeleteSchemas = Annotated[OrgContext, Depends(require_permission(Permission.SCHEMA_DELETE))]
CaptureSchemas = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.SCHEMA_SNAPSHOT))
]


@router.post(
    PROJECT + "/connections/{connection_id}/snapshots",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=JobOut,
)
async def capture_snapshot(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    ctx: CaptureSchemas,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
    body: Annotated[SnapshotRequest | None, Body()] = None,
) -> JobOut:
    """Start a background job that discovers the database's metadata and stores a
    versioned snapshot. If a snapshot job for the connection is already queued or
    running, that job is returned instead of starting another one."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await limiter.hit(f"snapshot:org:{org_id}", settings.snapshot_rate_per_hour, 3600)
    options = (body or SnapshotRequest()).model_dump()
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await connections.get_connection(db, org_id, project_id, connection_id)
        adapter = connections.resolve_adapter(runtime, conn.adapter_id)
        if adapter.declared_capabilities.level("metadata.discovery").value == "unsupported":
            raise InvalidInput(f"The {conn.adapter_id} adapter does not support discovery.")
        job, created = await jobs.create_job(
            db,
            org_id=org_id,
            project_id=project_id,
            kind=JobKind.SCHEMA_SNAPSHOT.value,
            resource_type="connection",
            resource_id=conn.id,
            params={"options": options},
            created_by=user_id,
            max_attempts=settings.snapshot_max_attempts,
        )
        if created:
            await record(
                db,
                "schema.snapshot.request",
                meta=meta,
                org_id=org_id,
                actor_user_id=user_id,
                resource_type="connection",
                resource_id=conn.id,
                details={"job_id": str(job.id)},
            )
        out = JobOut.model_validate(job)
    if created:
        # Only after the job row is committed, so the worker always finds it.
        dispatcher.enqueue(job.id, org_id)
    return out


@router.get(PROJECT + "/snapshots", response_model=Page[SnapshotOut])
async def list_snapshots(
    project_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
    connection_id: Annotated[uuid.UUID, Query()],
) -> Page[SnapshotOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, next_cursor = await service.list_snapshots(
        db, ctx.organization.id, project_id, connection_id, limit=page.limit, cursor=page.cursor
    )
    return Page[SnapshotOut](
        items=[service.snapshot_out(s) for s in items], next_cursor=next_cursor
    )


async def _snapshot(
    db: DbSession, ctx: OrgContext, project_id: uuid.UUID, snapshot_id: uuid.UUID
) -> SchemaSnapshot:
    return await service.get_snapshot(db, ctx.organization.id, project_id, snapshot_id)


@router.get(SNAPSHOT, response_model=SnapshotOut)
async def get_snapshot(
    project_id: uuid.UUID, snapshot_id: uuid.UUID, ctx: ReadSchemas, db: DbSession
) -> SnapshotOut:
    return service.snapshot_out(await _snapshot(db, ctx, project_id, snapshot_id))


@router.get(SNAPSHOT + "/export", response_class=Response)
async def export_snapshot(
    project_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    """The whole snapshot as one JSON file: its description and every object."""
    snap = await _snapshot(db, ctx, project_id, snapshot_id)
    body = await service.export_json(db, snap)
    await record(
        db,
        "schema.snapshot.export",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="schema_snapshot",
        resource_id=snap.id,
        details={"version": snap.version},
    )
    return Response(
        body,
        media_type="application/json",
        headers={"content-disposition": f'attachment; filename="snapshot-{snap.id}.json"'},
    )


@router.get(SNAPSHOT + "/objects", response_model=ObjectPage)
async def list_objects(
    project_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    parent_key: Annotated[str | None, Query(max_length=4096)] = None,
    kind: Annotated[str | None, Query(max_length=64)] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    cursor: Annotated[str | None, Query(max_length=4096)] = None,
) -> ObjectPage:
    """Browse a snapshot: top-level objects by default, the children of ``parent_key``,
    or a name search (``q``) across all objects."""
    snap = await _snapshot(db, ctx, project_id, snapshot_id)
    items, next_cursor = await service.list_objects(
        db, snap, parent_key=parent_key, kind=kind, query=q, limit=limit, cursor=cursor
    )
    return ObjectPage(items=items, next_cursor=next_cursor)


@router.get(SNAPSHOT + "/object", response_model=SchemaObjectOut)
async def get_object(
    project_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    key: Annotated[str, Query(min_length=1, max_length=4096)],
) -> SchemaObjectOut:
    snap = await _snapshot(db, ctx, project_id, snapshot_id)
    return await service.get_object(db, snap, key)


@router.get(SNAPSHOT + "/diff", response_model=DiffOut)
async def diff_snapshot(
    project_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    base: Annotated[uuid.UUID, Query(description="Snapshot to compare against")],
    max_changes: Annotated[int, Query(ge=1, le=5000)] = 2000,
) -> DiffOut:
    """Changes from ``base`` to this snapshot. Both must belong to the project; they may
    come from different connections of the same engine (e.g. staging vs production)."""
    target = await _snapshot(db, ctx, project_id, snapshot_id)
    base_snap = await _snapshot(db, ctx, project_id, base)
    return await service.diff_snapshots(db, base_snap, target, max_changes=max_changes)


SCHEDULE = PROJECT + "/connections/{connection_id}/schedule"
ManageSchedules = Annotated[OrgContext, Depends(require_permission(Permission.SCHEMA_SNAPSHOT))]


def _schedule_out(schedule: SnapshotSchedule, settings: Settings) -> ScheduleOut:
    return ScheduleOut(
        connection_id=schedule.connection_id, interval_hours=schedule.interval_hours,
        next_run_at=schedule.next_run_at, last_run_at=schedule.last_run_at,
        alert_email=schedule.alert_email, email_available=mail_configured(settings),
        webhook_host=schedule.webhook_host, keep_versions=schedule.keep_versions,
        last_alert_at=schedule.last_alert_at, last_alert_error=schedule.last_alert_error,
    )  # fmt: skip


@router.get(SCHEDULE, response_model=ScheduleOut | None)
async def get_schedule(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    ctx: ReadSchemas,
    db: DbSession,
    settings: SettingsDep,
) -> ScheduleOut | None:
    await connections.get_connection(db, ctx.organization.id, project_id, connection_id)
    schedule = await db.get(SnapshotSchedule, connection_id)
    return _schedule_out(schedule, settings) if schedule else None


@router.put(SCHEDULE, response_model=ScheduleOut)
async def set_schedule(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    body: ScheduleRequest,
    ctx: ManageSchedules,
    db: DbSession,
    runtime: RuntimeDep,
    vault: VaultDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> ScheduleOut:
    """Take a snapshot every ``interval_hours``, starting within a minute. One that differs from
    the latest is stored, recorded as drift and announced where the schedule says; one that does
    not is not stored. Emails go to whoever saved the schedule last."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    conn = await connections.get_connection(db, org_id, project_id, connection_id)
    adapter = connections.resolve_adapter(runtime, conn.adapter_id)
    if adapter.declared_capabilities.level("metadata.discovery").value == "unsupported":
        raise InvalidInput(f"The {conn.adapter_id} adapter does not support discovery.")
    schedule = await db.get(SnapshotSchedule, connection_id)
    if schedule is None:
        schedule = SnapshotSchedule(connection_id=conn.id, org_id=org_id, project_id=project_id)
        db.add(schedule)
    schedule.created_by = user_id
    schedule.next_run_at = datetime.now(UTC)
    schedule.interval_hours = body.interval_hours
    schedule.alert_email = body.alert_email
    schedule.keep_versions = body.keep_versions
    if body.webhook_url:
        host = alerts.check_url(body.webhook_url, settings)
        sealed = await vault.encrypt(
            db, org_id, alerts.webhook_record(conn.id), {"url": body.webhook_url}
        )
        schedule.webhook_host = host
        schedule.webhook_key_id, schedule.webhook_ciphertext = sealed.data_key_id, sealed.ciphertext
    elif body.webhook_url == "":
        schedule.webhook_host = schedule.webhook_key_id = schedule.webhook_ciphertext = None
    await db.flush()
    await record(
        db,
        "schema.schedule.set",
        meta=meta,
        org_id=org_id,
        actor_user_id=user_id,
        resource_type="connection",
        resource_id=conn.id,
        details={
            "interval_hours": body.interval_hours,
            "alert_email": body.alert_email,
            "webhook_host": schedule.webhook_host,
            "keep_versions": body.keep_versions,
        },
    )
    return _schedule_out(schedule, settings)


@router.delete(SCHEDULE, status_code=status.HTTP_204_NO_CONTENT)
async def delete_schedule(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    ctx: ManageSchedules,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    await connections.get_connection(db, ctx.organization.id, project_id, connection_id)
    schedule = await db.get(SnapshotSchedule, connection_id)
    if schedule is not None:
        await db.delete(schedule)
        await record(
            db,
            "schema.schedule.delete",
            meta=meta,
            org_id=ctx.organization.id,
            actor_user_id=ctx.principal.user.id,
            resource_type="connection",
            resource_id=connection_id,
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(SNAPSHOT, status_code=status.HTTP_204_NO_CONTENT)
async def delete_snapshot(
    project_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    ctx: DeleteSchemas,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    snap = await _snapshot(db, ctx, project_id, snapshot_id)
    details = {
        "connection_id": str(snap.connection_id),
        "version": snap.version,
        "fingerprint": snap.fingerprint,
    }
    await db.delete(snap)
    await db.flush()
    await record(
        db,
        "schema.snapshot.delete",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="schema_snapshot",
        resource_id=snapshot_id,
        details=details,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
