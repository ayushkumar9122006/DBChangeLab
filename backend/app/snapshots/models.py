"""Schema snapshots and their objects (historical, versioned per connection)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class SchemaSnapshot(IdMixin, Base):
    __tablename__ = "schema_snapshots"
    __table_args__ = (UniqueConstraint("connection_id", "version"),)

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
    version: Mapped[int]
    adapter_id: Mapped[str] = mapped_column(String(64))
    engine: Mapped[str] = mapped_column(String(64))
    server_version: Mapped[str] = mapped_column(String(128))
    fingerprint: Mapped[str] = mapped_column(String(64), index=True)
    fingerprint_algorithm: Mapped[str] = mapped_column(String(64))
    format_version: Mapped[int]
    complete: Mapped[bool]
    # None: the first one, or one that was not read completely and so cannot be compared.
    changed_from_previous: Mapped[bool | None]
    object_count: Mapped[int]
    kinds: Mapped[dict[str, int]] = mapped_column(JSONB)
    server: Mapped[dict[str, Any]] = mapped_column(JSONB)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB)
    canonicalization: Mapped[list[str]] = mapped_column(JSONB)
    warnings: Mapped[list[str]] = mapped_column(JSONB)
    limitations: Mapped[list[str]] = mapped_column(JSONB)
    adapter_version: Mapped[str] = mapped_column(String(32))
    sdk_version: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime]
    duration_ms: Mapped[float]
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SchemaObjectRecord(Base):
    __tablename__ = "schema_objects"
    __table_args__ = (
        Index("ix_schema_objects_parent", "snapshot_id", "parent_key"),
        Index("ix_schema_objects_kind", "snapshot_id", "kind"),
    )

    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("schema_snapshots.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(Text, primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("organizations.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(Text)
    path: Mapped[list[str]] = mapped_column(ARRAY(Text))
    parent_key: Mapped[str | None] = mapped_column(Text)
    origin: Mapped[str] = mapped_column(String(16))
    fingerprint: Mapped[str] = mapped_column(String(64))
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB)
    statistics: Mapped[dict[str, Any]] = mapped_column(JSONB)


class SnapshotSchedule(Base):
    """Take a snapshot of a connection every so often, to notice drift."""

    __tablename__ = "snapshot_schedules"
    __table_args__ = (
        CheckConstraint("interval_hours BETWEEN 1 AND 720", name="interval_range"),
        CheckConstraint("keep_versions BETWEEN 2 AND 1000", name="keep_range"),
    )

    connection_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("database_connections.id", ondelete="CASCADE"), primary_key=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    interval_hours: Mapped[int]
    next_run_at: Mapped[datetime] = mapped_column(index=True)
    last_run_at: Mapped[datetime | None]
    alert_email: Mapped[bool] = mapped_column(default=False, server_default="false")
    # The whole address is encrypted; the host alone is kept to show where alerts go.
    webhook_key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("org_data_keys.id"))
    webhook_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary)
    webhook_host: Mapped[str | None] = mapped_column(String(255))
    keep_versions: Mapped[int | None]
    last_alert_at: Mapped[datetime | None]
    last_alert_error: Mapped[str | None] = mapped_column(String(200))
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
