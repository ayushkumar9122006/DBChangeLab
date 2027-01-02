"""Experiments: authorise, run, read and report."""

from __future__ import annotations

import uuid
from typing import Annotated

from dbchangelab_connectors.sdk import rehearsal
from dbchangelab_connectors.sdk.experiment import ExperimentRefused, ExperimentSpec, validate
from dbchangelab_connectors.sdk.rehearsal import RehearsalSpec
from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, require_permission_detached
from app.connections.runner import ConnectorRuntime
from app.core.config import Settings
from app.core.db import Database, set_tenant_context
from app.core.deps import (
    DatabaseDep,
    DbSession,
    RateLimiterDep,
    RequestMeta,
    RequestMetaDep,
    SettingsDep,
)
from app.core.errors import Conflict, InvalidInput, NotFound
from app.core.pagination import Page, PageParams, page_params
from app.core.ratelimit import RateLimiter
from app.experiments import report
from app.experiments.models import Experiment
from app.experiments.schemas import (
    ExperimentOut,
    ExperimentRequest,
    ExperimentSummaryOut,
    RehearsalOut,
    RehearsalRequest,
)
from app.jobs import service as jobs
from app.jobs.dispatch import JobDispatcher
from app.jobs.models import FINAL_STATUSES, BackgroundJob, JobKind
from app.jobs.router import DispatcherDep
from app.jobs.schemas import JobOut
from app.organizations.deps import OrgContext, require_permission
from app.projects.service import get_project

router = APIRouter(tags=["experiments"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"
ENVIRONMENTS = ("development", "test")
DIALECTS = {"postgresql": "postgres", "mysql": "mysql", "mariadb": "mysql", "sqlite": "sqlite"}

Read = Annotated[OrgContext, Depends(require_permission(Permission.EXPERIMENT_READ))]
Run = Annotated[OrgContext, Depends(require_permission_detached(Permission.EXPERIMENT_RUN))]


async def _start(
    project_id: uuid.UUID,
    kind: str,
    body: ExperimentRequest | RehearsalRequest,
    ctx: OrgContext,
    database: Database,
    dispatcher: JobDispatcher,
    runtime: ConnectorRuntime,
    limiter: RateLimiter,
    settings: Settings,
    meta: RequestMeta,
) -> JobOut:
    """Checks, records and queues an experiment or a rehearsal."""
    org_id, user_id = ctx.organization.id, ctx.principal.user.id
    if not body.authorized:
        raise InvalidInput(f"A {kind} needs your explicit authorisation.")
    await limiter.hit(f"experiment:org:{org_id}", settings.experiment_rate_per_hour, 3600)
    capability = "failure.injection" if kind == "rehearsal" else "experiment.isolation"
    async with database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, user_id=user_id, org_id=org_id)
        conn = await connections.get_connection(db, org_id, project_id, body.connection_id)
        if conn.environment not in ENVIRONMENTS:
            raise InvalidInput(
                "Experiments and rehearsals run only on development or test connections, never "
                "on staging or production."
            )
        adapter = connections.resolve_adapter(runtime, conn.adapter_id)
        dialect = DIALECTS.get(conn.adapter_id)
        if (
            dialect is None
            or adapter.declared_capabilities.level(capability).value == "unsupported"
        ):
            raise InvalidInput(
                f"A {kind} cannot be conducted safely on {conn.adapter_id}: no isolation "
                "method is implemented."
            )
        spec: ExperimentSpec | RehearsalSpec
        try:
            if isinstance(body, RehearsalRequest):
                spec = RehearsalSpec.model_validate(
                    body.model_dump(exclude={"connection_id", "label", "authorized"})
                )
                rehearsal.validate(spec, dialect)
            else:
                spec = ExperimentSpec(
                    change=body.change, queries=body.queries, iterations=body.iterations,
                    generate=body.generate,
                )  # fmt: skip
                validate(spec, dialect)
        except ExperimentRefused as exc:
            raise InvalidInput(exc.message) from None
        active = select(func.count()).select_from(BackgroundJob).where(
            BackgroundJob.org_id == org_id,
            BackgroundJob.kind == JobKind.EXPERIMENT_RUN.value,
            BackgroundJob.status.not_in(list(FINAL_STATUSES)),
        )  # fmt: skip
        if (await db.scalar(active) or 0) >= settings.experiment_max_concurrent:
            raise Conflict("Too many experiments are running. Wait for one to finish.")
        job, created = await jobs.create_job(
            db, org_id=org_id, project_id=project_id, kind=JobKind.EXPERIMENT_RUN.value,
            resource_type="connection", resource_id=conn.id, created_by=user_id, max_attempts=1,
            params={},
        )  # fmt: skip
        if not created:
            raise Conflict("An experiment or rehearsal is already running on this connection.")
        row = Experiment(
            org_id=org_id, project_id=project_id, connection_id=conn.id, job_id=job.id,
            kind=kind, label=body.label, status="pending", spec=spec.model_dump(mode="json"),
            sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", cleaned=False, created_by=user_id,
        )  # fmt: skip
        db.add(row)
        await db.flush()
        await record(
            db, f"{kind}.authorize", meta=meta, org_id=org_id, actor_user_id=user_id,
            resource_type="experiment", resource_id=row.id,
            details={"connection_id": str(conn.id)},
        )  # fmt: skip
        out = JobOut.model_validate(job)
    dispatcher.enqueue(job.id, org_id)
    return out


@router.post(PROJECT + "/experiments", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def start_experiment(
    project_id: uuid.UUID,
    body: ExperimentRequest,
    ctx: Run,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> JobOut:
    """Start an experiment on a disposable copy of a development or test database."""
    return await _start(
        project_id, "experiment", body, ctx, database, dispatcher, runtime, limiter, settings, meta
    )


@router.post(PROJECT + "/rehearsals", response_model=JobOut, status_code=status.HTTP_202_ACCEPTED)
async def start_rehearsal(
    project_id: uuid.UUID,
    body: RehearsalRequest,
    ctx: Run,
    database: DatabaseDep,
    dispatcher: DispatcherDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> JobOut:
    """Rehearse a failure on disposable copies of a development or test database."""
    return await _start(
        project_id, "rehearsal", body, ctx, database, dispatcher, runtime, limiter, settings, meta
    )


async def _settle(db: DbSession, rows: list[Experiment]) -> None:
    """A job cancelled before a worker took it never reaches the experiment."""
    pending = {r.job_id: r for r in rows if r.status == "pending" and r.job_id}
    if not pending:
        return
    ended = await db.scalars(
        select(BackgroundJob).where(
            BackgroundJob.id.in_(pending), BackgroundJob.status.in_(list(FINAL_STATUSES))
        )
    )
    for job in ended:
        row = pending[job.id]
        row.status = "cancelled" if job.status == "cancelled" else "failed"
        row.finished_at = job.finished_at
        # Only a job that never started is certain to have created nothing.
        row.cleaned = job.attempts == 0


async def _get(
    db: DbSession, org_id: uuid.UUID, project_id: uuid.UUID, experiment_id: uuid.UUID, kind: str
) -> Experiment:
    row = await db.scalar(
        select(Experiment).where(
            Experiment.id == experiment_id,
            Experiment.org_id == org_id,
            Experiment.project_id == project_id,
            Experiment.kind == kind,
        )
    )
    if row is None:
        raise NotFound(f"{kind.capitalize()} not found.")
    await _settle(db, [row])
    return row


async def _list(
    db: DbSession, org_id: uuid.UUID, project_id: uuid.UUID, page: PageParams, kind: str
) -> Page[ExperimentSummaryOut]:
    await get_project(db, org_id, project_id)
    stmt = select(Experiment).where(
        Experiment.org_id == org_id, Experiment.project_id == project_id, Experiment.kind == kind
    )
    if page.cursor is not None:
        stmt = stmt.where(Experiment.id < page.cursor)
    rows = list(await db.scalars(stmt.order_by(Experiment.id.desc()).limit(page.limit + 1)))
    cursor = rows[page.limit - 1].id if len(rows) > page.limit else None
    await _settle(db, rows)
    return Page[ExperimentSummaryOut](
        items=[ExperimentSummaryOut.model_validate(r) for r in rows[: page.limit]],
        next_cursor=cursor,
    )


@router.get(PROJECT + "/experiments", response_model=Page[ExperimentSummaryOut])
async def list_experiments(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[ExperimentSummaryOut]:
    return await _list(db, ctx.organization.id, project_id, page, "experiment")


@router.get(PROJECT + "/rehearsals", response_model=Page[ExperimentSummaryOut])
async def list_rehearsals(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[ExperimentSummaryOut]:
    return await _list(db, ctx.organization.id, project_id, page, "rehearsal")


@router.get(PROJECT + "/experiments/{experiment_id}", response_model=ExperimentOut)
async def get_experiment(
    project_id: uuid.UUID, experiment_id: uuid.UUID, ctx: Read, db: DbSession
) -> ExperimentOut:
    row = await _get(db, ctx.organization.id, project_id, experiment_id, "experiment")
    return ExperimentOut.model_validate(row, from_attributes=True)


@router.get(PROJECT + "/rehearsals/{rehearsal_id}", response_model=RehearsalOut)
async def get_rehearsal(
    project_id: uuid.UUID, rehearsal_id: uuid.UUID, ctx: Read, db: DbSession
) -> RehearsalOut:
    row = await _get(db, ctx.organization.id, project_id, rehearsal_id, "rehearsal")
    return RehearsalOut.model_validate(row, from_attributes=True)


def _markdown(text: str) -> Response:
    return Response(text, media_type="text/markdown; charset=utf-8")


@router.get(PROJECT + "/experiments/{experiment_id}/report", response_class=Response)
async def get_report(
    project_id: uuid.UUID, experiment_id: uuid.UUID, ctx: Read, db: DbSession
) -> Response:
    row = await _get(db, ctx.organization.id, project_id, experiment_id, "experiment")
    out = ExperimentOut.model_validate(row, from_attributes=True)
    return _markdown(report.markdown(out.model_dump(mode="json")))


@router.get(PROJECT + "/rehearsals/{rehearsal_id}/report", response_class=Response)
async def get_rehearsal_report(
    project_id: uuid.UUID, rehearsal_id: uuid.UUID, ctx: Read, db: DbSession
) -> Response:
    row = await _get(db, ctx.organization.id, project_id, rehearsal_id, "rehearsal")
    out = RehearsalOut.model_validate(row, from_attributes=True)
    return _markdown(report.rehearsal_markdown(out.model_dump(mode="json")))
