"""Data contracts: definitions, runs, comparisons and evidence reports."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, require_permission_detached
from app.contracts import evaluate, service
from app.contracts.schemas import (
    ComparisonOut,
    ContractDetailOut,
    ContractIn,
    ContractOut,
    RunOut,
    RunRequest,
    RunSummaryOut,
    VersionIn,
)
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

router = APIRouter(tags=["contracts"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"
CONTRACT = PROJECT + "/contracts/{contract_id}"

Read = Annotated[OrgContext, Depends(require_permission(Permission.CONTRACT_READ))]
Write = Annotated[OrgContext, Depends(require_permission(Permission.CONTRACT_WRITE))]
Run = Annotated[OrgContext, Depends(require_permission_detached(Permission.CONTRACT_RUN))]


@router.get(PROJECT + "/contracts", response_model=list[ContractOut])
async def list_contracts(
    project_id: uuid.UUID, ctx: Read, db: DbSession, archived: bool = False
) -> list[dict[str, Any]]:
    await get_project(db, ctx.organization.id, project_id)
    return await service.list_contracts(db, ctx.organization.id, project_id, archived=archived)


@router.post(
    PROJECT + "/contracts",
    response_model=ContractDetailOut,
    status_code=status.HTTP_201_CREATED,
)
async def create_contract(
    project_id: uuid.UUID, body: ContractIn, ctx: Write, db: DbSession, meta: RequestMetaDep
) -> dict[str, Any]:
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await get_project(db, org_id, project_id)
    contract_id = await service.create(db, org_id, project_id, user_id, body)
    await record(
        db, "contract.create", meta=meta, org_id=org_id, actor_user_id=user_id,
        resource_type="data_contract", resource_id=contract_id,
    )  # fmt: skip
    return await service.detail(db, org_id, project_id, contract_id)


@router.get(CONTRACT, response_model=ContractDetailOut)
async def get_contract(
    project_id: uuid.UUID, contract_id: uuid.UUID, ctx: Read, db: DbSession
) -> dict[str, Any]:
    return await service.detail(db, ctx.organization.id, project_id, contract_id)


@router.post(CONTRACT + "/versions", response_model=ContractDetailOut, status_code=201)
async def add_version(
    project_id: uuid.UUID,
    contract_id: uuid.UUID,
    body: VersionIn,
    ctx: Write,
    db: DbSession,
    meta: RequestMetaDep,
) -> dict[str, Any]:
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await service.revise(db, org_id, project_id, user_id, contract_id, body)
    await record(
        db, "contract.update", meta=meta, org_id=org_id, actor_user_id=user_id,
        resource_type="data_contract", resource_id=contract_id,
    )  # fmt: skip
    return await service.detail(db, org_id, project_id, contract_id)


@router.delete(CONTRACT, status_code=status.HTTP_204_NO_CONTENT)
async def archive_contract(
    project_id: uuid.UUID, contract_id: uuid.UUID, ctx: Write, db: DbSession, meta: RequestMetaDep
) -> None:
    """Archive: the contract stops running; its versions and past results are kept."""
    org_id = ctx.organization.id
    await service.archive(db, org_id, project_id, contract_id)
    await record(
        db, "contract.archive", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="data_contract", resource_id=contract_id,
    )  # fmt: skip


@router.post(
    PROJECT + "/contract-runs", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED
)
async def start_run(
    project_id: uuid.UUID,
    body: RunRequest,
    ctx: Run,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> JobOut:
    """Start a background job that runs the contracts read-only against the connection."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    await limiter.hit(f"contract-run:org:{org_id}", settings.contract_run_rate_per_hour, 3600)
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await connections.get_connection(db, org_id, project_id, body.connection_id)
        if conn.environment == "production" and not ctx.can(
            Permission.CONNECTION_MANAGE_PRODUCTION
        ):
            raise PermissionDenied("Running contracts on production needs an administrator.")
        adapter = connections.resolve_adapter(runtime, conn.adapter_id)
        if adapter.declared_capabilities.level("contracts.execute").value == "unsupported":
            raise InvalidInput(f"Data contracts are not available for {conn.adapter_id}.")
        active = {c.id for c, _ in await service.current_versions(db, org_id, project_id)}
        if not active:
            raise InvalidInput("The project has no active contracts.")
        if set(body.contract_ids) - active:
            raise InvalidInput("A chosen contract is not an active contract of the project.")
        job, created = await jobs.create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.CONTRACT_RUN.value,
            resource_type="connection", resource_id=conn.id, created_by=user_id, max_attempts=1,
            params={"contract_ids": [str(i) for i in body.contract_ids], "label": body.label,
                    "samples": body.samples},
        )  # fmt: skip
        if created:
            await record(
                db, "contract.run.request", meta=meta, org_id=org_id, actor_user_id=user_id,
                resource_type="connection", resource_id=conn.id, details={"job_id": str(job.id)},
            )  # fmt: skip
        out = JobOut.model_validate(job)
    if created:
        dispatcher.enqueue(job.id, org_id)
    return out


@router.get(PROJECT + "/contract-runs", response_model=Page[RunSummaryOut])
async def list_runs(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[RunSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    items, cursor = await service.list_runs(
        db, ctx.organization.id, project_id, limit=page.limit, cursor=page.cursor
    )
    return Page[RunSummaryOut](
        items=[RunSummaryOut.model_validate(i) for i in items], next_cursor=cursor
    )


@router.get(PROJECT + "/contract-comparison", response_model=ComparisonOut)
async def compare_runs(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    base: Annotated[uuid.UUID, Query()],
    head: Annotated[uuid.UUID, Query()],
) -> dict[str, Any]:
    """Before and after: the two runs may be on different connections of the same project."""
    before = await service.get_run(db, ctx.organization.id, project_id, base)
    after = await service.get_run(db, ctx.organization.id, project_id, head)
    return {
        "base": before,
        "head": after,
        "items": evaluate.compare(before.results, after.results),
    }


@router.get(PROJECT + "/contract-runs/{run_id}", response_model=RunOut)
async def get_run(project_id: uuid.UUID, run_id: uuid.UUID, ctx: Read, db: DbSession) -> RunOut:
    row = await service.get_run(db, ctx.organization.id, project_id, run_id)
    return RunOut.model_validate(row, from_attributes=True)


@router.get(PROJECT + "/contract-runs/{run_id}/report", response_class=Response)
async def get_report(
    project_id: uuid.UUID, run_id: uuid.UUID, ctx: Read, db: DbSession
) -> Response:
    row = await service.get_run(db, ctx.organization.id, project_id, run_id)
    run = RunOut.model_validate(row, from_attributes=True).model_dump(mode="json")
    return Response(evaluate.markdown(run), media_type="text/markdown; charset=utf-8")
