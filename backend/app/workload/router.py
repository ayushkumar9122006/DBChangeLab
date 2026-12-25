"""Workload captures, their analysis, comparisons and query plans."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.redaction import redact_text
from dbchangelab_connectors.sdk.workload import PlanReport
from fastapi import APIRouter, Depends, Query, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, VaultDep, require_permission_detached
from app.connections.models import DatabaseConnection
from app.core.db import set_tenant_context
from app.core.deps import DatabaseDep, DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import InvalidInput, PermissionDenied
from app.core.pagination import Page, PageParams, page_params
from app.jobs import service as jobs
from app.jobs.models import JobKind
from app.jobs.router import DispatcherDep
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project
from app.workload import analysis, service
from app.workload.schemas import (
    CaptureOut,
    CaptureRequest,
    CaptureSummaryOut,
    ExplainRequest,
    WorkloadComparisonOut,
)

router = APIRouter(tags=["workload"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"

Read = Annotated[OrgContext, Depends(require_permission(Permission.WORKLOAD_READ))]
Capture = Annotated[OrgContext, Depends(require_permission_detached(Permission.WORKLOAD_CAPTURE))]


def _check(ctx: OrgContext, conn: DatabaseConnection, adapter: Adapter, capability: str) -> None:
    if conn.environment == "production" and not ctx.can(Permission.CONNECTION_MANAGE_PRODUCTION):
        raise PermissionDenied("Using a production connection needs an administrator.")
    if adapter.declared_capabilities.level(capability).value == "unsupported":
        raise InvalidInput(f"This is not available for {conn.adapter_id}.")


@router.post(
    PROJECT + "/workload-captures", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED
)
async def start_capture(
    project_id: uuid.UUID,
    body: CaptureRequest,
    ctx: Capture,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> JobOut:
    """Start a background job that reads the engine's statistics."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await limiter.hit(f"workload:org:{org_id}", settings.workload_rate_per_hour, 3600)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await connections.get_connection(db, org_id, project_id, body.connection_id)
        adapter = connections.resolve_adapter(runtime, conn.adapter_id)
        # SQLite keeps no query statistics, but its index definitions can still be captured.
        _check(ctx, conn, adapter, "index.analysis")
        job, created = await jobs.create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.WORKLOAD_CAPTURE.value,
            resource_type="connection", resource_id=conn.id, created_by=user_id, max_attempts=1,
            params={"label": body.label},
        )  # fmt: skip
        if created:
            await record(
                db, "workload.capture.request", meta=meta, org_id=org_id, actor_user_id=user_id,
                resource_type="connection", resource_id=conn.id, details={"job_id": str(job.id)},
            )  # fmt: skip
        out = JobOut.model_validate(job)
    if created:
        dispatcher.enqueue(job.id, org_id)
    return out


@router.post(PROJECT + "/connections/{connection_id}/explain", response_model=PlanReport)
async def explain(
    project_id: uuid.UUID,
    connection_id: uuid.UUID,
    body: ExplainRequest,
    ctx: Capture,
    database: DatabaseDep,
    vault: VaultDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> PlanReport:
    """Plan one SELECT without executing it. Neither the statement nor the plan is stored."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await limiter.hit(f"explain:org:{org_id}", settings.workload_rate_per_hour, 3600)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await connections.get_connection(db, org_id, project_id, connection_id)
        adapter = connections.resolve_adapter(runtime, conn.adapter_id)
        _check(ctx, conn, adapter, "plan.explain")
        secrets = await connections.load_secrets(db, vault, conn)
        config = connections.build_config(adapter, conn.config, dict(secrets))
        await record(
            db, "workload.explain", meta=meta, org_id=org_id, actor_user_id=user_id,
            resource_type="connection", resource_id=connection_id,
        )  # fmt: skip

    def plan(config: ConnectionConfig) -> PlanReport:
        with adapter.open(config, context=runtime.context) as session:
            report: PlanReport = session.explain(body.sql)  # type: ignore[attr-defined]
            return report

    # No internal-database transaction is open while the external server is contacted.
    try:
        return await runtime.run(lambda: plan(config))
    except AdapterError as exc:
        message = redact_text(exc.message, config.secret_values())
        raise InvalidInput(f"Could not explain: {message}") from None


@router.get(PROJECT + "/workload-captures", response_model=Page[CaptureSummaryOut])
async def list_captures(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[CaptureSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, cursor = await service.list_captures(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[CaptureSummaryOut](
        items=[CaptureSummaryOut.model_validate(i) for i in items], next_cursor=cursor
    )


@router.get(PROJECT + "/workload-captures/{capture_id}", response_model=CaptureOut)
async def get_capture(
    project_id: uuid.UUID, capture_id: uuid.UUID, ctx: Read, db: DbSession
) -> dict[str, Any]:
    capture = await service.get_capture(db, ctx.organization.id, project_id, capture_id)
    return {**capture, "recommendations": analysis.recommendations(capture)}


@router.get(PROJECT + "/workload-comparison", response_model=WorkloadComparisonOut)
async def compare_captures(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    base: Annotated[uuid.UUID, Query()],
    head: Annotated[uuid.UUID, Query()],
) -> dict[str, Any]:
    before = await service.get_capture(db, ctx.organization.id, project_id, base)
    after = await service.get_capture(db, ctx.organization.id, project_id, head)
    if before["engine"] != after["engine"]:
        raise InvalidInput("Captures of different engines cannot be compared.")
    if before["created_at"] > after["created_at"]:
        before, after = after, before
    return analysis.compare(before, after)
