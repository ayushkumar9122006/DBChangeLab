"""Stored migration analyses: immutable records of what was analysed, against what, and the
result. SQL text submitted for analysis is not stored, only its hash and the operations
read from it (names and types, never literal values)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class ChangeAnalysis(IdMixin, Base):
    __tablename__ = "change_analyses"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("database_connections.id", ondelete="CASCADE"), index=True
    )
    # The inputs the result was derived from; deleting one deletes the analysis.
    snapshot_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("schema_snapshots.id", ondelete="CASCADE"), index=True
    )
    scan_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("source_scans.id", ondelete="CASCADE"), index=True
    )
    graph_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("dependency_graphs.id", ondelete="CASCADE"), index=True
    )
    source_kind: Mapped[str] = mapped_column(String(16))  # repository | sql
    migration_path: Mapped[str | None] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    engine: Mapped[str] = mapped_column(String(64))
    server_version: Mapped[str | None] = mapped_column(String(128))
    analysis_version: Mapped[str] = mapped_column(String(32))
    risk_level: Mapped[str] = mapped_column(String(16))
    conclusive: Mapped[bool]
    finding_counts: Mapped[dict[str, int]] = mapped_column(JSONB)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
