"""Runs one job by id: looks up its kind and calls the matching executor."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import select

from app.connections.runner import ConnectorRuntime
from app.core.db import Database, set_tenant_context
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobKind, JobStatus
from app.jobs.service import finish
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome, run_snapshot_job
from app.source.executor import run_source_scan_job
from app.vault.service import Vault

Executor = Callable[
    [Database, Vault, ConnectorRuntime, uuid.UUID, uuid.UUID], Awaitable[JobOutcome]
]
log = get_logger(__name__)


async def _source_scan(
    database: Database,
    vault: Vault,
    runtime: ConnectorRuntime,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:
    outcome = await run_source_scan_job(database, runtime.settings, job_id, org_id)
    return JobOutcome(retry_in=outcome.retry_in)


EXECUTORS: dict[str, Executor] = {
    JobKind.SCHEMA_SNAPSHOT.value: run_snapshot_job,
    JobKind.SOURCE_SCAN.value: _source_scan,
}


async def execute_job(
    database: Database,
    vault: Vault,
    runtime: ConnectorRuntime,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        kind = await db.scalar(select(BackgroundJob.kind).where(BackgroundJob.id == job_id))
    executor = EXECUTORS.get(kind or "")
    if executor is None:
        return JobOutcome()
    try:
        return await executor(database, vault, runtime, job_id, org_id)
    except Exception:
        # An unexpected platform error must not leave the job queued or running forever.
        log.exception("job_internal_error", job_id=str(job_id))
        await _fail_unexpected(database, job_id, org_id)
        return JobOutcome()


async def _fail_unexpected(database: Database, job_id: uuid.UUID, org_id: uuid.UUID) -> None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is not None and job.status not in FINAL_STATUSES:
            finish(
                job,
                JobStatus.FAILED,
                error={
                    "category": "internal_error",
                    "message": "The job failed because of an internal error; see the server logs.",
                    "retryable": False,
                },
            )
