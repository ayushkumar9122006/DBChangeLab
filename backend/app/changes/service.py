"""Gather an analysis's inputs, run it, store it; list discovered migrations."""

from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from typing import Any

from dbchangelab_analysis.migrations import MigrationOperation, order_migrations, parse_sql_script
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.changes.analyzer import (
    ANALYSIS_VERSION,
    SEVERITY_RANK,
    analyse,
    checks_for,
    risk_level,
)
from app.changes.behaviour import SUPPORTED_ENGINES, parse_version
from app.changes.impact import application_impact
from app.changes.models import ChangeAnalysis
from app.changes.schema import Schema
from app.changes.schemas import AnalysisRequest, ChainOut, MigrationOut, RepositoryMigrationsOut
from app.changes.statements import statement_hashes
from app.connections.models import DatabaseConnection
from app.core.errors import InvalidInput, NotFound
from app.graph import service as graphs
from app.graph.models import DependencyGraph
from app.snapshots.models import SchemaObjectRecord, SchemaSnapshot
from app.source.models import SourceFile, SourceRepository, SourceScan

LIMITATIONS = [
    "Migrations are read statically; nothing is executed. Code paths, runtime values and "
    "data contents are not known.",
    "Schema impact compares with the latest snapshot of the chosen connection, which may not "
    "be the database the migration will run on.",
    "Row counts are the engine's estimates at snapshot time. Durations are not estimated "
    "(deployment risk is a later phase).",
    "Triggers, views, rules, replication and other sessions' activity are not analysed.",
    "Application impact comes from the dependency graph and has its limitations; code it "
    "does not see is not listed.",
]


async def latest_scans(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID
) -> list[tuple[SourceScan, SourceRepository]]:
    rows = await db.execute(
        select(SourceScan, SourceRepository)
        .join(SourceRepository, SourceRepository.id == SourceScan.repository_id)
        .where(SourceScan.org_id == org_id, SourceScan.project_id == project_id)
        .ext(distinct_on(SourceScan.repository_id))
        .order_by(SourceScan.repository_id, SourceScan.created_at.desc(), SourceScan.id.desc())
    )
    return [(scan, repo) for scan, repo in rows.all()]


def repository_migrations(scan: SourceScan, repo: SourceRepository) -> RepositoryMigrationsOut:
    entries = {m["path"]: m for m in scan.migrations}
    chains = []
    for chain in order_migrations(scan.migrations):
        heads = set(chain.heads)
        chains.append(ChainOut(
            tool=chain.tool, directory=chain.directory, problems=chain.problems,
            migrations=[
                MigrationOut(
                    path=path, version=entries[path].get("version"),
                    revision=entries[path].get("revision"), head=path in heads,
                    operation_count=None if entries[path].get("operations") is None
                    else len(entries[path]["operations"]),
                )
                for path in chain.paths
            ],
        ))  # fmt: skip
    return RepositoryMigrationsOut(
        repository_id=repo.id, repository=repo.full_name, commit_sha=scan.commit_sha,
        needs_rescan=bool(scan.migrations) and all("operations" not in m for m in scan.migrations),
        chains=chains,
    )  # fmt: skip


@dataclass
class Migration:
    operations: list[MigrationOperation]
    scan: SourceScan | None
    path: str | None
    digest: str


async def load_migration(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, request: AnalysisRequest
) -> Migration:
    if request.sql is not None:
        script = parse_sql_script(request.sql)
        if not script.operations:
            raise InvalidInput("The text contains no SQL statements.")
        digest = hashlib.sha256(request.sql.encode()).hexdigest()
        return Migration(script.operations, None, None, digest)
    for scan, repo in await latest_scans(db, org_id, project_id):
        if repo.id != request.repository_id:
            continue
        entry = next((m for m in scan.migrations if m["path"] == request.path), None)
        if entry is None:
            raise NotFound("The latest scan of the repository has no migration at this path.")
        if entry.get("operations") is None:
            raise InvalidInput(
                "This migration was not read into operations (unsupported format, or a scan "
                "from before migration analysis: scan the repository again)."
            )
        operations = [MigrationOperation.model_validate(o) for o in entry["operations"]]
        # The file's hash identifies the content; fall back to a hash of what was read.
        digest = (
            await _file_hash(db, scan.id, entry["path"])
            or hashlib.sha256(json.dumps(entry["operations"], sort_keys=True).encode()).hexdigest()
        )
        return Migration(operations, scan, entry["path"], digest)
    raise NotFound("Repository not found, or it has not been scanned yet.")


async def _file_hash(db: AsyncSession, scan_id: uuid.UUID, path: str) -> str | None:
    return await db.scalar(
        select(SourceFile.sha256).where(SourceFile.scan_id == scan_id, SourceFile.path == path)
    )


async def run_analysis(
    db: AsyncSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    created_by: uuid.UUID,
    request: AnalysisRequest,
) -> ChangeAnalysis:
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
            f"Migration analysis is not available for {engine}. It covers "
            f"{', '.join(sorted(SUPPORTED_ENGINES))}."
        )
    migration = await load_migration(db, org_id, project_id, request)

    schema = None
    note = None
    if snapshot is not None:
        records = (
            await db.scalars(
                select(SchemaObjectRecord).where(SchemaObjectRecord.snapshot_id == snapshot.id)
            )
        ).all()
        loaded = await graphs.load_snapshot(db, snapshot.id)
        schema = Schema(engine, loaded.objects, {r.key: r.statistics or {} for r in records})
        if not snapshot.complete:
            note = "The snapshot is incomplete; objects it missed look absent."
    version = parse_version(snapshot.server_version if snapshot else None)
    analysed, findings = analyse(migration.operations, engine, version, schema)
    checks = checks_for(analysed, engine, schema, note)

    graph = await db.scalar(
        select(DependencyGraph)
        .where(DependencyGraph.org_id == org_id, DependencyGraph.project_id == project_id)
        .order_by(DependencyGraph.version.desc())
        .limit(1)
    )
    impacts: list[dict[str, Any]] = []
    used_graph = None
    scan_ids, snapshot_ids = await graphs.graph_inputs(db, graph.id) if graph else ([], [])
    if schema is None or snapshot is None:
        status = ("skipped", "Needs a schema snapshot of the connection.")
    elif graph is None:
        status = ("skipped", "No dependency graph has been built for the project.")
    elif not scan_ids:
        status = ("skipped", "The dependency graph contains no source scan.")
    elif snapshot.id not in snapshot_ids:
        status = ("skipped", "The dependency graph does not include the latest snapshot "
                  "of this connection; build it again.")  # fmt: skip
    else:
        used_graph = graph
        loaded_graph = await graphs.load_graph(db, graph)
        impacts, impact_findings, missing = application_impact(
            loaded_graph, str(connection.id), analysed, migration.path
        )
        findings.extend(impact_findings)
        stale = await graphs.latest_inputs(db, org_id, project_id) != (scan_ids, snapshot_ids)
        if stale:
            status = ("partial", "Newer scans or snapshots exist than the graph was built from.")
        elif missing:
            status = ("partial", f"{missing} changed object(s) are not in the graph.")
        else:
            status = ("ran", f"Traced with dependency graph version {graph.version}.")
    checks.append({"name": "application_impact", "status": status[0], "reason": status[1]})

    findings.sort(key=lambda f: (-SEVERITY_RANK[f.severity], f.operation or 0, f.code))
    counts: dict[str, int] = {}
    for f in findings:
        counts[f.severity.value] = counts.get(f.severity.value, 0) + 1
    row = ChangeAnalysis(
        org_id=org_id, project_id=project_id, connection_id=connection.id,
        snapshot_id=snapshot.id if snapshot else None,
        scan_id=migration.scan.id if migration.scan else None,
        graph_id=used_graph.id if used_graph else None,
        source_kind="sql" if request.sql is not None else "repository",
        migration_path=migration.path, content_sha256=migration.digest, engine=engine,
        server_version=snapshot.server_version if snapshot else None,
        analysis_version=ANALYSIS_VERSION, risk_level=risk_level(findings, checks),
        conclusive=all(c["status"] == "ran" for c in checks), finding_counts=counts,
        result={
            "snapshot_version": snapshot.version if snapshot else None,
            "graph_version": used_graph.version if used_graph else None,
            "checks": checks,
            "operations": [a.as_dict() for a in analysed],
            "findings": [asdict(f) for f in findings],
            "impact": impacts,
            "limitations": LIMITATIONS,
            # Lets later evidence be matched to exactly these statements; the text is not kept.
            "source_operations": [o.model_dump(mode="json") for o in migration.operations],
            "statement_hashes": statement_hashes(request.sql, engine) if request.sql else None,
        },
        created_by=created_by,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    await db.refresh(row)
    return row


async def list_analyses(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[ChangeAnalysis], uuid.UUID | None]:  # fmt: skip
    stmt = select(ChangeAnalysis).where(
        ChangeAnalysis.org_id == org_id, ChangeAnalysis.project_id == project_id
    )
    if cursor is not None:
        stmt = stmt.where(ChangeAnalysis.id < cursor)
    rows = list((await db.scalars(stmt.order_by(ChangeAnalysis.id.desc()).limit(limit + 1))).all())
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_analysis(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, analysis_id: uuid.UUID
) -> ChangeAnalysis:
    row = await db.scalar(
        select(ChangeAnalysis).where(
            ChangeAnalysis.id == analysis_id,
            ChangeAnalysis.org_id == org_id,
            ChangeAnalysis.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Change analysis not found.")
    return row
