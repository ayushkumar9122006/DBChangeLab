"""Change passports: sealed, exportable evidence about one change."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import select

from app.audit.service import record
from app.auth.permissions import Permission
from app.connections import service as connections
from app.connections.deps import RuntimeDep, VaultDep
from app.core.deps import DbSession, RateLimiterDep, RequestMetaDep, SettingsDep
from app.core.errors import NotFound
from app.core.ids import uuid7
from app.core.pagination import Page, PageParams, page_params
from app.jobs.service import utcnow
from app.organizations.deps import OrgContext, require_permission
from app.passports import document as passport_document
from app.passports import pdf, render, signing
from app.passports.models import ChangePassport
from app.passports.schemas import PassportOut, PassportRequest, PassportSummaryOut, SigningKeyOut
from app.projects.service import get_project

router = APIRouter(tags=["change passports"])
PROJECT = "/organizations/{org_id}/projects/{project_id}"

Read = Annotated[OrgContext, Depends(require_permission(Permission.PASSPORT_READ))]
Create = Annotated[OrgContext, Depends(require_permission(Permission.PASSPORT_CREATE))]


def _latest_outcome(checks: Any) -> str | None:
    if not isinstance(checks, list):
        return None
    return str(max(checks, key=lambda run: run["verified_at"])["outcome"])


def _out(row: ChangePassport) -> PassportOut:
    summary = PassportSummaryOut.model_validate(row).model_dump()
    unavailable = [
        name
        for name, section in row.document.items()
        if isinstance(section, dict) and section.get("status") == "not_available"
    ]
    return PassportOut(**summary, document=row.document, unavailable=unavailable)


async def _get(
    db: DbSession, org_id: uuid.UUID, project_id: uuid.UUID, passport_id: uuid.UUID
) -> ChangePassport:
    row = await db.scalar(
        select(ChangePassport).where(
            ChangePassport.id == passport_id,
            ChangePassport.org_id == org_id,
            ChangePassport.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Change passport not found.")
    return row


@router.post(
    PROJECT + "/passports", response_model=PassportOut, status_code=status.HTTP_201_CREATED
)
async def create_passport(
    project_id: uuid.UUID,
    body: PassportRequest,
    ctx: Create,
    db: DbSession,
    vault: VaultDep,
    runtime: RuntimeDep,
    limiter: RateLimiterDep,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> PassportOut:
    """Seal the current evidence about an analysed change."""
    org_id = ctx.organization.id
    await get_project(db, org_id, project_id)
    await limiter.hit(f"passport:project:{project_id}", settings.change_analysis_rate_per_hour,
                      3600)  # fmt: skip
    analysis, connection, content = await passport_document.build(
        db, org_id, project_id, body.analysis_id, runtime.registry
    )
    # The connection's own secrets are removed wherever they may have been typed.
    secrets = [v for v in (await connections.load_secrets(db, vault, connection)).values() if v]
    passport_id = uuid7()
    content = passport_document.redact(
        {
            "passport": {"id": str(passport_id), "generated_at": utcnow().isoformat(),
                         "generated_by": ctx.principal.user.display_name},
            **content,
        },
        secrets,
    )  # fmt: skip
    # What is hashed is exactly what JSON will give back.
    content = json.loads(passport_document.canonical(content))
    risk = content["risk_estimate"]
    checks = content["post_deployment_verification"]
    digest = hashlib.sha256(passport_document.canonical(content)).hexdigest()
    signer = signing.signer(settings)
    row = ChangePassport(
        id=passport_id, org_id=org_id, project_id=project_id,
        connection_id=analysis.connection_id, analysis_id=analysis.id,
        sha256=digest,
        signature=signer.sign(digest) if signer else None,
        signing_key_id=signer.key_id if signer else None,
        verdict=risk.get("verdict"),
        outcome=_latest_outcome(checks),
        document=content, created_by=ctx.principal.user.id,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    await db.refresh(row)
    await record(
        db, "passport.created", meta=meta, org_id=org_id, actor_user_id=ctx.principal.user.id,
        resource_type="change_passport", resource_id=row.id,
        details={"analysis_id": str(analysis.id), "sha256": row.sha256},
    )  # fmt: skip
    return _out(row)


@router.get(PROJECT + "/passports", response_model=Page[PassportSummaryOut])
async def list_passports(
    project_id: uuid.UUID,
    ctx: Read,
    db: DbSession,
    page: Annotated[PageParams, Depends(page_params)],
) -> Page[PassportSummaryOut]:
    await get_project(db, ctx.organization.id, project_id)
    stmt = select(ChangePassport).where(
        ChangePassport.org_id == ctx.organization.id, ChangePassport.project_id == project_id
    )
    if page.cursor is not None:
        stmt = stmt.where(ChangePassport.id < page.cursor)
    rows = list(await db.scalars(stmt.order_by(ChangePassport.id.desc()).limit(page.limit + 1)))
    cursor = rows[page.limit - 1].id if len(rows) > page.limit else None
    return Page[PassportSummaryOut](
        items=[PassportSummaryOut.model_validate(r) for r in rows[: page.limit]],
        next_cursor=cursor,
    )


@router.get(PROJECT + "/passport-signing-key", response_model=SigningKeyOut)
async def signing_key(
    project_id: uuid.UUID, ctx: Read, db: DbSession, settings: SettingsDep
) -> SigningKeyOut:
    """The public key that checks the signature of an exported passport."""
    await get_project(db, ctx.organization.id, project_id)
    signer = signing.signer(settings)
    if signer is None:
        raise NotFound("Passports are not signed: no signing key is configured.")
    return SigningKeyOut(
        algorithm="Ed25519", key_id=signer.key_id, signed_text=signing.PREFIX + "<sha256>",
        public_key=base64.b64encode(signer.public_bytes).decode(),
    )  # fmt: skip


@router.get(PROJECT + "/passports/{passport_id}", response_model=PassportOut)
async def get_passport(
    project_id: uuid.UUID, passport_id: uuid.UUID, ctx: Read, db: DbSession
) -> PassportOut:
    return _out(await _get(db, ctx.organization.id, project_id, passport_id))


@router.get(PROJECT + "/passports/{passport_id}/export/{format}", response_class=Response)
async def export_passport(
    project_id: uuid.UUID,
    passport_id: uuid.UUID,
    format: Literal["json", "md", "html", "pdf"],
    ctx: Read,
    db: DbSession,
    meta: RequestMetaDep,
) -> Response:
    row = await _get(db, ctx.organization.id, project_id, passport_id)
    body: str | bytes
    if format == "json":
        sealed: dict[str, Any] = {"sha256": row.sha256, "document": row.document}
        if row.signature is not None:
            sealed["signature"] = {"algorithm": "Ed25519", "key_id": row.signing_key_id,
                                   "value": row.signature}  # fmt: skip
        body = json.dumps(sealed, indent=2, ensure_ascii=False)
        media = "application/json"
    elif format == "pdf":
        body = await asyncio.to_thread(pdf.to_pdf, row.document, row.sha256, row.signature)
        media = "application/pdf"
    elif format == "md":
        body, media = (
            render.markdown(row.document, row.sha256, row.signature),
            "text/markdown; charset=utf-8",
        )
    else:
        body, media = (
            render.to_html(row.document, row.sha256, row.signature),
            "text/html; charset=utf-8",
        )
    await record(
        db, "passport.exported", meta=meta, org_id=ctx.organization.id,
        actor_user_id=ctx.principal.user.id, resource_type="change_passport",
        resource_id=row.id, details={"format": format},
    )  # fmt: skip
    # Downloaded, never rendered on this origin.
    disposition = f'attachment; filename="passport-{row.id}.{format}"'
    return Response(body, media_type=media, headers={"content-disposition": disposition})
