"""Migrations found in scanned repositories, and their change impact analyses."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.changes import service
from app.changes.models import ChangeAnalysis
from app.changes.schemas import (
    AnalysisOut,
    AnalysisRequest,
    AnalysisSummaryOut,
    RepositoryMigrationsOut,
)
from app.core.config import Settings
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.pagination import Page, PageParams, page_params
from app.graph import service as graphs
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project

router = APIRouter(tags=["changes"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"

ReadChanges = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_READ))]
AnalyseChanges = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_ANALYZE))]


async def _detail(db: DbSession, settings: Settings, row: ChangeAnalysis) -> AnalysisOut:
    result: dict[str, Any] = dict(row.result)
    result["impact"] = [
        {
            **impact,
            "items": [
                {**item, "url": graphs.source_url(settings.github_web_url, item)}
                for item in impact["items"]
            ],
        }
        for impact in result["impact"]
    ]
    summary = AnalysisSummaryOut.model_validate(row).model_dump()
    return AnalysisOut.model_validate({**summary, **result})


@router.get(PROJECT + "/migrations", response_model=list[RepositoryMigrationsOut])
async def list_migrations(
    project_id: uuid.UUID, ctx: ReadChanges, db: DbSession
) -> list[RepositoryMigrationsOut]:
    """The migrations found by the latest scan of each repository, ordered into chains."""
    await get_project(db, ctx.organization.id, project_id)
    scans = await service.latest_scans(db, ctx.organization.id, project_id)
    found = [service.repository_migrations(scan, repo) for scan, repo in scans]
    return sorted(found, key=lambda r: r.repository)


@router.post(
    PROJECT + "/change-analyses",
    response_model=AnalysisOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_analysis(
    project_id: uuid.UUID,
    body: AnalysisRequest,
    ctx: AnalyseChanges,
    db: DbSession,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> AnalysisOut:
    """Analyse a migration against the latest snapshot of a connection and the dependency
    graph. Static: nothing is executed and no database is contacted."""
    org_id = ctx.organization.id
    await get_project(db, org_id, project_id)
    await limiter.hit(f"change-analysis:project:{project_id}",
                      settings.change_analysis_rate_per_hour, 3600)  # fmt: skip
    row = await service.run_analysis(db, org_id, project_id, ctx.principal.user.id, body)
    await record(
        db, "change.analyzed", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="change_analysis", resource_id=row.id,
        details={"project_id": str(project_id), "source": row.source_kind,
                 "content_sha256": row.content_sha256, "risk_level": row.risk_level},
    )  # fmt: skip
    return await _detail(db, settings, row)


@router.get(PROJECT + "/change-analyses", response_model=Page[AnalysisSummaryOut])
async def list_analyses(
    project_id: uuid.UUID,
    ctx: ReadChanges,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[AnalysisSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, cursor = await service.list_analyses(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[AnalysisSummaryOut](
        items=[AnalysisSummaryOut.model_validate(i) for i in items], next_cursor=cursor
    )


@router.get(PROJECT + "/change-analyses/{analysis_id}", response_model=AnalysisOut)
async def get_analysis(
    project_id: uuid.UUID,
    analysis_id: uuid.UUID,
    ctx: ReadChanges,
    db: DbSession,
    settings: SettingsDep,
) -> AnalysisOut:
    row = await service.get_analysis(db, ctx.organization.id, project_id, analysis_id)
    return await _detail(db, settings, row)
