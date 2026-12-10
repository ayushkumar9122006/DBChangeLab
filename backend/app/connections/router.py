from __future__ import annotations

import uuid
from typing import Annotated

from dbchangelab_connectors import SDK_VERSION
from dbchangelab_connectors.verified import verified_capabilities, verified_versions
from fastapi import APIRouter, Depends, Response, status

from app.audit.service import Outcome, record
from app.auth.deps import CurrentPrincipal
from app.auth.permissions import Permission
from app.connections import service
from app.connections.deps import RuntimeDep, VaultDep, require_permission_detached
from app.connections.models import EnvironmentClass
from app.connections.schemas import (
    AdapterList,
    AdapterOut,
    ConnectionCreate,
    ConnectionOut,
    ConnectionTestOut,
    ConnectionUpdate,
    UnsavedConnectionTest,
)
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import PermissionDenied
from app.core.pagination import Page, PageParams, page_params
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project

router = APIRouter(tags=["connections"])
PREFIX = "/organizations/{org_id}/projects/{project_id}/connections"

ReadConnections = Annotated[OrgContext, Depends(require_permission(Permission.CONNECTION_READ))]
ManageConnections = Annotated[OrgContext, Depends(require_permission(Permission.CONNECTION_MANAGE))]
TestConnections = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.CONNECTION_TEST))
]
TestUnsaved = Annotated[
    OrgContext, Depends(require_permission_detached(Permission.CONNECTION_MANAGE))
]


def _check_production(ctx: OrgContext, *environments: str | None) -> None:
    if EnvironmentClass.PRODUCTION.value in environments and not ctx.can(
        Permission.CONNECTION_MANAGE_PRODUCTION
    ):
        raise PermissionDenied(
            f"Missing permission '{Permission.CONNECTION_MANAGE_PRODUCTION.value}' for "
            "connections classified as production."
        )


@router.get("/adapters", response_model=AdapterList)
async def list_adapters(_: CurrentPrincipal, runtime: RuntimeDep) -> AdapterList:
    items: list[AdapterOut] = []
    for reg in runtime.registry.all():
        adapter = reg.adapter
        disabled = runtime.disabled_reason(reg.id)
        items.append(
            AdapterOut(
                id=reg.id,
                status=reg.status,
                unavailable_reason=reg.reason,
                display_name=adapter.info.display_name if adapter else None,
                family=adapter.info.family.value if adapter else None,
                engine=adapter.info.engine if adapter else None,
                description=adapter.info.description if adapter else None,
                documentation_url=adapter.info.documentation_url if adapter else None,
                query_languages=adapter.info.query_languages if adapter else [],
                driver=adapter.info.driver.model_dump() if adapter else None,
                config_schema=adapter.config_model.form_schema() if adapter else None,
                secret_fields=sorted(adapter.config_model.secret_field_names()) if adapter else [],
                capabilities=service.capabilities_out(
                    adapter.declared_capabilities if adapter else None,
                    verified_capabilities(reg.id),
                ),
                verified_versions=verified_versions(reg.id),
                enabled=adapter is not None and disabled is None,
                disabled_reason=disabled,
            )
        )
    return AdapterList(sdk_version=SDK_VERSION, items=items)


@router.get(PREFIX, response_model=Page[ConnectionOut])
async def list_connections(
    project_id: uuid.UUID,
    ctx: ReadConnections,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[ConnectionOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, next_cursor = await service.list_connections(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[ConnectionOut](
        items=[ConnectionOut.model_validate(c) for c in items], next_cursor=next_cursor
    )


@router.post(PREFIX, status_code=status.HTTP_201_CREATED, response_model=ConnectionOut)
async def create_connection(
    project_id: uuid.UUID,
    body: ConnectionCreate,
    ctx: ManageConnections,
    db: DbSession,
    vault: VaultDep,
    runtime: RuntimeDep,
    meta: RequestMetaDep,
) -> ConnectionOut:
    _check_production(ctx, body.environment.value)
    await get_project(db, ctx.organization.id, project_id)
    conn = await service.create_connection(
        db,
        vault,
        runtime,
        org_id=ctx.organization.id,
        project_id=project_id,
        name=body.name,
        adapter_id=body.adapter_id,
        environment=body.environment,
        config=body.config,
        secrets=body.secrets,
        created_by=ctx.principal.user.id,
    )
    await record(
        db,
        "connection.create",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="connection",
        resource_id=conn.id,
        details={
            "project_id": str(project_id),
            "adapter_id": conn.adapter_id,
            "environment": conn.environment,
            "write_only_fields": conn.secret_fields,
        },
    )
    await db.refresh(conn)
    return ConnectionOut.model_validate(conn)


@router.get(PREFIX + "/{connection_id}", response_model=ConnectionOut)
async def get_connection(
    project_id: uuid.UUID, connection_id: uuid.UUID, ctx: ReadConnections, db: DbSession
) -> ConnectionOut:
    conn = await service.get_connection(db, ctx.organization.id, project_id, connection_id)
    return ConnectionOut.model_validate(conn)


@router.patch(PREFIX + "/{connection_id}", response_model=ConnectionOut)
async def update_connection(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    body: ConnectionUpdate,
    ctx: ManageConnections,
    db: DbSession,
    vault: VaultDep,
    runtime: RuntimeDep,
    meta: RequestMetaDep,
) -> ConnectionOut:
    conn = await service.get_connection(db, ctx.organization.id, project_id, connection_id)
    _check_production(ctx, conn.environment, body.environment.value if body.environment else None)
    changes = await service.update_connection(
        db,
        vault,
        runtime,
        conn,
        name=body.name,
        environment=body.environment,
        config=body.config,
        secrets=body.secrets,
    )
    if changes:
        await record(
            db,
            "connection.update",
            meta=meta,
            org_id=ctx.organization.id,
            actor_user_id=ctx.principal.user.id,
            resource_type="connection",
            resource_id=conn.id,
            details=changes,
        )
        await db.refresh(conn)
    return ConnectionOut.model_validate(conn)


@router.delete(PREFIX + "/{connection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_connection(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    ctx: ManageConnections,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    conn = await service.get_connection(db, ctx.organization.id, project_id, connection_id)
    _check_production(ctx, conn.environment)
    await db.delete(conn)
    await db.flush()
    await record(
        db,
        "connection.delete",
        meta=meta,
        org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id,
        resource_type="connection",
        resource_id=connection_id,
        details={"name": conn.name, "adapter_id": conn.adapter_id},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _rate_limit(limiter: RateLimiterDep, settings: SettingsDep, ctx: OrgContext) -> None:
    per_minute = settings.connection_test_rate_per_minute
    await limiter.hit(f"conn-test:org:{ctx.organization.id}", per_minute, 60)
    await limiter.hit(f"conn-test:user:{ctx.principal.user.id}", per_minute, 60)


@router.post(PREFIX + "/{connection_id}/test", response_model=ConnectionTestOut)
async def test_saved_connection(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    ctx: TestConnections,
    database: DatabaseDep,
    vault: VaultDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> ConnectionTestOut:
    await _rate_limit(limiter, settings, ctx)
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await service.get_connection(db, org_id, project_id, connection_id)
        adapter = service.resolve_adapter(runtime, conn.adapter_id)
        secrets = await service.load_secrets(db, vault, conn)
        config = service.build_config(adapter, conn.config, dict(secrets))
    # No internal-database transaction is open while the external server is contacted.
    result = service.test_out(await runtime.test(adapter, config))
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await service.get_connection(db, org_id, project_id, connection_id)
        service.record_test(conn, result)
        await record(
            db,
            "connection.test",
            outcome=Outcome.SUCCESS if result.ok else Outcome.FAILURE,
            meta=meta,
            org_id=org_id,
            actor_user_id=user_id,
            resource_type="connection",
            resource_id=connection_id,
            details={"ok": result.ok, "error": (result.error or {}).get("category")},
        )
    return result


@router.post("/organizations/{org_id}/connections/test", response_model=ConnectionTestOut)
async def test_unsaved_connection(
    body: UnsavedConnectionTest,
    ctx: TestUnsaved,
    database: DatabaseDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> ConnectionTestOut:
    """Test connection settings before saving them. Nothing is stored except an audit event."""
    await _rate_limit(limiter, settings, ctx)
    adapter = service.resolve_adapter(runtime, body.adapter_id)
    config = service.build_config(adapter, body.config, dict(body.secrets))
    result = service.test_out(await runtime.test(adapter, config))
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=ctx.principal.user.id, org_id=ctx.organization.id)
        await record(
            db,
            "connection.test_unsaved",
            outcome=Outcome.SUCCESS if result.ok else Outcome.FAILURE,
            meta=meta,
            org_id=ctx.organization.id,
            actor_user_id=ctx.principal.user.id,
            resource_type="adapter",
            resource_id=body.adapter_id,
            details={"ok": result.ok, "error": (result.error or {}).get("category")},
        )
    return result
