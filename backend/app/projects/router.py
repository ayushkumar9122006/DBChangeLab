from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.core.deps import DbSession, RequestMetaDep
from app.core.pagination import Page, PageParams, page_params
from app.organizations.deps import OrgContext, require_permission
from app.projects import service
from app.projects.schemas import ProjectCreate, ProjectOut, ProjectUpdate

router = APIRouter(prefix="/organizations/{org_id}/projects", tags=["projects"])

ReadProject = Annotated[OrgContext, Depends(require_permission(Permission.PROJECT_READ))]
CreateProject = Annotated[OrgContext, Depends(require_permission(Permission.PROJECT_CREATE))]
UpdateProject = Annotated[OrgContext, Depends(require_permission(Permission.PROJECT_UPDATE))]
DeleteProject = Annotated[OrgContext, Depends(require_permission(Permission.PROJECT_DELETE))]


@router.get("", response_model=Page[ProjectOut])
async def list_projects(
    ctx: ReadProject, db: DbSession, page: Annotated[PageParams, Depends(page_params)]
) -> Page[ProjectOut]:
    items, next_cursor = await service.list_projects(
        db, ctx.organization.id, limit=page.limit, cursor=page.cursor
    )
    return Page[ProjectOut](
        items=[ProjectOut.model_validate(p) for p in items], next_cursor=next_cursor
    )


@router.post("", status_code=status.HTTP_201_CREATED, response_model=ProjectOut)
async def create_project(
    body: ProjectCreate, ctx: CreateProject, db: DbSession, meta: RequestMetaDep
) -> ProjectOut:
    project = await service.create_project(
        db,
        org_id=ctx.organization.id,
        name=body.name,
        slug=body.slug,
        description=body.description,
        created_by=ctx.principal.user.id,
    )
    await record(
        db,
        "project.create",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="project",
        resource_id=project.id,
        details={"slug": project.slug},
    )
    return ProjectOut.model_validate(project)


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project_id: uuid.UUID, ctx: ReadProject, db: DbSession) -> ProjectOut:
    return ProjectOut.model_validate(await service.get_project(db, ctx.organization.id, project_id))


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(
    project_id: uuid.UUID,
    body: ProjectUpdate,
    ctx: UpdateProject,
    db: DbSession,
    meta: RequestMetaDep,
) -> ProjectOut:
    project = await service.get_project(db, ctx.organization.id, project_id)
    changes = await service.update_project(
        db, project, name=body.name, description=body.description
    )
    if changes:
        await record(
            db,
            "project.update",
            meta=meta,
            org_id=ctx.organization.id,
            actor_user_id=ctx.principal.user.id,
            resource_type="project",
            resource_id=project.id,
            details=changes,
        )
    return ProjectOut.model_validate(project)


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_project(
    project_id: uuid.UUID, ctx: DeleteProject, db: DbSession, meta: RequestMetaDep
) -> Response:
    project = await service.get_project(db, ctx.organization.id, project_id)
    await db.delete(project)
    await db.flush()
    await record(
        db,
        "project.delete",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="project",
        resource_id=project_id,
        details={"slug": project.slug},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
