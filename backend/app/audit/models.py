from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Index, String, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.models import Base, IdMixin


class AuditEvent(IdMixin, Base):
    """Append-only security audit trail.

    UPDATE and DELETE are revoked from the application role and blocked by a
    trigger. ``org_id`` intentionally has no foreign key: audit history must
    outlive the resources it describes.
    """

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_events_org_occurred", "org_id", "occurred_at"),)

    # Client-side defaults and eager_defaults=False: inserts need no RETURNING, so the
    # application role can write platform-level events (org_id NULL) it cannot read back.
    __mapper_args__ = {"eager_defaults": False}

    occurred_at: Mapped[datetime] = mapped_column(
        default=lambda: datetime.now(UTC), server_default=func.now()
    )
    org_id: Mapped[uuid.UUID | None]
    actor_user_id: Mapped[uuid.UUID | None]
    action: Mapped[str] = mapped_column(String(64))
    outcome: Mapped[str] = mapped_column(String(16))  # success | failure | denied
    resource_type: Mapped[str | None] = mapped_column(String(64))
    resource_id: Mapped[str | None] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    request_id: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default="{}")
