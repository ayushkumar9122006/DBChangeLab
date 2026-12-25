from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Conflict, NotFound
from app.core.quotas import enforce_quota
from app.core.text import slug_with_suffix, slugify
from app.projects.models import Project


async def list_projects(
    db: AsyncSession, org_id: uuid.UUID, *, limit: int, cursor: uuid.UUID | None
) -> tuple[list[Project], uuid.UUID | None]:
    stmt = select(Project).where(Project.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(Project.id > cursor)
    rows = list((await db.scalars(stmt.order_by(Project.id).limit(limit + 1))).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor


async def get_project(db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID) -> Project:
    project = await db.scalar(
        select(Project).where(Project.id == project_id, Project.org_id == org_id)
    )
    if project is None:
        raise NotFound("Project not found.")
    return project


async def create_project(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    name: str,
    slug: str | None,
    description: str,
    created_by: uuid.UUID,
) -> Project:
    await enforce_quota(db, "quota_projects_per_org", org_id, Project.id, Project.org_id == org_id)
    explicit = slug is not None
    candidate = slug or slugify(name)
    for _attempt in range(5):
        project = Project(
            org_id=org_id, name=name, slug=candidate, description=description, created_by=created_by
        )
        try:
            async with db.begin_nested():
                db.add(project)
                await db.flush()
            await db.refresh(project)
            return project
        except IntegrityError as exc:
            if explicit:
                raise Conflict(
                    f"Project slug '{candidate}' already exists in this organization."
                ) from exc
            candidate = slug_with_suffix(slugify(name))
    raise Conflict("Could not allocate a unique project slug.")  # pragma: no cover


async def update_project(
    db: AsyncSession, project: Project, *, name: str | None, description: str | None
) -> dict[str, object]:
    changes: dict[str, object] = {}
    if name is not None and name != project.name:
        changes["name"] = {"from": project.name, "to": name}
        project.name = name
    if description is not None and description != project.description:
        changes["description"] = "changed"
        project.description = description
    await db.flush()
    await db.refresh(project)
    return changes
