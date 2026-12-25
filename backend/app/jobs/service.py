"""Job records: creation, lookup, cancellation and state transitions."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFound
from app.core.quotas import enforce_quota
from app.jobs.models import ACTIVE_STATUSES, FINAL_STATUSES, BackgroundJob, JobStatus


def utcnow() -> datetime:
    return datetime.now(UTC)


async def create_job(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    project_id: uuid.UUID | None,
    kind: str,
    resource_type: str,
    resource_id: uuid.UUID,
    params: dict[str, Any],
    created_by: uuid.UUID | None,
    max_attempts: int,
) -> tuple[BackgroundJob, bool]:
    """Create a queued job, or return the active job of the same kind for the resource.
    Returns ``(job, created)``."""
    existing = await active_job(db, kind, resource_id)
    if existing is not None:
        return existing, False
    if created_by is not None:  # follow-up work queued by the platform is not limited
        await enforce_quota(
            db, "quota_active_jobs_per_org", org_id, BackgroundJob.id,
            BackgroundJob.org_id == org_id, BackgroundJob.status.in_(ACTIVE_STATUSES),
        )  # fmt: skip
    job = BackgroundJob(
        org_id=org_id,
        project_id=project_id,
        kind=kind,
        status=JobStatus.QUEUED.value,
        resource_type=resource_type,
        resource_id=resource_id,
        params=params,
        progress=0.0,
        attempts=0,
        max_attempts=max_attempts,
        cancel_requested=False,
        created_by=created_by,
    )
    try:
        async with db.begin_nested():
            db.add(job)
            await db.flush()
    except IntegrityError:
        # Lost a race with a concurrent request: the other job is the active one.
        existing = await active_job(db, kind, resource_id)
        if existing is None:
            raise
        return existing, False
    return job, True


async def active_job(db: AsyncSession, kind: str, resource_id: uuid.UUID) -> BackgroundJob | None:
    job: BackgroundJob | None = await db.scalar(
        select(BackgroundJob).where(
            BackgroundJob.kind == kind,
            BackgroundJob.resource_id == resource_id,
            BackgroundJob.status.in_(ACTIVE_STATUSES),
        )
    )
    return job


async def get_job(db: AsyncSession, org_id: uuid.UUID, job_id: uuid.UUID) -> BackgroundJob:
    job = await db.scalar(
        select(BackgroundJob).where(BackgroundJob.id == job_id, BackgroundJob.org_id == org_id)
    )
    if job is None:
        raise NotFound("Job not found.")
    return job


async def list_jobs(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    project_id: uuid.UUID | None,
    resource_id: uuid.UUID | None,
    limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[BackgroundJob], uuid.UUID | None]:
    stmt = select(BackgroundJob).where(BackgroundJob.org_id == org_id)
    if project_id is not None:
        stmt = stmt.where(BackgroundJob.project_id == project_id)
    if resource_id is not None:
        stmt = stmt.where(BackgroundJob.resource_id == resource_id)
    if cursor is not None:
        stmt = stmt.where(BackgroundJob.id < cursor)
    rows = list((await db.scalars(stmt.order_by(BackgroundJob.id.desc()).limit(limit + 1))).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor


def finish(
    job: BackgroundJob,
    status: JobStatus,
    *,
    error: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    assert status.value in FINAL_STATUSES
    job.status = status.value
    job.finished_at = utcnow()
    job.error = error
    job.result = result
    if status is JobStatus.SUCCEEDED:
        job.progress = 1.0
        job.progress_message = "Finished"


def request_cancel(job: BackgroundJob) -> bool:
    """Returns True when the job was cancelled immediately (it had not started)."""
    if job.status in FINAL_STATUSES:
        return False
    job.cancel_requested = True
    if job.status == JobStatus.QUEUED.value:
        finish(job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."})
        return True
    return False
