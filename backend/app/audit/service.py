"""Audit trail recording and querying."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.models import AuditEvent
from app.core.db import Database, set_tenant_context
from app.core.deps import RequestMeta
from app.core.redaction import redact
from app.observability.logging import get_logger

log = get_logger(__name__)


class Outcome(StrEnum):
    SUCCESS = "success"
    FAILURE = "failure"
    DENIED = "denied"


def _event(
    action: str,
    outcome: Outcome,
    meta: RequestMeta | None,
    org_id: uuid.UUID | None,
    actor_user_id: uuid.UUID | None,
    resource_type: str | None,
    resource_id: str | uuid.UUID | None,
    details: dict[str, Any] | None,
) -> AuditEvent:
    return AuditEvent(
        action=action,
        outcome=outcome.value,
        org_id=org_id,
        actor_user_id=actor_user_id,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        ip_address=meta.ip_address if meta else None,
        user_agent=meta.user_agent if meta else None,
        request_id=meta.request_id if meta else None,
        details=redact(details or {}),
    )


async def record(
    db: AsyncSession,
    action: str,
    *,
    outcome: Outcome = Outcome.SUCCESS,
    meta: RequestMeta | None = None,
    org_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Record an event inside the caller's transaction (commits or rolls back with it)."""
    db.add(
        _event(action, outcome, meta, org_id, actor_user_id, resource_type, resource_id, details)
    )
    await db.flush()


async def record_detached(
    database: Database,
    action: str,
    *,
    outcome: Outcome,
    meta: RequestMeta | None = None,
    org_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: str | uuid.UUID | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Record an event in its own transaction.

    Used for failures and denials, whose request transaction is rolled back.
    Audit failures are logged, never raised, so they cannot mask the original error.
    """
    try:
        async for session in database.session():
            await set_tenant_context(session, user_id=actor_user_id, org_id=org_id)
            session.add(
                _event(
                    action,
                    outcome,
                    meta,
                    org_id,
                    actor_user_id,
                    resource_type,
                    resource_id,
                    details,
                )
            )
    except Exception:
        log.exception("audit_record_failed", action=action)


async def list_events(
    db: AsyncSession, org_id: uuid.UUID, *, limit: int, cursor: uuid.UUID | None
) -> tuple[list[AuditEvent], uuid.UUID | None]:
    stmt = select(AuditEvent).where(AuditEvent.org_id == org_id)
    if cursor is not None:
        stmt = stmt.where(AuditEvent.id < cursor)
    rows = list((await db.scalars(stmt.order_by(AuditEvent.id.desc()).limit(limit + 1))).all())
    next_cursor = rows[limit - 1].id if len(rows) > limit else None
    return rows[:limit], next_cursor
