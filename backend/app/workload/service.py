from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.core.errors import NotFound
from app.workload.models import WorkloadCapture

KEEP = 50  # captures kept per connection


async def list_captures(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[WorkloadCapture], uuid.UUID | None]:  # fmt: skip
    stmt = (
        select(WorkloadCapture)
        .options(defer(WorkloadCapture.data))
        .where(WorkloadCapture.org_id == org_id, WorkloadCapture.project_id == project_id)
    )
    if cursor is not None:
        stmt = stmt.where(WorkloadCapture.id < cursor)
    rows = list((await db.scalars(stmt.order_by(WorkloadCapture.id.desc()).limit(limit + 1))).all())
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_capture(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, capture_id: uuid.UUID
) -> dict[str, Any]:
    row = await db.scalar(
        select(WorkloadCapture).where(
            WorkloadCapture.id == capture_id,
            WorkloadCapture.org_id == org_id,
            WorkloadCapture.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Workload capture not found.")
    summary = {
        name: getattr(row, name)
        for name in ("id", "connection_id", "label", "engine", "server_version", "stats_since",
                     "query_count", "created_at")
    }  # fmt: skip
    return {**summary, **row.data}
