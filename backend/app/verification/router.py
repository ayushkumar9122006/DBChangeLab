"""Post-deployment verification."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select

from app.audit.service import record
from app.auth.permissions import Permission
from app.core.deps import DbSession, RequestMetaDep
from app.core.errors import NotFound
from app.core.pagination import Page, PageParams, page_params
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project
from app.verification import service
from app.verification.models import Verification
from app.verification.schemas import (
    VerificationOut,
    VerificationRequest,
    VerificationSummaryOut,
    VerifyRequest,
)

router = APIRouter(tags=["verification"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"

Read = Annotated[OrgContext, Depends(require_permission(Permission.VERIFICATION_READ))]
Manage = Annotated[OrgContext, Depends(require_permission(Permission.VERIFICATION_MANAGE))]


async def _get(
    db: DbSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    *,
    lock: bool = False,
) -> Verification:
    stmt = select(Verification).where(
        Verification.id == verification_id,
        Verification.org_id == org_id,
        Verification.project_id == project_id,
    )
    row = await db.scalar(stmt.with_for_update() if lock else stmt)
    if row is None:
        raise NotFound("Verification not found.")
    return row


@router.post(
    PROJECT + "/verifications",
    response_model=VerificationOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_verification(
    project_id: uuid.UUID,
    body: VerificationRequest,
    ctx: Manage,
    db: DbSession,
    meta: RequestMetaDep,
) -> VerificationOut:
    """Approve an assessed change and pin the current captures as its baseline."""
    org_id = ctx.organization.id
    await get_project(db, org_id, project_id)
    row = await service.create(db, org_id, project_id, ctx.principal.user.id, body)
    await record(
        db, "change.approved", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="verification", resource_id=row.id,
        details={"assessment_id": str(row.assessment_id), "override": body.override_block},
    )  # fmt: skip
    return VerificationOut.model_validate(row)


@router.post(PROJECT + "/verifications/{verification_id}/runs", response_model=VerificationOut)
async def verify(
    project_id: uuid.UUID,
    verification_id: uuid.UUID,
    body: VerifyRequest,
    ctx: Manage,
    db: DbSession,
    meta: RequestMetaDep,
) -> VerificationOut:
    """Compare the captures taken after the deployment with the baseline. Nothing is changed
    or rolled back on any database."""
    org_id = ctx.organization.id
    row = await _get(db, org_id, project_id, verification_id, lock=True)
    row = await service.verify(db, row, body)
    await record(
        db, "deployment.verified", meta=meta, org_id=org_id,
        actor_user_id=ctx.principal.user.id, resource_type="verification", resource_id=row.id,
        details={"outcome": row.outcome},
    )  # fmt: skip
    return VerificationOut.model_validate(row)


@router.get(PROJECT + "/verifications", response_model=Page[VerificationSummaryOut])
async def list_verifications(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[VerificationSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    stmt = select(Verification).where(
        Verification.org_id == ctx.organization.id, Verification.project_id == project_id
    )
    if page.cursor is not None:
        stmt = stmt.where(Verification.id < page.cursor)
    rows = list(await db.scalars(stmt.order_by(Verification.id.desc()).limit(page.limit + 1)))
    cursor = rows[page.limit - 1].id if len(rows) > page.limit else None
    return Page[VerificationSummaryOut](
        items=[VerificationSummaryOut.model_validate(r) for r in rows[: page.limit]],
        next_cursor=cursor,
    )


@router.get(PROJECT + "/verifications/{verification_id}", response_model=VerificationOut)
async def get_verification(
    project_id: uuid.UUID, verification_id: uuid.UUID, ctx: Read, db: DbSession
) -> VerificationOut:
    row = await _get(db, ctx.organization.id, project_id, verification_id)
    return VerificationOut.model_validate(row)


def _report(v: VerificationOut) -> str:
    lines = [
        "# Post-deployment verification", "",
        f"- Change: {v.label or v.id}",
        f"- Approved: {v.created_at.isoformat()}",
        f"- Latest outcome: **{(v.outcome or 'not verified').upper()}**",
        f"- Risk assessment: {v.assessment_id}",
    ]  # fmt: skip
    for number, run in enumerate(v.runs, 1):
        p = run.prediction
        lines += [
            "", f"## Run {number}: {run.outcome}", "",
            f"- Deployed: {run.deployed_at.isoformat()}; verified: {run.verified_at.isoformat()}",
            f"- Predicted verdict: {p.verdict}; predicted duration: {p.duration_s} s; "
            f"actual: {p.actual_duration_s} s ({p.duration_result or 'not compared'})",
            *[f"- {r.level}: {r.detail}" for r in run.reasons],
            *[f"- Schema: {o.operation}: {o.state.replace('_', ' ')}" for o in run.operations],
        ]  # fmt: skip
        if run.queries:
            lines += [
                f"- Query {q.state}: {q.before_ms} → {q.after_ms} ms over {q.calls} calls: "
                f"`{q.text.replace(chr(96), '')}`"
                for q in run.queries.compared
            ]
        lines.append(f"- Not checked: {'; '.join(run.not_checked)}")
    return "\n".join(lines) + "\n"


@router.get(PROJECT + "/verifications/{verification_id}/report", response_class=Response)
async def get_report(
    project_id: uuid.UUID, verification_id: uuid.UUID, ctx: Read, db: DbSession
) -> Response:
    row = await _get(db, ctx.organization.id, project_id, verification_id)
    text = _report(VerificationOut.model_validate(row))
    return Response(text, media_type="text/markdown; charset=utf-8")
