"""Executes dependency graph builds (in the worker process).

Claim -> read the project's latest scans and snapshots -> build in a thread (CPU only, no
transaction open) -> store the graph and finish the job in one transaction. If the inputs
changed while the build ran, another build is queued once this one is final.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Outcome, record
from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.graph import service
from app.graph.builder import BuiltGraph, build_graph
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobKind, JobStatus
from app.jobs.service import create_job, finish, utcnow
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome

log = get_logger(__name__)


async def queue_graph_build(
    database: Database,
    settings: Settings,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by: uuid.UUID | None,
    reason: str,
) -> uuid.UUID | None:
    """Create a build job for the project unless one is already queued or running.
    Returns the new job's id (for the caller to dispatch), or None."""
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job, created = await create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.GRAPH_BUILD.value,
            resource_type="project", resource_id=project_id, params={"trigger": reason},
            created_by=created_by, max_attempts=settings.graph_build_max_attempts,
        )  # fmt: skip
        return job.id if created else None


@dataclass
class _Claim:
    project_id: uuid.UUID
    created_by: uuid.UUID | None
    attempt: int
    max_attempts: int


async def _locked_job(db: AsyncSession, job_id: uuid.UUID) -> BackgroundJob | None:
    return await db.scalar(
        select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
    )


def _cancel(job: BackgroundJob) -> None:
    finish(job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."})


async def _claim(
    database: Database, settings: Settings, job_id: uuid.UUID, org_id: uuid.UUID
) -> _Claim | None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await _locked_job(db, job_id)
        if job is None or job.status in FINAL_STATUSES:
            return None
        if job.cancel_requested:
            _cancel(job)
            return None
        now = utcnow()
        if (
            job.status == JobStatus.RUNNING.value
            and job.heartbeat_at is not None
            and (now - job.heartbeat_at).total_seconds() < settings.job_stale_after_s
        ):
            return None  # another worker holds it
        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        job.started_at = job.started_at or now
        job.heartbeat_at = now
        job.progress = 0.1
        job.progress_message = "Reading scans and snapshots"
        return _Claim(job.resource_id, job.created_by, job.attempts, job.max_attempts)


async def run_graph_job(
    database: Database, settings: Settings, job_id: uuid.UUID, org_id: uuid.UUID
) -> JobOutcome:
    claim = await _claim(database, settings, job_id, org_id)
    if claim is None:
        return JobOutcome()
    started = time.monotonic()
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        inputs = await service.latest_inputs(db, org_id, claim.project_id)
        scans = [await service.load_scan(db, s) for s in inputs[0]]
        snapshots = [await service.load_snapshot(db, s) for s in inputs[1]]
    try:
        built = await asyncio.wait_for(
            asyncio.to_thread(build_graph, scans, snapshots), settings.graph_build_timeout_s
        )
    except TimeoutError:
        return await _fail(database, job_id, org_id, claim, {
            "category": "timeout",
            "message": f"The build did not finish within {settings.graph_build_timeout_s} s.",
            "retryable": False,
        })  # fmt: skip
    duration_ms = round((time.monotonic() - started) * 1000, 1)
    try:
        stored = await _store(database, job_id, org_id, claim, inputs, built, duration_ms,
                              settings.graph_keep_versions)  # fmt: skip
    except IntegrityError:
        # An input was deleted, or another build took the same version, while this one ran.
        log.info("graph_build_conflict", job_id=str(job_id))
        return await _conflict(database, job_id, org_id, claim)
    if not stored:
        return JobOutcome()
    # Inputs that arrived while this build ran are not in it: build again.
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        current = await service.latest_inputs(db, org_id, claim.project_id)
    if current != inputs:
        follow = await queue_graph_build(
            database, settings, org_id, claim.project_id, claim.created_by,
            "inputs changed during build",
        )  # fmt: skip
        if follow is not None:
            return JobOutcome(follow_up=[(follow, org_id)])
    return JobOutcome()


async def _store(
    database: Database,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
    claim: _Claim,
    inputs: tuple[list[uuid.UUID], list[uuid.UUID]],
    built: BuiltGraph,
    duration_ms: float,
    keep: int | None,
) -> bool:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await _locked_job(db, job_id)
        if job is None or job.status in FINAL_STATUSES:
            return False
        if job.cancel_requested:
            _cancel(job)
            return False
        graph = await service.store_graph(
            db, org_id=org_id, project_id=claim.project_id, job_id=job_id,
            created_by=claim.created_by, scan_ids=inputs[0], snapshot_ids=inputs[1],
            built=built, duration_ms=duration_ms,
        )  # fmt: skip
        removed = await service.apply_retention(db, claim.project_id, keep)
        finish(job, JobStatus.SUCCEEDED, result={
            "graph_id": str(graph.id), "version": graph.version, "nodes": graph.node_count,
            "edges": graph.edge_count, "warnings": len(graph.warnings),
        })  # fmt: skip
        await record(
            db, "graph.build.complete", org_id=org_id, actor_user_id=claim.created_by,
            resource_type="dependency_graph", resource_id=graph.id,
            details={"project_id": str(claim.project_id), "version": graph.version,
                     "scans": len(inputs[0]), "snapshots": len(inputs[1]),
                     "removed_versions": removed, "job_id": str(job_id)},
        )  # fmt: skip
        return True


async def _conflict(
    database: Database, job_id: uuid.UUID, org_id: uuid.UUID, claim: _Claim
) -> JobOutcome:
    if claim.attempt >= claim.max_attempts:
        return await _fail(database, job_id, org_id, claim, {
            "category": "conflict",
            "message": "The project's scans or snapshots changed during the build.",
            "retryable": False,
        })  # fmt: skip
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await _locked_job(db, job_id)
        if job is None or job.status in FINAL_STATUSES:
            return JobOutcome()
        job.status = JobStatus.QUEUED.value
        job.progress_message = "Inputs changed during the build; retrying"
    return JobOutcome(retry_in=1.0)


async def _fail(
    database: Database,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
    claim: _Claim,
    error: dict[str, object],
) -> JobOutcome:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await _locked_job(db, job_id)
        if job is not None and job.status not in FINAL_STATUSES:
            finish(job, JobStatus.FAILED, error=error)
            await record(
                db, "graph.build.complete", outcome=Outcome.FAILURE, org_id=org_id,
                actor_user_id=claim.created_by, resource_type="project",
                resource_id=claim.project_id,
                details={"job_id": str(job_id), "error": error.get("category")},
            )  # fmt: skip
    return JobOutcome()
