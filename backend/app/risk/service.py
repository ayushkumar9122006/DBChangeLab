"""Gathers the stored evidence about one analysed change. No database is contacted."""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from dbchangelab_analysis.migrations import parse_sql_script
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.changes.analyzer import describe
from app.changes.models import ChangeAnalysis
from app.changes.statements import statement_hashes
from app.compatibility.models import CompatibilityReport
from app.contracts.models import ContractRun
from app.core.errors import NotFound
from app.experiments.models import Experiment
from app.risk.engine import Evidence, TableSize, assess
from app.risk.models import RiskAssessment
from app.risk.schemas import RiskRequest
from app.snapshots.models import SchemaObjectRecord
from app.workload.models import WorkloadCapture

MAX_RUNS = 20


def _used(kind: str, row: Any) -> dict[str, str]:
    return {"kind": kind, "id": str(row.id), "created_at": row.created_at.isoformat()}


async def _sizes(
    db: AsyncSession, analysis: ChangeAnalysis, operations: list[dict[str, Any]]
) -> dict[str, TableSize]:
    if analysis.snapshot_id is None:
        return {}
    records = (
        await db.scalars(
            select(SchemaObjectRecord).where(
                SchemaObjectRecord.snapshot_id == analysis.snapshot_id,
                SchemaObjectRecord.kind.in_(["table", "database"]),
            )
        )
    ).all()
    tables: dict[str, TableSize] = {}
    file_bytes = None
    for record in records:
        stats = record.statistics or {}
        file_bytes = stats.get("file_size_bytes", file_bytes)
        if record.kind != "table":
            continue
        total = stats.get("total_bytes")
        if total is None and stats.get("data_bytes") is not None:
            total = stats["data_bytes"] + (stats.get("index_bytes") or 0)
        path = record.key.partition(":")[2].split("/")
        tables[".".join(path)] = tables[path[-1]] = TableSize(total, stats.get("estimated_rows"))
    out: dict[str, TableSize] = {}
    for op in operations:
        label = op["table"]
        if not label:
            continue
        size = tables.get(label) or tables.get(label.split(".")[-1])
        unsized = size is None or size.bytes is None
        if unsized and analysis.engine == "sqlite" and file_bytes is not None:
            size = TableSize(file_bytes, size.rows if size else None, upper_bound=True)
        if size is not None:
            out[label] = size
    return out


def _same_change(analysis: ChangeAnalysis, change: str) -> bool:
    """The exact text, or the same statements. A repository file only matches byte for byte."""
    if hashlib.sha256(change.encode()).hexdigest() == analysis.content_sha256:
        return True
    wanted = analysis.result.get("statement_hashes")
    return wanted is not None and statement_hashes(change, analysis.engine) == wanted


def _measured(steps: list[dict[str, Any]], operations: list[dict[str, Any]]) -> dict[int, float]:
    """Step durations by operation. A statement with several operations is not split up."""
    waiting = list(operations)
    found: dict[int, float] = {}
    for step in steps:
        names = [describe(op) for op in parse_sql_script(step["statement"]).operations]
        matched = []
        for name in names:
            op = next((o for o in waiting if o["description"] == name), None)
            if op is not None:
                waiting.remove(op)
                matched.append(op)
        if len(names) == 1 and matched and not step["error"] and step["duration_ms"] is not None:
            found[matched[0]["index"]] = step["duration_ms"]
    return found


async def _experiments(db: AsyncSession, analysis: ChangeAnalysis, evidence: Evidence) -> None:
    """Only runs of exactly the analysed statements on this connection count."""
    rows = (
        await db.scalars(
            select(Experiment)
            .where(
                Experiment.connection_id == analysis.connection_id,
                Experiment.status == "completed",
            )
            .order_by(Experiment.id.desc())
            .limit(MAX_RUNS * 5)
        )
    ).all()
    for row in rows:
        if row.result is None or not _same_change(analysis, row.spec["change"]):
            continue
        if row.kind == "rehearsal":
            evidence.rehearsals.append(row.result["outcome"])
            evidence.used.append(_used("rehearsal", row))
        elif evidence.experiment is None:
            result = row.result
            before, after = result["size_before_bytes"], result["size_after_bytes"]
            delta = after - before if before is not None and after is not None else None
            evidence.experiment = {"outcome": result["outcome"], "size_delta": delta}
            evidence.used.append(_used("experiment", row))
            evidence.measured = _measured(result["steps"], evidence.analysis["operations"])


async def _workload(db: AsyncSession, analysis: ChangeAnalysis, evidence: Evidence) -> None:
    row = await db.scalar(
        select(WorkloadCapture)
        .where(WorkloadCapture.connection_id == analysis.connection_id)
        .order_by(WorkloadCapture.id.desc())
        .limit(1)
    )
    if row is None:
        return
    seconds = None
    if row.stats_since:
        try:
            since = datetime.fromisoformat(row.stats_since)
            seconds = max((row.created_at - since).total_seconds(), 1.0)
        except (ValueError, TypeError):
            seconds = None
    evidence.workload = {"queries": row.data.get("queries", []), "seconds": seconds}
    evidence.used.append(_used("workload_capture", row))


async def gather(db: AsyncSession, analysis: ChangeAnalysis) -> Evidence:
    result = analysis.result
    evidence = Evidence(
        analysis={
            "operations": result["operations"], "findings": result["findings"],
            "checks": result["checks"], "risk_level": analysis.risk_level,
        }
    )  # fmt: skip
    evidence.used.append(_used("change_analysis", analysis))
    evidence.sizes = await _sizes(db, analysis, result["operations"])
    await _workload(db, analysis, evidence)

    report = await db.scalar(
        select(CompatibilityReport)
        .where(
            CompatibilityReport.connection_id == analysis.connection_id,
            CompatibilityReport.content_sha256 == analysis.content_sha256,
        )
        .order_by(CompatibilityReport.id.desc())
        .limit(1)
    )
    if report is not None:
        evidence.compatibility = {
            "recommended": report.recommended, "issue_count": report.issue_count,
            "breaks": any(i["severity"] == "breaks" for i in report.result.get("issues", [])),
        }  # fmt: skip
        evidence.used.append(_used("compatibility_report", report))
    run = await db.scalar(
        select(ContractRun)
        .where(ContractRun.connection_id == analysis.connection_id)
        .order_by(ContractRun.id.desc())
        .limit(1)
    )
    if run is not None:
        evidence.contracts = {"verdict": run.verdict}
        evidence.used.append(_used("contract_run", run))
    await _experiments(db, analysis, evidence)
    return evidence


async def create(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    request: RiskRequest,
) -> RiskAssessment:
    analysis = await db.scalar(
        select(ChangeAnalysis).where(
            ChangeAnalysis.id == request.analysis_id,
            ChangeAnalysis.org_id == org_id,
            ChangeAnalysis.project_id == project_id,
        )
    )
    if analysis is None:
        raise NotFound("Change analysis not found.")
    outcome = assess(
        await gather(db, analysis), engine=analysis.engine,
        required=list(request.required_evidence), max_blocking_s=request.max_write_blocking_s,
    )  # fmt: skip
    outcome["required_evidence"] = list(request.required_evidence)
    outcome["max_write_blocking_s"] = request.max_write_blocking_s
    row = RiskAssessment(
        org_id=org_id, project_id=project_id, connection_id=analysis.connection_id,
        analysis_id=analysis.id, verdict=outcome.pop("verdict"), risk=outcome.pop("risk"),
        confidence=outcome.pop("confidence"), result=outcome, created_by=created_by,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return row
