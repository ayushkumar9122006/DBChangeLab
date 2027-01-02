"""Executes schema snapshot jobs (in the worker process).

The external database is only contacted while no internal-database transaction is
open. While discovery runs on the connector thread pool, the job's heartbeat and
progress are persisted every few seconds and cancellation requests are picked up.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryCancelled,
    DiscoveryMonitor,
    DiscoveryOptions,
    Snapshot,
)
from dbchangelab_connectors.sdk.redaction import redact_text
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Outcome, record
from app.connections import service as connections
from app.connections.models import DatabaseConnection
from app.connections.runner import ConnectorRuntime
from app.core.db import Database, set_tenant_context
from app.core.errors import AppError
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobStatus
from app.jobs.service import finish, utcnow
from app.observability.logging import get_logger
from app.snapshots.alerts import send_drift_alert
from app.snapshots.service import apply_retention, latest_snapshot, store_snapshot
from app.vault.service import Vault

log = get_logger(__name__)


@dataclass
class JobOutcome:
    """What the dispatcher should do next: retry after ``retry_in`` seconds, and/or start
    the jobs in ``follow_up`` ((job id, organization id) pairs created after this job)."""

    retry_in: float | None = None
    follow_up: list[tuple[uuid.UUID, uuid.UUID]] = field(default_factory=list)


@dataclass
class _Shared:
    """State shared with the discovery thread (simple attribute writes are atomic)."""

    progress: float = 0.0
    message: str = "Starting"
    cancel: bool = False


@dataclass
class _Claim:
    adapter: Adapter
    config: ConnectionConfig
    options: DiscoveryOptions
    connection_id: uuid.UUID
    project_id: uuid.UUID
    created_by: uuid.UUID | None
    attempt: int
    max_attempts: int


async def _claim(
    database: Database,
    vault: Vault,
    runtime: ConnectorRuntime,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> _Claim | None:
    settings = runtime.settings
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None or job.status in FINAL_STATUSES:
            return None
        now = utcnow()
        if job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
            return None
        if (
            job.status == JobStatus.RUNNING.value
            and job.heartbeat_at is not None
            and (now - job.heartbeat_at).total_seconds() < settings.job_stale_after_s
        ):
            return None  # another worker is running it
        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        job.started_at = job.started_at or now
        job.heartbeat_at = now
        job.progress = 0.0
        job.progress_message = "Connecting"
        try:
            conn = await db.scalar(
                select(DatabaseConnection).where(
                    DatabaseConnection.id == job.resource_id, DatabaseConnection.org_id == org_id
                )
            )
            if conn is None:
                raise AppError("The connection no longer exists.")
            adapter = connections.resolve_adapter(runtime, conn.adapter_id)
            secrets = await connections.load_secrets(db, vault, conn)
            config = connections.build_config(adapter, conn.config, dict(secrets))
            options = DiscoveryOptions.model_validate(job.params.get("options", {}))
        except AppError as exc:
            finish(
                job,
                JobStatus.FAILED,
                error={"category": "configuration_error", "message": exc.detail},
            )
            return None
        return _Claim(
            adapter=adapter,
            config=config,
            options=options,
            connection_id=conn.id,
            project_id=conn.project_id,
            created_by=job.created_by,
            attempt=job.attempts,
            max_attempts=job.max_attempts,
        )


async def _beat(database: Database, job_id: uuid.UUID, org_id: uuid.UUID, shared: _Shared) -> None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.get(BackgroundJob, job_id)
        if job is None:
            shared.cancel = True
            return
        job.heartbeat_at = utcnow()
        job.progress = round(min(shared.progress, 0.99), 4)
        job.progress_message = shared.message[:200]
        if job.cancel_requested:
            shared.cancel = True


@dataclass
class _Result:
    snapshot: Snapshot | None = None
    error: dict[str, Any] | None = None
    cancelled: bool = False


async def _discover(
    database: Database,
    runtime: ConnectorRuntime,
    claim: _Claim,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> _Result:
    settings = runtime.settings
    shared = _Shared()

    def progress(fraction: float, message: str) -> None:
        shared.progress, shared.message = fraction, message

    monitor = DiscoveryMonitor(
        on_progress=progress,
        is_cancelled=lambda: shared.cancel,
        deadline_s=settings.snapshot_timeout_s,
    )

    def work() -> Snapshot:
        with claim.adapter.open(claim.config, context=runtime.context) as session:
            return session.discover(claim.options, monitor)

    future = runtime.run(work)
    hard_deadline = time.monotonic() + settings.snapshot_timeout_s + 60
    while True:
        done, _ = await asyncio.wait({future}, timeout=settings.job_heartbeat_interval_s)
        if done:
            break
        if time.monotonic() > hard_deadline:
            # The driver did not honour its own timeouts; stop waiting for it.
            shared.cancel = True
            with contextlib.suppress(Exception):
                future.cancel()
            return _Result(
                error={
                    "category": "timeout",
                    "message": f"Discovery did not finish within {settings.snapshot_timeout_s} s.",
                    "retryable": False,
                }
            )
        try:
            await _beat(database, job_id, org_id, shared)
        except Exception:  # a heartbeat failure must not abort the discovery
            log.warning("job_heartbeat_failed", job_id=str(job_id))
    try:
        return _Result(snapshot=future.result())
    except DiscoveryCancelled:
        return _Result(cancelled=True)
    except AdapterError as exc:
        error = exc.to_dict()
        error["message"] = redact_text(error.get("message") or "", claim.config.secret_values())
        error.pop("detail", None)
        return _Result(error=error)
    except Exception as exc:
        log.exception("snapshot_job_internal_error", job_id=str(job_id))
        return _Result(
            error={
                "category": "adapter_internal_error",
                "message": type(exc).__name__,
                "retryable": False,
            }
        )


async def _succeed(
    db: AsyncSession, job: BackgroundJob, claim: _Claim, org_id: uuid.UUID, snapshot: Snapshot
) -> None:
    if job.params.get("scheduled"):
        previous = await latest_snapshot(db, claim.connection_id)
        if (
            previous is not None
            and previous.complete
            and snapshot.complete
            and previous.fingerprint == snapshot.fingerprint
        ):
            # Nothing changed: a scheduled look does not add a version.
            finish(
                job,
                JobStatus.SUCCEEDED,
                result={
                    "unchanged": True,
                    "snapshot_id": str(previous.id),
                    "version": previous.version,
                    "fingerprint": previous.fingerprint,
                },
            )
            return
    stored = await store_snapshot(
        db,
        org_id=org_id,
        project_id=claim.project_id,
        connection_id=claim.connection_id,
        job_id=job.id,
        created_by=claim.created_by,
        snapshot=snapshot,
    )
    finish(
        job,
        JobStatus.SUCCEEDED,
        result={
            "snapshot_id": str(stored.id),
            "version": stored.version,
            "fingerprint": stored.fingerprint,
            "object_count": stored.object_count,
            "complete": stored.complete,
        },
    )
    await record(
        db,
        "schema.snapshot.capture",
        org_id=org_id,
        actor_user_id=claim.created_by,
        resource_type="schema_snapshot",
        resource_id=stored.id,
        details={
            "connection_id": str(claim.connection_id),
            "version": stored.version,
            "fingerprint": stored.fingerprint,
            "objects": stored.object_count,
            "job_id": str(job.id),
        },
    )
    if stored.changed_from_previous:
        await record(
            db,
            "schema.drift_detected",
            org_id=org_id,
            actor_user_id=claim.created_by,
            resource_type="connection",
            resource_id=claim.connection_id,
            details={"snapshot_id": str(stored.id), "version": stored.version},
        )
    if job.params.get("scheduled"):
        await apply_retention(db, org_id, claim.connection_id)


async def _fail(
    db: AsyncSession,
    job: BackgroundJob,
    claim: _Claim,
    org_id: uuid.UUID,
    error: dict[str, Any],
    retry_base_s: int,
) -> float | None:
    """Re-queue retryable failures with exponential backoff; otherwise fail the job."""
    if error.get("retryable") and claim.attempt < claim.max_attempts:
        retry_in = float(retry_base_s * 2 ** (claim.attempt - 1))
        job.status = JobStatus.QUEUED.value
        job.error = {**error, "will_retry_in_s": retry_in}
        job.progress_message = f"Attempt {claim.attempt} failed; retrying"
        return retry_in
    finish(job, JobStatus.FAILED, error=error)
    await record(
        db,
        "schema.snapshot.capture",
        outcome=Outcome.FAILURE,
        org_id=org_id,
        actor_user_id=claim.created_by,
        resource_type="connection",
        resource_id=claim.connection_id,
        details={"job_id": str(job.id), "error": error.get("category")},
    )
    return None


async def run_snapshot_job(
    database: Database,
    vault: Vault,
    runtime: ConnectorRuntime,
    job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:
    claim = await _claim(database, vault, runtime, job_id, org_id)
    if claim is None:
        return JobOutcome()
    result = await _discover(database, runtime, claim, job_id, org_id)
    alert_for: str | None = None
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None:
            return JobOutcome()
        if result.snapshot is not None and not job.cancel_requested:
            await _succeed(db, job, claim, org_id, result.snapshot)
            if job.params.get("scheduled"):
                alert_for = (job.result or {}).get("snapshot_id")
        elif result.cancelled or job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
        else:
            assert result.error is not None
            retry_in = await _fail(
                db, job, claim, org_id, result.error, runtime.settings.snapshot_retry_base_s
            )
            return JobOutcome(retry_in=retry_in)
        unchanged = bool((job.result or {}).get("unchanged"))
    if alert_for is not None and not unchanged:
        try:
            await send_drift_alert(database, vault, runtime.settings, org_id, uuid.UUID(alert_for))
        except Exception:  # the snapshot stands; a failed alert is only logged
            log.exception("drift_alert_failed", job_id=str(job_id))
    return JobOutcome()
