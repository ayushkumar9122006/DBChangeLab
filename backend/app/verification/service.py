"""Pins the baseline of an approved change and compares later captures with it."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from dbchangelab_analysis.migrations import MigrationOperation
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.changes.models import ChangeAnalysis
from app.changes.schema import Schema
from app.contracts.models import ContractRun
from app.core.errors import Conflict, InvalidInput, NotFound
from app.graph import service as graphs
from app.jobs.service import utcnow
from app.risk.models import RiskAssessment
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot
from app.snapshots.service import diff_snapshots
from app.verification import engine
from app.verification.models import Verification
from app.verification.schemas import VerificationRequest, VerifyRequest
from app.workload.models import WorkloadCapture

MAX_RUNS = 20
MAX_DIFF = 500
NOT_CHECKED = [
    "error rates, unless you report them", "locks and resource use during the deployment",
    "data beyond what the contracts test",
]  # fmt: skip
CAPTURES: dict[str, Any] = {
    "snapshot": SchemaSnapshot, "workload": WorkloadCapture, "contracts": ContractRun,
}  # fmt: skip


async def _latest(
    db: AsyncSession, model: Any, connection_id: uuid.UUID, after: datetime | None = None
) -> Any:
    stmt = select(model).where(model.connection_id == connection_id)
    if after is not None:
        stmt = stmt.where(model.created_at > after)
    return await db.scalar(stmt.order_by(model.id.desc()).limit(1))


def _ref(row: Any) -> dict[str, str]:
    return {"id": str(row.id), "created_at": row.created_at.isoformat()}


async def create(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    request: VerificationRequest,
) -> Verification:
    if not request.approved:
        raise InvalidInput("Verification starts with your approval of the change.")
    assessment = await db.scalar(
        select(RiskAssessment).where(
            RiskAssessment.id == request.assessment_id,
            RiskAssessment.org_id == org_id,
            RiskAssessment.project_id == project_id,
        )
    )
    if assessment is None:
        raise NotFound("Risk assessment not found.")
    if assessment.verdict == "block" and not request.override_block:
        raise Conflict("The assessment blocks this change. Approving it needs an override.")
    baseline = {}
    for name, model in CAPTURES.items():
        row = await _latest(db, model, assessment.connection_id)
        baseline[name] = _ref(row) if row else None
    if baseline["snapshot"] is None:
        raise InvalidInput("Take a schema snapshot before the deployment; it is the baseline.")
    row = Verification(
        org_id=org_id, project_id=project_id, connection_id=assessment.connection_id,
        assessment_id=assessment.id, label=request.label, outcome=None, baseline=baseline,
        runs=[], created_by=created_by,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return row


async def _schema_checks(
    db: AsyncSession,
    analysis: ChangeAnalysis,
    before: SchemaSnapshot,
    after: SchemaSnapshot,
) -> dict[str, Any]:
    stored = analysis.result.get("source_operations")
    operations = [MigrationOperation.model_validate(o) for o in stored or []]
    records = (
        await db.scalars(
            select(SchemaObjectRecord).where(SchemaObjectRecord.snapshot_id == after.id)
        )
    ).all()
    loaded = await graphs.load_snapshot(db, after.id)
    schema = Schema(analysis.engine, loaded.objects, {r.key: r.statistics or {} for r in records})
    diff = await diff_snapshots(db, before, after, max_changes=MAX_DIFF)
    changes = [c.model_dump(mode="json") for c in diff.changes]
    return {
        "operations": engine.applied(operations, schema),
        "operations_checked": stored is not None,
        "unexpected_changes": engine.unexpected(operations, changes) if stored is not None else [],
        "snapshot_complete": diff.comparable and not diff.truncated,
    }


async def verify(db: AsyncSession, row: Verification, request: VerifyRequest) -> Verification:
    baseline = row.baseline
    taken = [datetime.fromisoformat(c["created_at"]) for c in baseline.values() if c]
    if request.deployed_at <= max(taken):
        raise InvalidInput(
            "The deployment time is before the baseline was captured, so there is nothing to "
            "compare against."
        )
    if request.deployed_at > utcnow():
        raise InvalidInput("The deployment time is in the future.")
    if len(row.runs) >= MAX_RUNS:
        raise Conflict(f"A verification holds at most {MAX_RUNS} runs.")
    later = {
        name: await _latest(db, model, row.connection_id, request.deployed_at)
        for name, model in CAPTURES.items()
    }
    if later["snapshot"] is None:
        raise InvalidInput("Take a schema snapshot after the deployment, then verify.")
    assessment = await db.get(RiskAssessment, row.assessment_id)
    analysis = await db.get(ChangeAnalysis, assessment.analysis_id) if assessment else None
    before = await db.get(SchemaSnapshot, uuid.UUID(baseline["snapshot"]["id"]))
    if assessment is None or analysis is None or before is None:
        raise Conflict("The baseline or the analysed change no longer exists.")

    async def earlier(name: str) -> Any:
        ref = baseline[name]
        return await db.get(CAPTURES[name], uuid.UUID(ref["id"])) if ref else None

    workload_before, contracts_before = await earlier("workload"), await earlier("contracts")
    stats = None
    if workload_before is not None and later["workload"] is not None:
        stats = engine.queries(
            {**workload_before.data, "stats_since": workload_before.stats_since},
            {**later["workload"].data, "stats_since": later["workload"].stats_since},
        )
    checked = None
    if contracts_before is not None and later["contracts"] is not None:
        checked = engine.contracts(contracts_before.results, later["contracts"].results)
    run = {
        **await _schema_checks(db, analysis, before, later["snapshot"]),
        "queries": stats,
        "contracts": checked,
        "error_rate": engine.error_rate(
            request.error_rate_before_pct, request.error_rate_after_pct
        ),
        "prediction": engine.prediction(
            {**assessment.result, "verdict": assessment.verdict}, request.actual_duration_s
        ),
    }
    result, reasons = engine.outcome(run)
    run |= {
        "outcome": result,
        "reasons": reasons,
        "verified_at": utcnow().isoformat(),
        "deployed_at": request.deployed_at.isoformat(),
        "evidence": {name: _ref(found) for name, found in later.items() if found},
        "not_checked": NOT_CHECKED,
    }
    row.runs = [*row.runs, run]
    row.outcome = result
    await db.flush()
    return row
