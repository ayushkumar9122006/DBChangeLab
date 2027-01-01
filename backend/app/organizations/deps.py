"""Organization context resolution and permission enforcement."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import select

from app.audit.service import Outcome, record_detached
from app.auth.deps import CurrentPrincipal, Principal, current_principal, signed_in
from app.auth.permissions import Permission, Role, has_permission
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RequestMetaDep, SettingsDep
from app.core.errors import MfaSetupRequired, NotFound, PermissionDenied
from app.organizations.models import Membership, Organization


@dataclass(frozen=True)
class OrgContext:
    principal: Principal
    organization: Organization
    role: Role

    def can(self, permission: Permission) -> bool:
        return has_permission(self.role, permission)


async def org_context(org_id: uuid.UUID, principal: CurrentPrincipal, db: DbSession) -> OrgContext:
    """Resolve the organization for the current user.

    Non-members get 404 (not 403) so that organization ids cannot be probed.
    """
    await set_tenant_context(db, user_id=principal.user.id, org_id=org_id)
    row = (
        await db.execute(
            select(Organization, Membership.role)
            .join(Membership, Membership.org_id == Organization.id)
            .where(Organization.id == org_id, Membership.user_id == principal.user.id)
        )
    ).first()
    if row is None:
        raise NotFound("Organization not found.")
    organization, role = row
    if organization.require_mfa and principal.user.totp_enabled_at is None:
        raise MfaSetupRequired(
            "This organization requires two-factor authentication. "
            "Turn it on in your account settings."
        )
    return OrgContext(principal=principal, organization=organization, role=Role(role))


def require_permission(permission: Permission) -> Callable[..., Awaitable[OrgContext]]:
    async def dependency(
        ctx: Annotated[OrgContext, Depends(org_context)],
        database: DatabaseDep,
        meta: RequestMetaDep,
    ) -> OrgContext:
        if not ctx.can(permission):
            await record_detached(
                database,
                "authz.denied",
                outcome=Outcome.DENIED,
                meta=meta,
                org_id=ctx.organization.id,
                actor_user_id=ctx.principal.user.id,
                details={"permission": permission.value, "role": ctx.role.value},
            )
            raise PermissionDenied(f"Missing permission '{permission.value}'.")
        return ctx

    dependency.__dbcl_permission__ = permission  # type: ignore[attr-defined]
    return dependency


def require_permission_detached(
    permission: Permission,
) -> Callable[..., Awaitable[OrgContext]]:
    """Like ``require_permission`` but in its own short transaction.

    Used by endpoints that contact external databases: no transaction on the internal
    database stays open while waiting for a remote server.
    """

    async def dependency(
        org_id: uuid.UUID,
        request: Request,
        database: DatabaseDep,
        settings: SettingsDep,
        meta: RequestMetaDep,
    ) -> OrgContext:
        async with database.sessionmaker() as db, db.begin():
            principal = await current_principal(await signed_in(request, db, settings), settings)
            ctx = await org_context(org_id, principal, db)
        if not ctx.can(permission):
            await record_detached(
                database,
                "authz.denied",
                outcome=Outcome.DENIED,
                meta=meta,
                org_id=ctx.organization.id,
                actor_user_id=ctx.principal.user.id,
                details={"permission": permission.value, "role": ctx.role.value},
            )
            raise PermissionDenied(f"Missing permission '{permission.value}'.")
        return ctx

    dependency.__dbcl_permission__ = permission  # type: ignore[attr-defined]
    return dependency
