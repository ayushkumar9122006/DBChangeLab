"""Evidence-grounded assistant and the duration baseline."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select

from app.assistant import duration, explain
from app.assistant.evidence import Evidence, digest, retrieve
from app.assistant.evidence import select as select_evidence
from app.assistant.provider import PROMPT_VERSION, AnthropicProvider, Provider
from app.assistant.schemas import (
    AnswerOut,
    AnswerStatementOut,
    AssistantQuestion,
    AssistantSettings,
    AssistantStatusOut,
    ChangeQuestion,
    CitedEvidenceOut,
    DurationModelOut,
    ProvenanceOut,
)
from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, VaultDep
from app.core.config import Settings
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import Conflict
from app.organizations.deps import OrgContext, require_permission
from app.passports import document as passport_document
from app.projects.service import get_project
from app.verification.models import Verification

router = APIRouter(tags=["assistant"])
ORG = "/organizations/{org_id}"
PROJECT = ORG + "/projects/{project_id}"
MAX_SAMPLES = 200

Use = Annotated[OrgContext, Depends(require_permission(Permission.ASSISTANT_USE))]
Ask = Annotated[OrgContext, Depends(require_permission(Permission.ASSISTANT_ASK))]
Manage = Annotated[OrgContext, Depends(require_permission(Permission.ORG_UPDATE))]


def get_provider(request: Request, settings: SettingsDep) -> Provider | None:
    override: Provider | None = getattr(request.app.state, "ai_provider", None)
    if override is not None:
        return override
    key = settings.anthropic_api_key
    if key is None or not key.get_secret_value():  # Compose passes an empty string
        return None
    return AnthropicProvider(key.get_secret_value(), settings.ai_model)


ProviderDep = Annotated[Provider | None, Depends(get_provider)]


def _status(ctx: OrgContext, provider: Provider | None, settings: Settings) -> AssistantStatusOut:
    return AssistantStatusOut(
        provider_configured=provider is not None,
        enabled=ctx.organization.ai_enabled,
        model=settings.ai_model if provider is not None else None,
    )


@router.get(ORG + "/assistant", response_model=AssistantStatusOut)
async def assistant_status(
    ctx: Use, provider: ProviderDep, settings: SettingsDep
) -> AssistantStatusOut:
    return _status(ctx, provider, settings)


@router.patch(ORG + "/assistant", response_model=AssistantStatusOut)
async def update_assistant(
    body: AssistantSettings,
    ctx: Manage,
    db: DbSession,
    provider: ProviderDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> AssistantStatusOut:
    """Lets this organization's evidence be sent to the model provider, or stops it."""
    ctx.organization.ai_enabled = body.enabled
    await db.flush()
    await record(
        db, "assistant.settings", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="organization",
        resource_id=ctx.organization.id, details={"enabled": body.enabled},
    )  # fmt: skip
    return _status(ctx, provider, settings)


async def _context(
    db: DbSession,
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    analysis_id: uuid.UUID,
    runtime: RuntimeDep,
    vault: VaultDep,
) -> list[Evidence]:
    await get_project(db, org_id, project_id)
    _, connection, content = await passport_document.build(
        db, org_id, project_id, analysis_id, runtime.registry
    )
    secrets = [v for v in (await connections.load_secrets(db, vault, connection)).values() if v]
    return retrieve(passport_document.redact(content, secrets))


def _answer(
    statements: list[explain.Statement],
    items: list[Evidence],
    total: int,
    model: str | None,
) -> AnswerOut:
    cited = {e for s in statements for e in s.evidence}
    return AnswerOut(
        statements=[AnswerStatementOut.model_validate(s) for s in statements],
        evidence=[CitedEvidenceOut.model_validate(i) for i in items if i.id in cited],
        provenance=ProvenanceOut(
            source="model" if model else "rules",
            model=model,
            prompt_version=PROMPT_VERSION if model else None,
            evidence_sha256=digest(items),
            evidence_items=len(items),
            evidence_omitted=total - len(items),
        ),
    )


@router.post(PROJECT + "/assistant/explain", response_model=AnswerOut)
async def explain_change(
    project_id: uuid.UUID,
    body: ChangeQuestion,
    ctx: Use,
    db: DbSession,
    runtime: RuntimeDep,
    vault: VaultDep,
) -> AnswerOut:
    """Built from stored evidence by rules. Nothing leaves the server."""
    items = await _context(db, ctx.organization.id, project_id, body.analysis_id, runtime, vault)
    return _answer(explain.explain(body.topic, items), items, len(items), None)


@router.post(PROJECT + "/assistant/ask", response_model=AnswerOut)
async def ask(
    project_id: uuid.UUID,
    body: AssistantQuestion,
    ctx: Ask,
    db: DbSession,
    runtime: RuntimeDep,
    vault: VaultDep,
    provider: ProviderDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> AnswerOut:
    """Sends the question and the change's evidence to the configured model."""
    org_id = ctx.organization.id
    if provider is None:
        raise Conflict("No AI provider is configured on this server.")
    if not ctx.organization.ai_enabled:
        raise Conflict("AI questions are turned off for this organization.")
    await limiter.hit(f"assistant:org:{org_id}", settings.assistant_rate_per_hour, 3600)
    found = await _context(db, org_id, project_id, body.analysis_id, runtime, vault)
    items = select_evidence(found, body.question)
    reply = await provider.answer(body.question, items)
    # The question itself is not stored.
    await record(
        db, "assistant.asked", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="change_analysis", resource_id=body.analysis_id,
        details={"model": reply.model, "prompt_version": PROMPT_VERSION,
                 "evidence_sha256": digest(items), "evidence_items": len(items)},
    )  # fmt: skip
    return _answer(reply.statements, items, len(found), reply.model)


@router.get(PROJECT + "/duration-model", response_model=DurationModelOut)
async def duration_model(
    project_id: uuid.UUID, connection_id: uuid.UUID, ctx: Use, db: DbSession
) -> DurationModelOut:
    """How good duration estimates have been here. Nothing applies the correction."""
    await get_project(db, ctx.organization.id, project_id)
    rows = await db.scalars(
        select(Verification)
        .where(
            Verification.org_id == ctx.organization.id,
            Verification.project_id == project_id,
            Verification.connection_id == connection_id,
        )
        .order_by(Verification.id.desc())
        .limit(MAX_SAMPLES)
    )
    samples = []
    for row in rows:
        timed = [r for r in row.runs if r["prediction"]["actual_duration_s"] is not None]
        if timed and timed[-1]["prediction"]["duration_s"]:
            low, high = timed[-1]["prediction"]["duration_s"]
            actual = timed[-1]["prediction"]["actual_duration_s"]
            samples.append(
                duration.Sample(str(row.id), low, high, actual, timed[-1]["deployed_at"])
            )
    times = sorted(s.deployed_at for s in samples)
    return DurationModelOut(
        **asdict(duration.evaluate(samples)),
        minimum_samples=duration.MIN_SAMPLES,
        verification_ids=[s.verification_id for s in samples],
        first_deployed_at=times[0] if times else None,
        last_deployed_at=times[-1] if times else None,
    )
