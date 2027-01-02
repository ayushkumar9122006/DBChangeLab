"""Repositories, installations and scan results: storage and queries."""

from __future__ import annotations

import uuid
from typing import Any

from dbchangelab_analysis import ScanResult
from sqlalchemy import delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import Conflict, NotFound
from app.core.ids import uuid7
from app.core.quotas import enforce_quota
from app.source.models import (
    GithubInstallation,
    SourceCall,
    SourceComponent,
    SourceFact,
    SourceFile,
    SourceRepository,
    SourceScan,
)
from app.source.providers import code_url, web_url
from app.source.schemas import (
    ComponentOut,
    FactOut,
    LocationOut,
    RepositoryOut,
    TargetOut,
    TargetSummaryOut,
)

INSERT_BATCH = 1000


# -- installations --------------------------------------------------------------------------
async def list_installations(db: AsyncSession, org_id: uuid.UUID) -> list[GithubInstallation]:
    rows = await db.scalars(
        select(GithubInstallation)
        .where(GithubInstallation.org_id == org_id)
        .order_by(GithubInstallation.account_login)
    )
    return list(rows.all())


async def get_installation(
    db: AsyncSession, org_id: uuid.UUID, installation_id: uuid.UUID
) -> GithubInstallation:
    inst = await db.scalar(
        select(GithubInstallation).where(
            GithubInstallation.id == installation_id, GithubInstallation.org_id == org_id
        )
    )
    if inst is None:
        raise NotFound("GitHub installation not found.")
    return inst


async def upsert_installation(
    db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, data: dict[str, Any]
) -> GithubInstallation:
    installation_id = int(data["id"])
    inst = await db.scalar(
        select(GithubInstallation).where(
            GithubInstallation.org_id == org_id,
            GithubInstallation.installation_id == installation_id,
        )
    )
    account = data.get("account") or {}
    if inst is None:
        inst = GithubInstallation(
            org_id=org_id, installation_id=installation_id, created_by=user_id
        )
        db.add(inst)
    inst.account_login = str(account.get("login", ""))[:100]
    inst.account_type = str(account.get("type", ""))[:32]
    inst.repository_selection = str(data.get("repository_selection", ""))[:16]
    inst.permissions = {str(k): str(v) for k, v in (data.get("permissions") or {}).items()}
    await db.flush()
    return inst


# -- repositories ---------------------------------------------------------------------------
def html_url(settings: Settings, repo: SourceRepository) -> str:
    return web_url(settings.github_web_url, repo.full_name)


def repository_out(settings: Settings, repo: SourceRepository) -> RepositoryOut:
    return RepositoryOut.model_validate(
        {
            **{
                c: getattr(repo, c)
                for c in RepositoryOut.model_fields
                if c not in ("html_url", "push_webhook")
            },
            "push_webhook": repo.webhook_key_id is not None,
            "html_url": html_url(settings, repo),
        }
    )


async def list_repositories(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID
) -> list[SourceRepository]:
    rows = await db.scalars(
        select(SourceRepository)
        .where(SourceRepository.org_id == org_id, SourceRepository.project_id == project_id)
        .order_by(SourceRepository.full_name)
    )
    return list(rows.all())


async def get_repository(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, repository_id: uuid.UUID
) -> SourceRepository:
    repo = await db.scalar(
        select(SourceRepository).where(
            SourceRepository.id == repository_id,
            SourceRepository.org_id == org_id,
            SourceRepository.project_id == project_id,
        )
    )
    if repo is None:
        raise NotFound("Repository not found.")
    return repo


async def add_repository(db: AsyncSession, repo: SourceRepository) -> SourceRepository:
    await enforce_quota(
        db, "quota_repositories_per_org", repo.org_id, SourceRepository.id,
        SourceRepository.org_id == repo.org_id,
    )  # fmt: skip
    try:
        async with db.begin_nested():
            db.add(repo)
            await db.flush()
    except IntegrityError as exc:
        raise Conflict("This repository is already registered in the project.") from exc
    return repo


# -- scans ----------------------------------------------------------------------------------
async def store_scan(
    db: AsyncSession,
    *,
    repo: SourceRepository,
    job_id: uuid.UUID | None,
    ref: str,
    commit_sha: str,
    archive_sha256: str,
    created_by: uuid.UUID | None,
    result: ScanResult,
) -> SourceScan:
    keep_query = repo.store_query_text
    scan = SourceScan(
        org_id=repo.org_id,
        project_id=repo.project_id,
        repository_id=repo.id,
        job_id=job_id,
        ref=ref,
        commit_sha=commit_sha,
        analyzer_version=result.analyzer_version,
        detectors=result.detectors,
        complete=result.complete,
        stats=result.stats(),
        languages=result.languages,
        dependencies=[d.model_dump(mode="json") for d in result.dependencies],
        migrations=[m.model_dump(mode="json") for m in result.migrations],
        diagnostics=[d.model_dump(mode="json") for d in result.diagnostics],
        limitations=result.limitations,
        archive_sha256=archive_sha256,
        query_text_stored=keep_query,
        duration_ms=result.duration_ms,
        created_by=created_by,
    )
    db.add(scan)
    await db.flush()
    org_id = repo.org_id
    files = [
        {"scan_id": scan.id, "org_id": org_id, "path": f.path, "language": f.language,
         "size": f.size, "sha256": f.sha256, "status": f.status.value, "error_nodes": f.error_nodes}
        for f in result.files
    ]  # fmt: skip
    for i in range(0, len(files), INSERT_BATCH):
        await db.execute(insert(SourceFile), files[i : i + INSERT_BATCH])
    component_ids: dict[str, uuid.UUID] = {}
    components = []
    for c in result.components:
        row = SourceComponent(
            scan_id=scan.id, org_id=org_id, analyzer_id=c.id, kind=c.kind.value, name=c.name[:2000],
            language=c.language, framework=c.framework, certainty=c.certainty.value,
            path=c.location.path, line=c.location.line, end_line=c.location.end_line,
            symbol=c.location.symbol, attributes=c.attributes,
        )  # fmt: skip
        components.append(row)
    db.add_all(components)
    await db.flush()
    component_ids = {row.analyzer_id: row.id for row in components}
    facts = [
        SourceFact(
            scan_id=scan.id, org_id=org_id, analyzer_id=f.id,
            component_id=component_ids.get(f.component_id or ""), detector=f.detector,
            target_kind=f.target.kind.value, target_name=f.target.name,
            target_family=f.target.family.value, target_engine=f.target.engine,
            fields=f.target.fields, operation=f.operation.value, certainty=f.certainty.value,
            reason=f.reason, path=f.location.path, line=f.location.line,
            end_line=f.location.end_line, column=f.location.column, symbol=f.location.symbol,
            query=f.query if keep_query else None, query_sha256=f.query_sha256, dialect=f.dialect,
        )
        for f in result.facts
    ]  # fmt: skip
    for i in range(0, len(facts), INSERT_BATCH):
        db.add_all(facts[i : i + INSERT_BATCH])
        await db.flush()
    calls = [
        {"id": uuid7(), "scan_id": scan.id, "org_id": org_id, "analyzer_id": c.id,
         "kind": c.kind.value, "caller_path": c.caller.path, "caller_symbol": c.caller.symbol,
         "caller_component_id": component_ids.get(c.caller.component_id or ""),
         "callee_path": c.callee.path, "callee_symbol": c.callee.symbol,
         "callee_component_id": component_ids.get(c.callee.component_id or ""),
         "certainty": c.certainty.value, "reason": c.reason, "path": c.location.path,
         "line": c.location.line, "end_line": c.location.end_line, "column": c.location.column}
        for c in result.calls
    ]  # fmt: skip
    for i in range(0, len(calls), INSERT_BATCH):
        await db.execute(insert(SourceCall), calls[i : i + INSERT_BATCH])
    return scan


async def list_scans(
    db: AsyncSession,
    org_id: uuid.UUID,
    repository_id: uuid.UUID,
    *,
    limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[SourceScan], uuid.UUID | None]:
    stmt = select(SourceScan).where(
        SourceScan.org_id == org_id, SourceScan.repository_id == repository_id
    )
    if cursor is not None:
        stmt = stmt.where(SourceScan.id < cursor)
    rows = list((await db.scalars(stmt.order_by(SourceScan.id.desc()).limit(limit + 1))).all())
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_scan(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, scan_id: uuid.UUID
) -> SourceScan:
    scan = await db.scalar(
        select(SourceScan).where(
            SourceScan.id == scan_id,
            SourceScan.org_id == org_id,
            SourceScan.project_id == project_id,
        )
    )
    if scan is None:
        raise NotFound("Scan not found.")
    return scan


async def delete_repository(db: AsyncSession, repo: SourceRepository) -> None:
    await db.execute(delete(SourceRepository).where(SourceRepository.id == repo.id))


def _location(
    settings: Settings,
    repo_full_name: str,
    sha: str,
    path: str,
    line: int,
    end_line: int,
    symbol: str | None,
) -> LocationOut:
    url = code_url(settings.github_web_url, repo_full_name, sha, path, line, end_line)
    return LocationOut(path=path, line=line, end_line=end_line, symbol=symbol, url=url)


async def list_components(
    db: AsyncSession, settings: Settings, scan: SourceScan, repo_full_name: str, *,
    kind: str | None, query: str | None, limit: int, cursor: uuid.UUID | None,
) -> tuple[list[ComponentOut], uuid.UUID | None]:  # fmt: skip
    counts = (
        select(SourceFact.component_id, func.count().label("n"))
        .where(SourceFact.scan_id == scan.id)
        .group_by(SourceFact.component_id)
        .subquery()
    )
    stmt = (
        select(SourceComponent, func.coalesce(counts.c.n, 0))
        .outerjoin(counts, counts.c.component_id == SourceComponent.id)
        .where(SourceComponent.scan_id == scan.id, SourceComponent.org_id == scan.org_id)
    )
    if kind:
        stmt = stmt.where(SourceComponent.kind == kind)
    if query:
        stmt = stmt.where(SourceComponent.name.ilike(f"%{_escape_like(query)}%", escape="\\"))
    if cursor is not None:
        stmt = stmt.where(SourceComponent.id > cursor)
    result = await db.execute(stmt.order_by(SourceComponent.id).limit(limit + 1))
    rows = [(row[0], int(row[1])) for row in result.all()]
    out = [
        ComponentOut(
            id=c.id, kind=c.kind, name=c.name, language=c.language, framework=c.framework,
            certainty=c.certainty, attributes=c.attributes, fact_count=n,
            location=_location(settings, repo_full_name, scan.commit_sha, c.path, c.line, c.end_line, c.symbol),
        )
        for c, n in rows[:limit]
    ]  # fmt: skip
    return out, (rows[limit - 1][0].id if len(rows) > limit else None)


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


async def list_facts(
    db: AsyncSession, settings: Settings, scan: SourceScan, repo_full_name: str, *,
    target: str | None, target_kind: str | None, operation: str | None, certainty: str | None,
    component_id: uuid.UUID | None, path: str | None, limit: int, cursor: uuid.UUID | None,
) -> tuple[list[FactOut], uuid.UUID | None]:  # fmt: skip
    stmt = select(SourceFact).where(SourceFact.scan_id == scan.id, SourceFact.org_id == scan.org_id)
    if target:
        stmt = stmt.where(SourceFact.target_name == target)
    if target_kind:
        stmt = stmt.where(SourceFact.target_kind == target_kind)
    if operation:
        stmt = stmt.where(SourceFact.operation == operation)
    if certainty:
        stmt = stmt.where(SourceFact.certainty == certainty)
    if component_id:
        stmt = stmt.where(SourceFact.component_id == component_id)
    if path:
        stmt = stmt.where(SourceFact.path == path)
    if cursor is not None:
        stmt = stmt.where(SourceFact.id > cursor)
    rows = list((await db.scalars(stmt.order_by(SourceFact.id).limit(limit + 1))).all())
    out = [
        FactOut(
            id=f.id, component_id=f.component_id, detector=f.detector,
            target=TargetOut(kind=f.target_kind, name=f.target_name, family=f.target_family,
                             engine=f.target_engine, fields=f.fields),
            operation=f.operation, certainty=f.certainty, reason=f.reason,
            location=_location(settings, repo_full_name, scan.commit_sha, f.path, f.line, f.end_line, f.symbol),
            query=f.query, query_sha256=f.query_sha256, dialect=f.dialect,
        )
        for f in rows[:limit]
    ]  # fmt: skip
    return out, (rows[limit - 1].id if len(rows) > limit else None)


async def target_summary(db: AsyncSession, scan: SourceScan) -> list[TargetSummaryOut]:
    """Every database object referenced by the scan, with counts by operation/certainty."""
    result = await db.execute(
        select(
            SourceFact.target_kind, SourceFact.target_name, SourceFact.target_family,
            SourceFact.target_engine, SourceFact.operation, SourceFact.certainty,
            SourceFact.component_id,
        ).where(SourceFact.scan_id == scan.id, SourceFact.org_id == scan.org_id)
    )  # fmt: skip
    # One entry per (kind, name, engine): the same name used with different engines (or
    # with an unknown engine) is not merged under one engine label.
    summary: dict[tuple[str, str, str], dict[str, Any]] = {}
    for kind, name, family, engine, operation, certainty, component_id in result.all():
        entry = summary.setdefault(
            (kind, name, engine or ""),
            {"kind": kind, "name": name, "family": family, "engine": engine,
             "operations": {}, "certainty": {}, "components": set()},
        )  # fmt: skip
        entry["operations"][operation] = entry["operations"].get(operation, 0) + 1
        entry["certainty"][certainty] = entry["certainty"].get(certainty, 0) + 1
        if component_id is not None:
            entry["components"].add(component_id)
    return [
        TargetSummaryOut(**{**e, "components": len(e["components"])})
        for e in sorted(summary.values(), key=lambda e: (e["kind"], e["name"], e["engine"] or ""))
    ]


async def list_files(
    db: AsyncSession, scan: SourceScan, *, status: str | None, limit: int, offset: int
) -> list[SourceFile]:
    stmt = select(SourceFile).where(SourceFile.scan_id == scan.id, SourceFile.org_id == scan.org_id)
    if status:
        stmt = stmt.where(SourceFile.status == status)
    rows = await db.scalars(stmt.order_by(SourceFile.path).offset(offset).limit(limit))
    return list(rows.all())
