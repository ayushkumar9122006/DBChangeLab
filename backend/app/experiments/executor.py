"""Runs an experiment in the worker. The connector creates and deletes the disposable copy."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.experiment import (
    ExperimentCancelled,
    ExperimentRefused,
    ExperimentResult,
    ExperimentSpec,
)
from dbchangelab_connectors.sdk.redaction import redact_text
from dbchangelab_connectors.sdk.rehearsal import (
    RehearsalContract,
    RehearsalResult,
    RehearsalSpec,
)
from sqlalchemy import select, update

from app.audit.service import Outcome, record
from app.connections import service as connections
from app.connections.models import DatabaseConnection
from app.connections.runner import ConnectorRuntime
from app.contracts import service as contracts
from app.core.db import Database, set_tenant_context
from app.core.errors import AppError
from app.experiments.models import Experiment
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobStatus
from app.jobs.service import finish, utcnow
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome
from app.vault.service import Vault

log = get_logger(__name__)


@dataclass
class _Claim:
    adapter: Adapter
    config: ConnectionConfig
    experiment_id: uuid.UUID
    connection_id: uuid.UUID
    created_by: uuid.UUID | None
    spec: ExperimentSpec | RehearsalSpec
    contracts: list[RehearsalContract]  # rehearsals check them on the copies
    sandbox_name: str
    leftovers: list[str]  # copies of earlier experiments that may still exist


@dataclass
class _Shared:
    stage: str = "Starting"
    progress: float = 0.0
    cancel: bool = False
    result: ExperimentResult | RehearsalResult | None = None
    removed: list[str] = field(default_factory=list)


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
        row = await db.scalar(select(Experiment).where(Experiment.job_id == job_id))
        if job.cancel_requested:
            finish(
                job, JobStatus.CANCELLED, error={"category": "cancelled", "message": "Cancelled."}
            )
            if row is not None:
                row.status, row.cleaned, row.finished_at = "cancelled", True, utcnow()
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
        try:
            conn = await db.scalar(
                select(DatabaseConnection).where(
                    DatabaseConnection.id == job.resource_id, DatabaseConnection.org_id == org_id
                )
            )
            if conn is None or row is None:
                raise AppError("The connection or experiment no longer exists.")
            adapter = connections.resolve_adapter(runtime, conn.adapter_id)
            secrets = await connections.load_secrets(db, vault, conn)
            config = connections.build_config(adapter, conn.config, dict(secrets))
        except AppError as exc:
            finish(job, JobStatus.FAILED, error={"category": "configuration_error",
                                                  "message": exc.detail})  # fmt: skip
            if row is not None:  # nothing was created
                row.status, row.error, row.cleaned = "failed", exc.detail[:600], True
                row.finished_at = utcnow()
            return None
        leftovers = list(
            await db.scalars(
                select(Experiment.sandbox_name).where(
                    Experiment.connection_id == conn.id,
                    Experiment.id != row.id,
                    Experiment.cleaned.is_(False),
                )
            )
        )
        spec: ExperimentSpec | RehearsalSpec
        checks: list[RehearsalContract] = []
        if row.kind == "rehearsal":
            spec = RehearsalSpec.model_validate(row.spec)
            checks = [
                RehearsalContract(name=c.name, severity=v.severity, table=c.table_name, rule=v.rule)
                for c, v in await contracts.current_versions(db, org_id, row.project_id)
            ]
        else:
            spec = ExperimentSpec.model_validate(row.spec)
        return _Claim(
            adapter, config, row.id, conn.id, job.created_by, spec, checks,
            row.sandbox_name, leftovers,
        )  # fmt: skip


def _execute(claim: _Claim, runtime: ConnectorRuntime, shared: _Shared, timeout_s: int) -> None:
    deadline = utcnow().timestamp() + timeout_s

    def monitor(stage: str, progress: float) -> None:
        shared.stage, shared.progress = stage, progress
        if shared.cancel:
            raise ExperimentCancelled("Cancelled.")
        if utcnow().timestamp() > deadline:
            raise ExperimentCancelled("The experiment time limit was reached.")

    max_bytes = runtime.settings.experiment_max_source_mb * 2**20
    if isinstance(claim.spec, RehearsalSpec):
        shared.result, shared.removed = claim.adapter.run_rehearsal(
            claim.config, runtime.context, claim.spec, claim.contracts, monitor,
            sandbox_name=claim.sandbox_name, leftovers=claim.leftovers, max_bytes=max_bytes,
        )  # fmt: skip
    else:
        shared.result, shared.removed = claim.adapter.run_experiment(
            claim.config, runtime.context, claim.spec, monitor,
            sandbox_name=claim.sandbox_name, leftovers=claim.leftovers, max_bytes=max_bytes,
        )  # fmt: skip


async def _beat(database: Database, job_id: uuid.UUID, org_id: uuid.UUID, shared: _Shared) -> None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.get(BackgroundJob, job_id)
        if job is None:
            shared.cancel = True
            return
        job.heartbeat_at = utcnow()
        job.progress = round(shared.progress, 4)
        job.progress_message = shared.stage
        shared.cancel = shared.cancel or job.cancel_requested


async def run_experiment_job(
    database: Database, vault: Vault, runtime: ConnectorRuntime, job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:  # fmt: skip
    claim = await _claim(database, vault, runtime, job_id, org_id)
    if claim is None:
        return JobOutcome()
    shared = _Shared()
    timeout = runtime.settings.experiment_timeout_s
    future = runtime.run(lambda: _execute(claim, runtime, shared, timeout))
    while not (await asyncio.wait({future}, timeout=runtime.settings.job_heartbeat_interval_s))[0]:
        await _beat(database, job_id, org_id, shared)
    status, error, category = "completed", None, None
    try:
        future.result()
    except ExperimentRefused as exc:
        status, error, category = "refused", exc.message, exc.category
    except ExperimentCancelled as exc:
        status, error, category = "cancelled", exc.message, exc.category
    except AdapterError as exc:
        status, category = "failed", exc.category
        error = redact_text(exc.message, claim.config.secret_values())
    except Exception as exc:
        log.exception("experiment_job_internal_error", job_id=str(job_id))
        status, error, category = "failed", type(exc).__name__, "adapter_internal_error"

    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.scalar(
            select(BackgroundJob).where(BackgroundJob.id == job_id).with_for_update()
        )
        row = await db.get(Experiment, claim.experiment_id)
        if job is None or row is None:
            return JobOutcome()
        row.status = status
        row.error = error[:600] if error else None
        row.finished_at = utcnow()
        row.result = shared.result.model_dump(mode="json") if shared.result else None
        # A refusal happens before anything is created. After any other interruption the
        # copy was deleted if the server allowed it; the next experiment checks again.
        row.cleaned = shared.result.cleaned if shared.result else status == "refused"
        if shared.removed:
            await db.execute(
                update(Experiment)
                .where(Experiment.sandbox_name.in_(shared.removed), Experiment.id != row.id)
                .values(cleaned=True)
            )
        if status == "completed":
            finish(job, JobStatus.SUCCEEDED, result={"experiment_id": str(row.id)})
        else:
            job_status = JobStatus.CANCELLED if status == "cancelled" else JobStatus.FAILED
            finish(job, job_status, error={"category": category, "message": row.error})
        await record(
            db, f"{row.kind}.run",
            outcome=Outcome.SUCCESS if status == "completed" else Outcome.FAILURE,
            org_id=org_id, actor_user_id=claim.created_by, resource_type="experiment",
            resource_id=row.id,
            details={"connection_id": str(claim.connection_id), "status": status},
        )  # fmt: skip
    return JobOutcome()
