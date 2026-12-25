"""Deployment risk assessments of analysed changes."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select

from app.audit.service import record
from app.auth.permissions import Permission
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import NotFound
from app.core.pagination import Page, PageParams, page_params
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project
from app.risk import service
from app.risk.models import RiskAssessment
from app.risk.schemas import AssessmentOut, AssessmentSummaryOut, RiskRequest

router = APIRouter(tags=["deployment risk"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"

Read = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_READ))]
Assess = Annotated[OrgContext, Depends(require_permission(Permission.CHANGE_ANALYZE))]


def _out(row: RiskAssessment) -> AssessmentOut:
    summary = AssessmentSummaryOut.model_validate(row).model_dump()
    return AssessmentOut.model_validate({**row.result, **summary})


async def _get(
    db: DbSession, org_id: uuid.UUID, project_id: uuid.UUID, assessment_id: uuid.UUID
) -> RiskAssessment:
    row = await db.scalar(
        select(RiskAssessment).where(
            RiskAssessment.id == assessment_id,
            RiskAssessment.org_id == org_id,
            RiskAssessment.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Risk assessment not found.")
    return row


@router.post(
    PROJECT + "/risk-assessments",
    response_model=AssessmentOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_assessment(
    project_id: uuid.UUID,
    body: RiskRequest,
    ctx: Assess,
    db: DbSession,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> AssessmentOut:
    """Assess an analysed change from the evidence already stored. Nothing is executed."""
    org_id = ctx.organization.id
    await get_project(db, org_id, project_id)
    await limiter.hit(f"risk:project:{project_id}", settings.change_analysis_rate_per_hour, 3600)
    row = await service.create(db, org_id, project_id, ctx.principal.user.id, body)
    await record(
        db, "risk.assessed", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="risk_assessment", resource_id=row.id,
        details={"analysis_id": str(row.analysis_id), "verdict": row.verdict},
    )  # fmt: skip
    return _out(row)


@router.get(PROJECT + "/risk-assessments", response_model=Page[AssessmentSummaryOut])
async def list_assessments(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[AssessmentSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    stmt = select(RiskAssessment).where(
        RiskAssessment.org_id == ctx.organization.id, RiskAssessment.project_id == project_id
    )
    if page.cursor is not None:
        stmt = stmt.where(RiskAssessment.id < page.cursor)
    rows = list(await db.scalars(stmt.order_by(RiskAssessment.id.desc()).limit(page.limit + 1)))
    cursor = rows[page.limit - 1].id if len(rows) > page.limit else None
    return Page[AssessmentSummaryOut](
        items=[AssessmentSummaryOut.model_validate(r) for r in rows[: page.limit]],
        next_cursor=cursor,
    )


@router.get(PROJECT + "/risk-assessments/{assessment_id}", response_model=AssessmentOut)
async def get_assessment(
    project_id: uuid.UUID, assessment_id: uuid.UUID, ctx: Read, db: DbSession
) -> AssessmentOut:
    return _out(await _get(db, ctx.organization.id, project_id, assessment_id))


def _span(value: Any, unit: str) -> str:
    return "unknown" if value is None else f"{value[0]}-{value[1]} {unit}"


@router.get(PROJECT + "/risk-assessments/{assessment_id}/report", response_class=Response)
async def get_report(
    project_id: uuid.UUID, assessment_id: uuid.UUID, ctx: Read, db: DbSession
) -> Response:
    a = _out(await _get(db, ctx.organization.id, project_id, assessment_id))
    lines = [
        "# Deployment risk assessment", "",
        f"- Verdict: **{a.verdict.upper()}**",
        f"- Risk: {a.risk}; confidence: {a.confidence}",
        f"- Strategy: {a.strategy}",
        f"- Duration (without lock waits): {_span(a.duration_s, 's')}",
        f"- Writes blocked: {_span(a.write_blocking_s, 's')}",
        f"- Extra disk: {_span(a.extra_disk_bytes, 'bytes')}",
        f"- Created: {a.created_at.isoformat()}",
        "", "## Reasons", "",
        *[f"- {r.level}: {r.detail}" for r in a.reasons],
        "", "## Statements", "",
        *[
            f"- {o.description}: {_span(o.duration_s, 's')} ({o.basis}); "
            f"lock {o.lock or 'unknown'}"
            for o in a.operations
        ],
        "", "## Running queries", "",
        *[
            f"- {w.table}: {w.blocked_queries} of {w.queries} queries would wait; "
            f"statements waiting: {_span(w.statements_waiting, '')}".rstrip()
            for w in a.workload
        ],
        "", "## Recommendations", "", *[f"- {r}" for r in a.recommendations],
        "", "## Confidence", "", *[f"- {r}" for r in a.confidence_reasons],
        "", "## Assumptions", "", *[f"- {r}" for r in a.assumptions],
        "", "## Not estimated", "", *[f"- {r}" for r in a.not_estimated],
        "", "## Evidence", "", *[f"- {e.kind} {e.id} ({e.created_at})" for e in a.evidence],
        f"- Missing: {', '.join(a.missing_evidence) or 'none'}",
    ]  # fmt: skip
    return Response("\n".join(lines) + "\n", media_type="text/markdown; charset=utf-8")
