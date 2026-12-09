from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.audit import service
from app.audit.schemas import AuditEventOut
from app.auth.permissions import Permission
from app.core.deps import DbSession
from app.core.pagination import Page, PageParams, page_params
from app.organizations.deps import OrgContext, require_permission

router = APIRouter(prefix="/organizations/{org_id}/audit-events", tags=["audit"])

ReadAudit = Annotated[OrgContext, Depends(require_permission(Permission.AUDIT_READ))]


@router.get("", response_model=Page[AuditEventOut])
async def list_audit_events(
    ctx: ReadAudit, db: DbSession, page: Annotated[PageParams, Depends(page_params)]
) -> Page[AuditEventOut]:
    """Newest first."""
    items, next_cursor = await service.list_events(
        db, ctx.organization.id, limit=page.limit, cursor=page.cursor
    )
    return Page[AuditEventOut](
        items=[AuditEventOut.model_validate(e) for e in items], next_cursor=next_cursor
    )
