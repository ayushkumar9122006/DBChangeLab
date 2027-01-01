from __future__ import annotations

import asyncio
import uuid
from functools import cache

from app.connections.runner import ConnectorRuntime
from app.core.config import get_settings
from app.core.db import Database, set_tenant_context
from app.jobs.celery_app import celery_app
from app.jobs.models import FINAL_STATUSES, BackgroundJob
from app.jobs.runner import execute_job
from app.models import load_all_models
from app.observability.logging import get_logger
from app.observability.metrics import record_job
from app.snapshots.executor import JobOutcome
from app.snapshots.scheduler import queue_due_snapshots
from app.vault.service import Vault, vault_from_settings

log = get_logger(__name__)
# The worker does not import the API; register every table so foreign keys resolve.
load_all_models()


@celery_app.task(name="app.jobs.tasks.ping")
def ping() -> str:
    """Worker liveness probe used by deployment health checks."""
    return "pong"


@cache
def _runtime() -> tuple[ConnectorRuntime, Vault]:
    settings = get_settings()
    return ConnectorRuntime(settings), vault_from_settings(settings)


async def _run(job_id: uuid.UUID, org_id: uuid.UUID) -> JobOutcome:
    runtime, vault = _runtime()
    database = Database(runtime.settings)  # engines are bound to this event loop
    try:
        outcome = await execute_job(database, vault, runtime, job_id, org_id)
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            job = await db.get(BackgroundJob, job_id)
            if job is not None and job.status in FINAL_STATUSES:
                await record_job(runtime.settings, job.kind, job.status)
    finally:
        await database.dispose()
    return outcome


async def _due() -> list[tuple[uuid.UUID, uuid.UUID]]:
    runtime, _ = _runtime()
    database = Database(runtime.settings)
    try:
        return await queue_due_snapshots(database, runtime.settings)
    finally:
        await database.dispose()


@celery_app.task(name="app.jobs.tasks.queue_due_snapshots")
def queue_due() -> None:
    """Queue the snapshots whose schedule is due."""
    for job_id, org_id in asyncio.run(_due()):
        run_job.delay(str(job_id), str(org_id))


@celery_app.task(name="app.jobs.tasks.run_job")
def run_job(job_id: str, org_id: str) -> None:
    """Execute a background job. Retries are scheduled from the job record's state."""
    outcome = asyncio.run(_run(uuid.UUID(job_id), uuid.UUID(org_id)))
    for follow_id, follow_org in outcome.follow_up:
        log.info("job_follow_up", job_id=job_id, follow_up=str(follow_id))
        run_job.delay(str(follow_id), str(follow_org))
    retry_in = outcome.retry_in
    if retry_in is not None:
        log.info("job_retry_scheduled", job_id=job_id, retry_in_s=retry_in)
        run_job.apply_async(args=(job_id, org_id), countdown=retry_in)
