"""Collects the stored evidence about one change into a passport document."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any

from dbchangelab_connectors.sdk.redaction import redact_text
from dbchangelab_connectors.sdk.registry import AdapterRegistry
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import __version__
from app.auth.models import User
from app.changes.models import ChangeAnalysis
from app.compatibility.models import CompatibilityReport
from app.connections.models import DatabaseConnection
from app.contracts.models import ContractRun
from app.core.errors import NotFound
from app.experiments.models import Experiment
from app.graph.models import DependencyGraph
from app.risk.models import RiskAssessment
from app.snapshots.models import SchemaSnapshot
from app.source.models import SourceRepository, SourceScan
from app.verification.models import Verification
from app.workload.models import WorkloadCapture

SCHEMA_VERSION = "1.0"
MAX_VERIFICATIONS = 20


def canonical(document: dict[str, Any]) -> bytes:
    """The bytes the passport's hash is taken over."""
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def redact(value: Any, secrets: list[str]) -> Any:
    if isinstance(value, str):
        return redact_text(value, secrets)
    if isinstance(value, dict):
        return {k: redact(v, secrets) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    return value


def missing(reason: str) -> dict[str, str]:
    return {"status": "not_available", "reason": reason}


def _at(row: Any) -> str:
    return str(row.created_at.isoformat())


async def _evidence(
    db: AsyncSession, assessment: RiskAssessment | None, kind: str, model: Any
) -> list[Any]:
    """The rows of one kind that the assessment says it used."""
    if assessment is None:
        return []
    ids = [uuid.UUID(e["id"]) for e in assessment.result["evidence"] if e["kind"] == kind]
    if not ids:
        return []
    return list(await db.scalars(select(model).where(model.id.in_(ids)).order_by(model.id)))


async def _applications(db: AsyncSession, scan_ids: set[uuid.UUID]) -> list[dict[str, Any]]:
    if not scan_ids:
        return []
    rows = await db.execute(
        select(SourceScan, SourceRepository.full_name)
        .join(SourceRepository, SourceRepository.id == SourceScan.repository_id)
        .where(SourceScan.id.in_(scan_ids))
        .order_by(SourceRepository.full_name, SourceScan.id)
    )
    return [
        {"repository": name, "ref": scan.ref, "commit": scan.commit_sha,
         "archive_sha256": scan.archive_sha256, "scan_complete": scan.complete,
         "analyzer_version": scan.analyzer_version}
        for scan, name in rows.all()
    ]  # fmt: skip


async def _people(db: AsyncSession, ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    rows = await db.execute(select(User.id, User.display_name).where(User.id.in_(ids)))
    return {row.id: row.display_name for row in rows}


async def _verifications(db: AsyncSession, analysis: ChangeAnalysis) -> list[Verification]:
    return list(
        await db.scalars(
            select(Verification)
            .join(RiskAssessment, RiskAssessment.id == Verification.assessment_id)
            .where(RiskAssessment.analysis_id == analysis.id)
            .order_by(Verification.id.desc())
            .limit(MAX_VERIFICATIONS)
        )
    )


def _capabilities(registry: AdapterRegistry, adapter_id: str) -> dict[str, Any]:
    adapter = registry.available(adapter_id)
    if adapter is None:
        return missing("The connector is not installed here.")
    declared = adapter.declared_capabilities.capabilities
    return {
        "adapter": adapter_id,
        "declared": {key: str(status.level.value) for key, status in sorted(declared.items())},
    }


def _schema(snapshot: SchemaSnapshot | None) -> dict[str, Any]:
    if snapshot is None:
        return missing("The analysis had no schema snapshot.")
    return {
        "snapshot_id": str(snapshot.id), "version": snapshot.version,
        "fingerprint": snapshot.fingerprint, "algorithm": snapshot.fingerprint_algorithm,
        "complete": snapshot.complete, "captured_at": _at(snapshot),
    }  # fmt: skip


def _workload(captures: list[WorkloadCapture]) -> dict[str, Any]:
    if not captures:
        return missing("No workload capture was used.")
    capture = captures[0]
    return {
        "capture_id": str(capture.id), "captured_at": _at(capture),
        "fingerprint": hashlib.sha256(canonical(capture.data)).hexdigest(),
        "query_count": capture.query_count, "statistics_since": capture.stats_since,
    }  # fmt: skip


def _graph(graph: DependencyGraph | None) -> dict[str, Any]:
    if graph is None:
        return missing("No dependency graph was used.")
    return {
        "graph_id": str(graph.id), "version": graph.version, "builder": graph.builder_version,
        "nodes": graph.node_count, "edges": graph.edge_count, "built_at": _at(graph),
    }  # fmt: skip


def _compatibility(reports: list[CompatibilityReport]) -> dict[str, Any]:
    if not reports:
        return missing("No compatibility report was used.")
    report = reports[0]
    return {
        "report_id": str(report.id), "created_at": _at(report),
        "recommended_rollout": report.recommended, "issue_count": report.issue_count,
        "scenarios": report.result.get("scenarios", []), "issues": report.result.get("issues", []),
    }  # fmt: skip


def _contracts(runs: list[ContractRun]) -> dict[str, Any]:
    if not runs:
        return missing("No data contract run was used.")
    run = runs[0]
    keep = ("name", "version", "severity", "table", "rule", "outcome", "violations")
    return {
        "run_id": str(run.id), "created_at": _at(run), "verdict": run.verdict,
        # Sampled rows are database content and stay in DBChangeLab.
        "results": [{k: r.get(k) for k in keep} for r in run.results],
    }  # fmt: skip


def _runs(rows: list[Experiment], kind: str) -> list[dict[str, Any]] | dict[str, str]:
    found = [
        {"id": str(r.id), "created_at": _at(r), **r.spec, "result": r.result}
        for r in rows
        if r.kind == kind
    ]
    return found or missing(f"No {kind} of exactly this change was used.")


def _approval(
    verifications: list[Verification], people: dict[uuid.UUID, str]
) -> list[dict[str, Any]] | dict[str, str]:
    return [
        {"verification_id": str(v.id), "label": v.label, "approved_at": _at(v),
         "approved_by": people.get(v.created_by) if v.created_by else None,
         "assessment_id": str(v.assessment_id)}
        for v in verifications
    ] or missing("No approval is recorded.")  # fmt: skip


async def build(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    analysis_id: uuid.UUID,
    registry: AdapterRegistry,
) -> tuple[ChangeAnalysis, DatabaseConnection, dict[str, Any]]:
    """The document before redaction and without its identifier."""
    analysis = await db.scalar(
        select(ChangeAnalysis).where(
            ChangeAnalysis.id == analysis_id,
            ChangeAnalysis.org_id == org_id,
            ChangeAnalysis.project_id == project_id,
        )
    )
    if analysis is None:
        raise NotFound("Change analysis not found.")
    connection = await db.get(DatabaseConnection, analysis.connection_id)
    if connection is None:
        raise NotFound("Connection not found.")
    # The evidence is what the latest assessment of this change was built from.
    assessment = await db.scalar(
        select(RiskAssessment)
        .where(RiskAssessment.analysis_id == analysis.id)
        .order_by(RiskAssessment.id.desc())
        .limit(1)
    )
    snapshot = await db.get(SchemaSnapshot, analysis.snapshot_id) if analysis.snapshot_id else None
    graph = await db.get(DependencyGraph, analysis.graph_id) if analysis.graph_id else None
    reports = await _evidence(db, assessment, "compatibility_report", CompatibilityReport)
    scan_ids = {analysis.scan_id} if analysis.scan_id else set()
    for report in reports:
        for app in report.result.get("applications", []):
            scan_ids |= {uuid.UUID(app[v]["scan_id"]) for v in ("old", "new") if app.get(v)}
    experiments = [
        *await _evidence(db, assessment, "experiment", Experiment),
        *await _evidence(db, assessment, "rehearsal", Experiment),
    ]
    verifications = await _verifications(db, analysis)
    people = await _people(db, {v.created_by for v in verifications if v.created_by})
    result = analysis.result
    risk: dict[str, Any] = missing("The change has no risk assessment.")
    if assessment is not None:
        risk = {
            "assessment_id": str(assessment.id), "created_at": _at(assessment),
            "verdict": assessment.verdict, "risk": assessment.risk,
            "confidence": assessment.confidence, **assessment.result,
        }  # fmt: skip
    checks = [run for v in verifications for run in v.runs]
    deployment = [
        {"verification_id": str(v.id), "deployed_at": run["deployed_at"],
         "duration_s": run["prediction"]["actual_duration_s"]}
        for v in verifications
        for run in v.runs[-1:]
    ]  # fmt: skip
    document = {
        "change": {
            "analysis_id": str(analysis.id), "analysed_at": _at(analysis),
            "source": analysis.source_kind, "migration": analysis.migration_path,
            "content_sha256": analysis.content_sha256,
            "statements": [o["description"] for o in result["operations"]],
        },
        "database": {
            "engine": analysis.engine, "server_version": analysis.server_version,
            "connection": connection.name, "environment": connection.environment,
        },
        "capability_profile": _capabilities(registry, connection.adapter_id),
        "application_versions": await _applications(db, scan_ids)
        or missing("No source scan was used."),
        "schema": _schema(snapshot),
        "workload": _workload(await _evidence(db, assessment, "workload_capture", WorkloadCapture)),
        "dependency_graph": _graph(graph),
        "impact_analysis": {
            "risk_level": analysis.risk_level, "conclusive": analysis.conclusive,
            "checks": result["checks"], "findings": result["findings"],
            "affected": result["impact"],
        },
        "compatibility": _compatibility(reports),
        "data_contracts": _contracts(
            await _evidence(db, assessment, "contract_run", ContractRun)
        ),
        "benchmarks": _runs(experiments, "experiment"),
        "failure_rehearsals": _runs(experiments, "rehearsal"),
        "risk_estimate": risk,
        "approval": _approval(verifications, people),
        "deployment": deployment or missing("No deployment is recorded."),
        "post_deployment_verification": checks or missing("The deployment was not verified."),
        "limitations": sorted(
            {*result["limitations"], *(assessment.result["assumptions"] if assessment else [])}
        ),
        "tools": {
            "dbchangelab": __version__, "analysis": analysis.analysis_version,
            "passport_schema": SCHEMA_VERSION,
        },
        "reproduce": [
            "Restore a database whose schema has the fingerprint above.",
            "Check out the application commits listed above.",
            "Analyse the change whose content SHA-256 is given; then run the listed contracts, "
            "experiments and rehearsals.",
            "Times depend on hardware and data and will differ.",
        ],
    }  # fmt: skip
    return analysis, connection, document
