"""Load the inputs of a compatibility report, evaluate them and store the result."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.changes.behaviour import SUPPORTED_ENGINES, parse_version
from app.changes.schema import Schema
from app.changes.service import load_migration
from app.compatibility.engine import AppVersion, Usage, evaluate, plan
from app.compatibility.models import CompatibilityReport, CompatibilityReportScan
from app.compatibility.schemas import ApplicationIn, CompatibilityRequest
from app.connections.models import DatabaseConnection
from app.core.errors import InvalidInput, NotFound
from app.graph import service as graphs
from app.graph.resolver import compatible
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot
from app.source.models import SourceComponent, SourceFact, SourceRepository, SourceScan

ANALYSIS_VERSION = "1.0.0"
MAX_USAGES = 20_000
LIMITATIONS = [
    "An application version is one static scan of a repository. Code the scan does not see "
    "(dynamic SQL, other languages, wrappers) is not checked, so no issue found does not mean "
    "compatible.",
    "A repository is treated as one unit of deployment, even if it holds several services.",
    "Only table and column names, required values, types and constraints are compared. "
    "Query results, transaction behaviour and the format of queued job messages are not.",
    "The transitional schema is a proposed expand step, not something the migration does.",
    "Schema versions are derived from the latest snapshot, which may not be the database the "
    "migration will run on.",
]


@dataclass
class _Version:
    scan: SourceScan
    usages: list[Usage]
    unresolved: int


async def _scan(
    db: AsyncSession, org_id: uuid.UUID, repo: SourceRepository, scan_id: uuid.UUID | None
) -> SourceScan:
    stmt = select(SourceScan).where(
        SourceScan.org_id == org_id, SourceScan.repository_id == repo.id
    )
    if scan_id is not None:
        stmt = stmt.where(SourceScan.id == scan_id)
    scan = await db.scalar(stmt.order_by(SourceScan.created_at.desc(), SourceScan.id.desc()))
    if scan is None:
        raise NotFound(
            f"{repo.full_name}: no such scan." if scan_id else
            f"{repo.full_name} has not been scanned yet."
        )  # fmt: skip
    return scan


async def _usages(db: AsyncSession, scan: SourceScan, engine: str) -> _Version:
    rows = (
        await db.execute(
            select(SourceFact, SourceComponent.kind, SourceComponent.name)
            .outerjoin(SourceComponent, SourceComponent.id == SourceFact.component_id)
            .where(SourceFact.scan_id == scan.id)
            .order_by(SourceFact.path, SourceFact.line, SourceFact.id)
            .limit(MAX_USAGES + 1)
        )
    ).all()
    if len(rows) > MAX_USAGES:
        raise InvalidInput("The scan has too many database uses to compare.")
    usages: list[Usage] = []
    unresolved = 0
    for fact, kind, name in rows:
        # Migrations are the change itself, not application code that runs beside it.
        if kind == "migration" or fact.operation == "ddl":
            continue
        if not compatible(fact.target_engine, engine):
            continue
        # "(dynamic table name)" and unmapped models: the table is not known.
        if fact.target_kind == "model" or fact.target_name.startswith("("):
            unresolved += 1
        elif fact.target_kind == "table":
            usages.append(
                Usage(
                    fact.target_name,
                    tuple(fact.fields),
                    fact.operation,
                    fact.certainty,
                    kind,
                    name,
                    fact.path,
                    fact.line,
                )
            )
    return _Version(scan, usages, unresolved)


async def run_report(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    request: CompatibilityRequest,
) -> CompatibilityReport:
    connection = await db.scalar(
        select(DatabaseConnection).where(
            DatabaseConnection.id == request.connection_id,
            DatabaseConnection.org_id == org_id,
            DatabaseConnection.project_id == project_id,
        )
    )
    if connection is None:
        raise NotFound("Connection not found.")
    snapshot = await db.scalar(
        select(SchemaSnapshot)
        .where(SchemaSnapshot.connection_id == connection.id, SchemaSnapshot.org_id == org_id)
        .order_by(SchemaSnapshot.version.desc())
        .limit(1)
    )
    engine = snapshot.engine if snapshot else connection.adapter_id
    if engine not in SUPPORTED_ENGINES:
        raise InvalidInput(
            f"Compatibility analysis is not available for {engine}. It covers "
            f"{', '.join(sorted(SUPPORTED_ENGINES))}."
        )
    if snapshot is None:
        raise InvalidInput("Take a schema snapshot of the connection first.")
    migration = await load_migration(db, org_id, project_id, request)

    repositories = {
        r.id: r
        for r in await db.scalars(
            select(SourceRepository).where(
                SourceRepository.org_id == org_id, SourceRepository.project_id == project_id
            )
        )
    }
    requested = request.applications or [
        ApplicationIn(repository_id=i) for i in sorted(repositories)
    ]
    if not requested:
        raise InvalidInput("Add and scan a repository first.")
    if len(requested) > 10:
        raise InvalidInput("Choose at most 10 repositories.")

    apps: list[AppVersion] = []
    applications = []
    scan_ids: set[uuid.UUID] = set()
    for item in requested:
        repo = repositories.get(item.repository_id)
        if repo is None:
            raise NotFound("Repository not found.")
        versions = [("old", await _scan(db, org_id, repo, item.old_scan_id))]
        if item.new_scan_id is not None:
            versions.append(("new", await _scan(db, org_id, repo, item.new_scan_id)))
        out: dict[str, object] = {"service": repo.full_name, "new": None, "unresolved_models": 0}
        for label, scan in versions:
            found = await _usages(db, scan, engine)
            scan_ids.add(scan.id)
            apps.append(
                AppVersion(
                    repo.full_name,
                    "old" if label == "old" else "new",
                    found.usages,
                    scan.complete,
                    scan.commit_sha,
                    repo.full_name,
                )
            )
            out[label] = {"scan_id": str(scan.id), "ref": scan.ref, "commit_sha": scan.commit_sha}
            out["unresolved_models"] = max(int(str(out["unresolved_models"])), found.unresolved)
        applications.append(out)

    records = (
        await db.scalars(
            select(SchemaObjectRecord).where(SchemaObjectRecord.snapshot_id == snapshot.id)
        )
    ).all()
    loaded = await graphs.load_snapshot(db, snapshot.id)
    statistics = {r.key: r.statistics or {} for r in records}
    built = plan(
        migration.operations,
        lambda: Schema(engine, loaded.objects, statistics),
        parse_version(snapshot.server_version),
    )
    if not snapshot.complete:
        built.problems.append("The snapshot is incomplete; objects it missed look absent.")
    result = evaluate(built, apps)
    issue_count = result.pop("issue_count")
    recommended = result.pop("recommended")
    row = CompatibilityReport(
        org_id=org_id, project_id=project_id, connection_id=connection.id,
        snapshot_id=snapshot.id, source_kind="sql" if request.sql is not None else "repository",
        migration_path=migration.path, content_sha256=migration.digest, engine=engine,
        analysis_version=ANALYSIS_VERSION, recommended=recommended, issue_count=issue_count,
        result={
            **result,
            "snapshot_version": snapshot.version,
            "applications": applications,
            "schema_versions": [
                {"version": "old", "description": f"Snapshot version {snapshot.version}"},
                {"version": "transitional",
                 "description": "Snapshot plus a proposed expand step (old and new side by side)"},
                {"version": "new", "description": "Snapshot plus the whole migration"},
            ],
            "limitations": LIMITATIONS,
        },
        created_by=created_by,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    db.add_all(CompatibilityReportScan(report_id=row.id, scan_id=s, org_id=org_id)
               for s in scan_ids)  # fmt: skip
    await db.flush()
    await db.refresh(row)
    return row


async def list_reports(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[CompatibilityReport], uuid.UUID | None]:  # fmt: skip
    stmt = select(CompatibilityReport).where(
        CompatibilityReport.org_id == org_id, CompatibilityReport.project_id == project_id
    )
    if cursor is not None:
        stmt = stmt.where(CompatibilityReport.id < cursor)
    rows = list(
        (await db.scalars(stmt.order_by(CompatibilityReport.id.desc()).limit(limit + 1))).all()
    )
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_report(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, report_id: uuid.UUID
) -> CompatibilityReport:
    row = await db.scalar(
        select(CompatibilityReport).where(
            CompatibilityReport.id == report_id,
            CompatibilityReport.org_id == org_id,
            CompatibilityReport.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Compatibility report not found.")
    return row
