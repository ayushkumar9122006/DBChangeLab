from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.audit.service import record
from app.auth.permissions import Permission
from app.core.deps import DbSession, RequestMetaDep
from app.core.pagination import Page, PageParams, page_params
from app.jobs import service
from app.jobs.dispatch import JobDispatcher
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission

router = APIRouter(tags=["jobs"])
PREFIX = "/organizations/{org_id}/jobs"

ReadJobs = Annotated[OrgContext, Depends(require_permission(Permission.PROJECT_READ))]
CancelJobs = Annotated[OrgContext, Depends(require_permission(Permission.SCHEMA_SNAPSHOT))]


def get_dispatcher(request: Request) -> JobDispatcher:
    dispatcher: JobDispatcher = request.app.state.job_dispatcher
    return dispatcher


DispatcherDep = Annotated[JobDispatcher, Depends(get_dispatcher)]


@router.get(PREFIX, response_model=Page[JobOut])
async def list_jobs(
    ctx: ReadJobs,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
    project_id: Annotated[uuid.UUID | None, Query()] = None,
    resource_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[JobOut]:
    items, next_cursor = await service.list_jobs(
        db,
        ctx.organization.id,
        project_id=project_id,
        resource_id=resource_id,
        limit=page.limit,
        cursor=page.cursor,
    )
    return Page[JobOut](items=[JobOut.model_validate(j) for j in items], next_cursor=next_cursor)


@router.get(PREFIX + "/{job_id}", response_model=JobOut)
async def get_job(job_id: uuid.UUID, ctx: ReadJobs, db: DbSession) -> JobOut:
    return JobOut.model_validate(await service.get_job(db, ctx.organization.id, job_id))


@router.post(PREFIX + "/{job_id}/cancel", response_model=JobOut)
async def cancel_job(
    job_id: uuid.UUID, ctx: CancelJobs, db: DbSession, meta: RequestMetaDep
) -> JobOut:
    """Cancel a queued job at once; a running job stops at its next checkpoint."""
    job = await service.get_job(db, ctx.organization.id, job_id)
    if job.status in ("queued", "running"):
        immediate = service.request_cancel(job)
        await db.flush()
        await record(
            db,
            "job.cancel",
            meta=meta,
            org_id=ctx.organization.id,
            actor_user_id=ctx.principal.user.id,
            resource_type="job",
            resource_id=job.id,
            details={"kind": job.kind, "immediate": immediate},
        )
        await db.refresh(job)
    return JobOut.model_validate(job)
