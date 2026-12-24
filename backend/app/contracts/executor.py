"""Runs contracts in the worker.

The external database is only contacted while no internal-database transaction is open.
Cancellation and the time limit are checked between contracts; a contract that did not run
is recorded as an error, never left out.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.contracts import CheckResult, Rule
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.redaction import redact_text
from pydantic import TypeAdapter
from sqlalchemy import select

from app.audit.service import Outcome, record
from app.connections import service as connections
from app.connections.models import DatabaseConnection
from app.connections.runner import ConnectorRuntime
from app.contracts import service
from app.contracts.evaluate import counts, verdict
from app.contracts.models import ContractRun
from app.core.db import Database, set_tenant_context
from app.core.errors import AppError
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobStatus
from app.jobs.service import finish, utcnow
from app.observability.logging import get_logger
from app.snapshots.executor import JobOutcome
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot
from app.vault.service import Vault

RULE: TypeAdapter[Any] = TypeAdapter(Rule)
SAMPLE_LIMIT = 5
log = get_logger(__name__)


@dataclass
class _Claim:
    adapter: Adapter
    config: ConnectionConfig
    project_id: uuid.UUID
    connection_id: uuid.UUID
    created_by: uuid.UUID | None
    label: str
    samples: bool
    items: list[dict[str, Any]]  # the definitions to run, with their identifying columns


@dataclass
class _Shared:
    done: int = 0
    cancel: bool = False
    engine: str = ""
    server_version: str = ""
    results: list[dict[str, Any]] = field(default_factory=list)


async def _primary_keys(db: Any, connection_id: uuid.UUID) -> dict[str, list[str]]:
    """Primary-key columns by ``schema.table`` and ``table``, from the latest snapshot."""
    snapshot_id = await db.scalar(
        select(SchemaSnapshot.id)
        .where(SchemaSnapshot.connection_id == connection_id)
        .order_by(SchemaSnapshot.version.desc())
        .limit(1)
    )
    if snapshot_id is None:
        return {}
    rows = await db.scalars(
        select(SchemaObjectRecord).where(
            SchemaObjectRecord.snapshot_id == snapshot_id,
            SchemaObjectRecord.kind == "primary_key",
        )
    )
    found: dict[str, list[str]] = {}
    for row in rows:
        columns = [str(c) for c in row.definition.get("columns") or []]
        path = list(row.path)
        if len(path) >= 2:
            found[path[-2]] = columns
        if len(path) >= 3:
            found[f"{path[-3]}.{path[-2]}"] = columns
    return found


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
        job.progress_message = "Connecting"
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
            wanted = set(job.params.get("contract_ids") or [])
            keys = await _primary_keys(db, conn.id)
            items = [
                {
                    "contract_id": str(c.id), "name": c.name, "version": v.version,
                    "severity": v.severity, "table": c.table_name, "rule": v.rule,
                    "identify": keys.get(c.table_name) or ["id"],
                }
                for c, v in await service.current_versions(db, org_id, job.project_id)
                if not wanted or str(c.id) in wanted
            ]  # fmt: skip
        except AppError as exc:
            finish(job, JobStatus.FAILED, error={"category": "configuration_error",
                                                  "message": exc.detail})  # fmt: skip
            return None
        return _Claim(
            adapter, config, job.project_id, conn.id, job.created_by,
            job.params.get("label", ""), job.params.get("samples", True), items,
        )  # fmt: skip


def _result(item: dict[str, Any], check: CheckResult) -> dict[str, Any]:
    definition = {k: v for k, v in item.items() if k != "identify"}
    return {**definition, **check.model_dump(mode="json")}


def _execute(claim: _Claim, runtime: ConnectorRuntime, shared: _Shared, deadline: float) -> None:
    with claim.adapter.open(claim.config, context=runtime.context) as session:
        info = session.server_info()
        shared.engine, shared.server_version = info.engine, info.version
        check = getattr(session, "check_contract", None)
        for item in claim.items:
            if shared.cancel:
                return
            if check is None:
                outcome = CheckResult(outcome="error", error="This engine cannot run contracts.")
            elif time.monotonic() > deadline:
                outcome = CheckResult(outcome="error", error="Not run: the time limit was reached.")
            else:
                outcome = check(
                    item["table"],
                    RULE.validate_python(item["rule"]),
                    sample_limit=SAMPLE_LIMIT if claim.samples else 0,
                    identify=item["identify"],
                )
            shared.results.append(_result(item, outcome))
            shared.done += 1


async def _beat(
    database: Database, job_id: uuid.UUID, org_id: uuid.UUID, shared: _Shared, total: int
) -> None:
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=org_id)
        job = await db.get(BackgroundJob, job_id)
        if job is None:
            shared.cancel = True
            return
        job.heartbeat_at = utcnow()
        job.progress = round(min(shared.done / max(total, 1), 0.99), 4)
        job.progress_message = f"{shared.done} of {total} contracts"
        shared.cancel = shared.cancel or job.cancel_requested


async def run_contract_job(
    database: Database, vault: Vault, runtime: ConnectorRuntime, job_id: uuid.UUID,
    org_id: uuid.UUID,
) -> JobOutcome:  # fmt: skip
    claim = await _claim(database, vault, runtime, job_id, org_id)
    if claim is None:
        return JobOutcome()
    shared = _Shared()
    deadline = time.monotonic() + runtime.settings.contract_run_timeout_s
    future = runtime.run(lambda: _execute(claim, runtime, shared, deadline))
    error: dict[str, Any] | None = None
    while not (await asyncio.wait({future}, timeout=runtime.settings.job_heartbeat_interval_s))[0]:
        await _beat(database, job_id, org_id, shared, len(claim.items))
    try:
        future.result()
    except AdapterError as exc:
        message = redact_text(exc.message, claim.config.secret_values())
        error = {"category": exc.category, "message": message}
    except Exception as exc:
        log.exception("contract_job_internal_error", job_id=str(job_id))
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
        elif error is not None:
            finish(job, JobStatus.FAILED, error=error)
            await record(
                db, "contract.run", outcome=Outcome.FAILURE, org_id=org_id,
                actor_user_id=claim.created_by, resource_type="connection",
                resource_id=claim.connection_id, details={"error": error["category"]},
            )  # fmt: skip
        else:
            run = ContractRun(
                org_id=org_id, project_id=claim.project_id, connection_id=claim.connection_id,
                job_id=job_id, label=claim.label, engine=shared.engine,
                server_version=shared.server_version[:128], verdict=verdict(shared.results),
                counts=counts(shared.results), results=shared.results,
                created_by=claim.created_by,
            )  # fmt: skip
            db.add(run)
            await db.flush()
            finish(job, JobStatus.SUCCEEDED, result={"run_id": str(run.id), "verdict": run.verdict})
            await record(
                db, "contract.run", org_id=org_id, actor_user_id=claim.created_by,
                resource_type="contract_run", resource_id=run.id,
                details={"connection_id": str(claim.connection_id), "verdict": run.verdict},
            )  # fmt: skip
    return JobOutcome()
