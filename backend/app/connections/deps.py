"""Dependencies for connection endpoints."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import Depends, Request

from app.audit.service import Outcome, record_detached
from app.auth.deps import current_principal
from app.auth.permissions import Permission
from app.connections.runner import ConnectorRuntime
from app.core.deps import DatabaseDep, RequestMetaDep, SettingsDep
from app.core.errors import PermissionDenied
from app.organizations.deps import OrgContext, org_context
from app.vault.service import Vault


def get_runtime(request: Request) -> ConnectorRuntime:
    runtime: ConnectorRuntime = request.app.state.connector_runtime
    return runtime


def get_vault(request: Request) -> Vault:
    vault: Vault = request.app.state.vault
    return vault


RuntimeDep = Annotated[ConnectorRuntime, Depends(get_runtime)]
VaultDep = Annotated[Vault, Depends(get_vault)]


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
            principal = await current_principal(request, db, settings)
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
