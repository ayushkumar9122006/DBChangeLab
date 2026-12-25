"""Per-organization resource quotas."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import QuotaExceeded


async def enforce_quota(
    db: AsyncSession, setting: str, scope: uuid.UUID, column: Any, *criteria: Any
) -> None:
    """Refuse to create one more ``column`` row when ``setting`` is already reached.

    A transaction lock per quota and scope stops concurrent requests from passing together.
    """
    settings: Settings = db.info["settings"]
    limit: int = getattr(settings, setting)
    await db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"{setting}:{scope}"},
    )
    used = await db.scalar(select(func.count(column)).where(*criteria))
    if (used or 0) >= limit:
        raise QuotaExceeded(
            f"The limit of {limit} is reached ({setting}).",
            extra={"limit": limit, "quota": setting},
        )
