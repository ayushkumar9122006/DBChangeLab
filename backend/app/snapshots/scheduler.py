"""Scheduled snapshots: claim the schedules that are due and queue their jobs."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text

from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.jobs import service as jobs
from app.jobs.models import JobKind
from app.snapshots.models import SnapshotSchedule
from app.snapshots.schemas import SnapshotRequest

BATCH = 100


async def queue_due_snapshots(
    database: Database, settings: Settings, *, now: datetime | None = None
) -> list[tuple[uuid.UUID, uuid.UUID]]:
    """Returns ``(job id, organization id)`` of the jobs to hand to a worker. Safe to run in
    several places at once: a schedule is claimed by one of them."""
    now = now or datetime.now(UTC)
    async with database.sessionmaker() as db, db.begin():
        await db.execute(text("SELECT set_config('app.scheduler', 'on', true)"))
        due = list(
            await db.scalars(
                select(SnapshotSchedule)
                .where(SnapshotSchedule.next_run_at <= now)
                .order_by(SnapshotSchedule.next_run_at)
                .limit(BATCH)
                .with_for_update(skip_locked=True)
            )
        )
        claimed = [(s.org_id, s.project_id, s.connection_id) for s in due]
        for schedule in due:
            schedule.last_run_at = now
            schedule.next_run_at = now + timedelta(hours=schedule.interval_hours)

    queued = []
    for org_id, project_id, connection_id in claimed:
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            job, created = await jobs.create_job(
                db,
                org_id=org_id,
                project_id=project_id,
                kind=JobKind.SCHEMA_SNAPSHOT.value,
                resource_type="connection",
                resource_id=connection_id,
                params={"options": SnapshotRequest().model_dump(), "scheduled": True},
                created_by=None,
                max_attempts=settings.snapshot_max_attempts,
            )
            if created:
                queued.append((job.id, org_id))
    return queued
