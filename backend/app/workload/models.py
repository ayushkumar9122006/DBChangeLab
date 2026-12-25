from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class WorkloadCapture(IdMixin, Base):
    """An immutable copy of the statistics an engine held at one moment."""

    __tablename__ = "workload_captures"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("database_connections.id", ondelete="CASCADE"), index=True
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("background_jobs.id", ondelete="SET NULL")
    )
    label: Mapped[str] = mapped_column(String(128))
    engine: Mapped[str] = mapped_column(String(64))
    server_version: Mapped[str] = mapped_column(String(128))
    stats_since: Mapped[str | None] = mapped_column(String(64))
    query_count: Mapped[int]
    data: Mapped[dict[str, Any]] = mapped_column(JSONB)  # queries, tables, indexes, limitations
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
