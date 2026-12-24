"""Stored compatibility reports: immutable, and deleted with any scan or snapshot they were
derived from."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class CompatibilityReport(IdMixin, Base):
    __tablename__ = "compatibility_reports"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("database_connections.id", ondelete="CASCADE"), index=True
    )
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("schema_snapshots.id", ondelete="CASCADE"), index=True
    )
    source_kind: Mapped[str] = mapped_column(String(16))  # repository | sql
    migration_path: Mapped[str | None] = mapped_column(Text)
    content_sha256: Mapped[str] = mapped_column(String(64))
    engine: Mapped[str] = mapped_column(String(64))
    analysis_version: Mapped[str] = mapped_column(String(32))
    recommended: Mapped[str | None] = mapped_column(String(32))
    issue_count: Mapped[int]
    result: Mapped[dict[str, Any]] = mapped_column(JSONB)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CompatibilityReportScan(Base):
    """Which scans a report used. Deleting a scan removes the row, and a trigger then removes
    the report."""

    __tablename__ = "compatibility_report_scans"

    report_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("compatibility_reports.id", ondelete="CASCADE"), primary_key=True
    )
    scan_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_scans.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
