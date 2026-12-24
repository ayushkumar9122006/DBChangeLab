"""Cross-version compatibility reports. Static: nothing is executed."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.compatibility import service
from app.compatibility.models import CompatibilityReport
from app.compatibility.schemas import CompatibilityRequest, ReportOut, ReportSummaryOut
from app.core.config import Settings
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.pagination import Page, PageParams, page_params
from app.graph import service as graphs
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project

router = APIRouter(tags=["compatibility"])
PATH = "/organizations/{org_id}/projects/{project_id}/compatibility-reports"

Read = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_READ))]
Analyse = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_ANALYZE))]


def _detail(settings: Settings, row: CompatibilityReport) -> ReportOut:
    result: dict[str, Any] = dict(row.result)
    result["issues"] = [
        {**i, "url": graphs.source_url(settings.github_web_url, i)} for i in result["issues"]
    ]
    summary = ReportSummaryOut.model_validate(row).model_dump()
    return ReportOut.model_validate({**summary, **result})


@router.post(PATH, response_model=ReportOut, status_code=status.HTTP_201_CREATED)
async def create_report(
    project_id: uuid.UUID,
    body: CompatibilityRequest,
    ctx: Analyse,
    db: DbSession,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> ReportOut:
    org_id = ctx.organization.id
    await get_project(db, org_id, project_id)
    await limiter.hit(f"change-analysis:project:{project_id}",
                      settings.change_analysis_rate_per_hour, 3600)  # fmt: skip
    row = await service.run_report(db, org_id, project_id, ctx.principal.user.id, body)
    await record(
        db, "compatibility.analyzed", meta=meta, org_id=org_id,
        actor_user_id=ctx.principal.user.id, resource_type="compatibility_report",
        resource_id=row.id,
        details={"project_id": str(project_id), "content_sha256": row.content_sha256,
                 "recommended": row.recommended},
    )  # fmt: skip
    return _detail(settings, row)


@router.get(PATH, response_model=Page[ReportSummaryOut])
async def list_reports(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[ReportSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, cursor = await service.list_reports(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[ReportSummaryOut](
        items=[ReportSummaryOut.model_validate(i) for i in items], next_cursor=cursor
    )


@router.get(PATH + "/{report_id}", response_model=ReportOut)
async def get_report(
    project_id: uuid.UUID,
    report_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    settings: SettingsDep,
) -> ReportOut:
    row = await service.get_report(db, ctx.organization.id, project_id, report_id)
    return _detail(settings, row)
