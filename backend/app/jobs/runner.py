"""Runs one job by id: looks up its kind and calls the matching executor."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable

from sqlalchemy import select

from app.connections.runner import ConnectorRuntime
from app.contracts.executor import run_contract_job
from app.core.db import Database, set_tenant_context
from app.experiments.executor import run_experiment_job
from app.graph.executor import queue_graph_build, run_graph_job
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobKind, JobStatus
from app.jobs.service import finish
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome, run_snapshot_job
from app.source.executor import run_source_scan_job
from app.vault.service import Vault
from app.workload.executor import run_workload_job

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
    outcome = await run_source_scan_job(database, runtime.settings, vault, job_id, org_id)
    return JobOutcome(retry_in=outcome.retry_in)


async def _graph_build(
    database: Database,
    vault: Vault,
    runtime: ConnectorRuntime,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:
    return await run_graph_job(database, runtime.settings, job_id, org_id)


EXECUTORS: dict[str, Executor] = {
    JobKind.SCHEMA_SNAPSHOT.value: run_snapshot_job,
    JobKind.SOURCE_SCAN.value: _source_scan,
    JobKind.GRAPH_BUILD.value: _graph_build,
    JobKind.CONTRACT_RUN.value: run_contract_job,
    JobKind.WORKLOAD_CAPTURE.value: run_workload_job,
    JobKind.EXPERIMENT_RUN.value: run_experiment_job,
}
# Jobs whose success changes a project's dependency graph inputs.
GRAPH_INPUT_KINDS = {JobKind.SCHEMA_SNAPSHOT.value, JobKind.SOURCE_SCAN.value}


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
        outcome = await executor(database, vault, runtime, job_id, org_id)
    except Exception:
        # An unexpected platform error must not leave the job queued or running forever.
        log.exception("job_internal_error", job_id=str(job_id))
        await _fail_unexpected(database, job_id, org_id)
        return JobOutcome()
    if kind in GRAPH_INPUT_KINDS and runtime.settings.graph_auto_build:
        try:
            follow = await _graph_after(database, runtime, job_id, org_id)
        except Exception:  # the finished job stands; a failed follow-up is only logged
            log.exception("graph_follow_up_failed", job_id=str(job_id))
            follow = None
        if follow is not None:
            outcome.follow_up.append((follow, org_id))
    return outcome


async def _graph_after(
    database: Database, runtime: ConnectorRuntime, job_id: uuid.UUID, org_id: uuid.UUID
) -> uuid.UUID | None:
    """Queue a graph build for the project of a scan or snapshot job that succeeded."""
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(select(BackgroundJob).where(BackgroundJob.id == job_id))
        if job is None or job.status != JobStatus.SUCCEEDED.value or job.project_id is None:
            return None
        project_id, created_by, kind = job.project_id, job.created_by, job.kind
    return await queue_graph_build(
        database, runtime.settings, org_id, project_id, created_by, f"{kind} succeeded"
    )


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
