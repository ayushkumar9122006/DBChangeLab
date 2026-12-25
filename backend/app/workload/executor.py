"""Reads the engine's statistics in the worker. Nothing is written to the database."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import AdapterError, UnsupportedOperation
from dbchangelab_connectors.sdk.redaction import redact_text
from dbchangelab_connectors.sdk.workload import WorkloadData
from sqlalchemy import delete, select

from app.audit.service import Outcome, record
from app.connections import service as connections
from app.connections.models import DatabaseConnection
from app.connections.runner import ConnectorRuntime
from app.core.db import Database, set_tenant_context
from app.core.errors import AppError
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobStatus
from app.jobs.service import finish, utcnow
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome
from app.vault.service import Vault
from app.workload.models import WorkloadCapture
from app.workload.service import KEEP

log = get_logger(__name__)


@dataclass
class _Claim:
    adapter: Adapter
    config: ConnectionConfig
    project_id: uuid.UUID
    connection_id: uuid.UUID
    created_by: uuid.UUID | None
    label: str


async def _claim(
    database: Database, vault: Vault, runtime: ConnectorRuntime, job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> _Claim | None:  # fmt: skip
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None or job.status in FINAL_STATUSES:
            return None
        if job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
            return None
        now = utcnow()
        if (
            job.status == JobStatus.RUNNING.value
            and job.heartbeat_at is not None
            and (now - job.heartbeat_at).total_seconds() < runtime.settings.job_stale_after_s
        ):
            return None
        job.status = JobStatus.RUNNING.value
        job.attempts += 1
        job.started_at = job.started_at or now
        job.heartbeat_at = now
        job.progress_message = "Reading statistics"
        try:
            conn = await db.scalar(
                select(DatabaseConnection).where(
                    DatabaseConnection.id == job.resource_id, DatabaseConnection.org_id == org_id
                )
            )
            if conn is None or job.project_id is None:
                raise AppError("The connection no longer exists.")
            adapter = connections.resolve_adapter(runtime, conn.adapter_id)
            secrets = await connections.load_secrets(db, vault, conn)
            config = connections.build_config(adapter, conn.config, dict(secrets))
        except AppError as exc:
            finish(job, JobStatus.FAILED, error={"category": "configuration_error",
                                                  "message": exc.detail})  # fmt: skip
            return None
        return _Claim(
            adapter, config, job.project_id, conn.id, job.created_by, job.params.get("label", "")
        )


def _collect(claim: _Claim, runtime: ConnectorRuntime) -> tuple[str, str, WorkloadData]:
    with claim.adapter.open(claim.config, context=runtime.context) as session:
        info = session.server_info()
        collect = getattr(session, "collect_workload", None)
        if collect is None:
            raise UnsupportedOperation("This engine does not provide workload statistics.")
        return info.engine, info.version, collect()


async def run_workload_job(
    database: Database, vault: Vault, runtime: ConnectorRuntime, job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:  # fmt: skip
    claim = await _claim(database, vault, runtime, job_id, org_id)
    if claim is None:
        return JobOutcome()
    future = runtime.run(lambda: _collect(claim, runtime))
    while not (await asyncio.wait({future}, timeout=runtime.settings.job_heartbeat_interval_s))[0]:
        async with database.sessionmaker() as db, db.begin():
            await set_tenant_context(db, org_id=org_id)
            job = await db.get(BackgroundJob, job_id)
            if job is not None:
                job.heartbeat_at = utcnow()
    found: tuple[str, str, WorkloadData] | None = None
    error: dict[str, Any] | None = None
    try:
        found = future.result()
    except AdapterError as exc:
        message = redact_text(exc.message, claim.config.secret_values())
        error = {"category": exc.category, "message": message}
    except Exception as exc:
        log.exception("workload_job_internal_error", job_id=str(job_id))
        error = {"category": "adapter_internal_error", "message": type(exc).__name__}

    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        if job is None:
            return JobOutcome()
        if job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
        elif found is None:
            error = error or {"category": "adapter_internal_error", "message": "No result."}
            finish(job, JobStatus.FAILED, error=error)
            await record(
                db, "workload.capture", outcome=Outcome.FAILURE, org_id=org_id,
                actor_user_id=claim.created_by, resource_type="connection",
                resource_id=claim.connection_id, details={"error": error["category"]},
            )  # fmt: skip
        else:
            engine, version, data = found
            capture = WorkloadCapture(
                org_id=org_id, project_id=claim.project_id, connection_id=claim.connection_id,
                job_id=job_id, label=claim.label, engine=engine, server_version=version[:128],
                stats_since=data.stats_since, query_count=len(data.queries),
                data=data.model_dump(mode="json", exclude={"stats_since"}),
                created_by=claim.created_by,
            )  # fmt: skip
            db.add(capture)
            await db.flush()
            old = (
                select(WorkloadCapture.id)
                .where(WorkloadCapture.connection_id == claim.connection_id)
                .order_by(WorkloadCapture.id.desc())
                .offset(KEEP)
            )
            await db.execute(delete(WorkloadCapture).where(WorkloadCapture.id.in_(old)))
            finish(job, JobStatus.SUCCEEDED, result={"capture_id": str(capture.id)})
            await record(
                db, "workload.capture", org_id=org_id, actor_user_id=claim.created_by,
                resource_type="workload_capture", resource_id=capture.id,
                details={"connection_id": str(claim.connection_id)},
            )  # fmt: skip
    return JobOutcome()
