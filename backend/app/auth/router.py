from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Request, Response, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Outcome, record, record_detached
from app.auth import service
from app.auth.account_router import check_login_code, send_verification
from app.auth.deps import CurrentPrincipal, SignedInPrincipal
from app.auth.models import User
from app.auth.permissions import Role
from app.auth.schemas import LoginRequest, RegisterRequest, UserOut
from app.core.config import Settings
from app.core.deps import (
    DatabaseDep,
    DbSession,
    RateLimiterDep,
    RequestMeta,
    RequestMetaDep,
    SettingsDep,
)
from app.core.errors import InvalidCredentials, MfaRequired, PermissionDenied
from app.core.mail import mail_configured
from app.core.security import hash_token
from app.organizations import invitations
from app.organizations.schemas import InvitationAccepted, InvitationPreview, InvitationToken

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_session_cookies(
    response: Response, settings: Settings, issued: service.IssuedSession
) -> None:
    max_age = settings.session_ttl_hours * 3600
    response.set_cookie(
        settings.session_cookie_name,
        issued.token,
        max_age=max_age,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        domain=settings.cookie_domain,
        path="/",
    )
    # Readable by the SPA, which echoes it in the CSRF header. The server compares the
    # header against the hash bound to the session (synchronizer token pattern).
    response.set_cookie(
        settings.csrf_cookie_name,
        issued.csrf_token,
        max_age=max_age,
        httponly=False,
        secure=settings.cookie_secure,
        samesite="lax",
        domain=settings.cookie_domain,
        path="/",
    )


def _clear_session_cookies(response: Response, settings: Settings) -> None:
    for name in (settings.session_cookie_name, settings.csrf_cookie_name):
        response.delete_cookie(
            name,
            path="/",
            domain=settings.cookie_domain,
            secure=settings.cookie_secure,
            samesite="lax",
        )


def _user_out(user: User, settings: Settings) -> UserOut:
    out = UserOut.model_validate(user)
    out.must_verify_email = settings.email_verification_required and user.email_verified_at is None
    return out


async def _join(db: AsyncSession, meta: RequestMeta, token: str, user: User) -> uuid.UUID:
    invitation, org = await invitations.accept(db, token, user)
    await record(
        db,
        "invitation.accept",
        meta=meta,
        org_id=org.id,
        actor_user_id=user.id,
        resource_type="invitation",
        resource_id=invitation.id,
        details={"role": invitation.role},
    )
    return org.id


@router.post("/register", status_code=status.HTTP_201_CREATED, response_model=UserOut)
async def register(
    body: RegisterRequest,
    response: Response,
    background: BackgroundTasks,
    db: DbSession,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> UserOut:
    await limiter.hit(f"register:ip:{meta.ip_address}", settings.register_rate_limit_per_hour, 3600)
    if body.invitation is not None:
        invitation, _ = await invitations.find(db, body.invitation)
        if invitation.email != body.email:
            raise PermissionDenied("This invitation was sent to another email address.")
    if not settings.registration_enabled and not (
        body.invitation and settings.invitation_registration_enabled
    ):
        raise PermissionDenied("Registration is closed; ask an administrator for an account.")
    user = await service.register_user(
        db, email=body.email, password=body.password, display_name=body.display_name
    )
    issued = await service.issue_session(db, user, settings, meta)
    await record(
        db,
        "auth.register",
        meta=meta,
        actor_user_id=user.id,
        resource_type="user",
        resource_id=user.id,
    )
    if body.invitation is not None:
        await _join(db, meta, body.invitation, user)
    if mail_configured(settings):
        await send_verification(background, db, settings, meta, user)
    _set_session_cookies(response, settings, issued)
    return _user_out(user, settings)


@router.post("/login", response_model=UserOut)
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: DbSession,
    database: DatabaseDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> UserOut:
    per_minute = settings.login_rate_limit_per_minute
    await limiter.hit(f"login:ip:{meta.ip_address}", per_minute * 3, 60)
    # Keyed on a hash so that raw email addresses do not end up in Redis.
    await limiter.hit(f"login:email:{hash_token(body.email)}", per_minute, 60)
    try:
        user = await service.authenticate(db, email=body.email, password=body.password)
    except InvalidCredentials:
        await record_detached(
            database,
            "auth.login",
            outcome=Outcome.FAILURE,
            meta=meta,
            details={"email_hash": hash_token(body.email)},
        )
        raise
    if user.totp_enabled_at is not None:
        if body.code is None:
            raise MfaRequired()
        await check_login_code(request, db, database, limiter, meta, user, body.code)
    issued = await service.issue_session(db, user, settings, meta)
    await record(
        db,
        "auth.login",
        meta=meta,
        actor_user_id=user.id,
        resource_type="user",
        resource_id=user.id,
    )
    _set_session_cookies(response, settings, issued)
    return _user_out(user, settings)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    principal: SignedInPrincipal,
    response: Response,
    db: DbSession,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> Response:
    await service.revoke_session(db, principal.session)
    await record(
        db,
        "auth.logout",
        meta=meta,
        actor_user_id=principal.user.id,
        resource_type="session",
        resource_id=principal.session.id,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    _clear_session_cookies(response, settings)
    return response


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    principal: SignedInPrincipal,
    response: Response,
    db: DbSession,
    settings: SettingsDep,
    meta: RequestMetaDep,
) -> Response:
    """Revoke every session of the current user (e.g. after a suspected compromise)."""
    await service.revoke_all_sessions(db, principal.user)
    await record(
        db,
        "auth.logout_all",
        meta=meta,
        actor_user_id=principal.user.id,
        resource_type="user",
        resource_id=principal.user.id,
    )
    response.status_code = status.HTTP_204_NO_CONTENT
    _clear_session_cookies(response, settings)
    return response


@router.get("/me", response_model=UserOut)
async def me(principal: SignedInPrincipal, settings: SettingsDep) -> UserOut:
    return _user_out(principal.user, settings)


@router.post("/invitations/preview", response_model=InvitationPreview)
async def invitation_preview(
    body: InvitationToken, db: DbSession, limiter: RateLimiterDep, meta: RequestMetaDep
) -> InvitationPreview:
    """What an invitation link is for. The secret link is the authorization."""
    await limiter.hit(f"invitation:ip:{meta.ip_address}", 60, 3600)
    invitation, org = await invitations.find(db, body.token)
    account = await db.scalar(select(User.id).where(User.email == invitation.email))
    return InvitationPreview(
        organization=org.name,
        email=invitation.email,
        role=Role(invitation.role),
        has_account=account is not None,
    )


@router.post("/invitations/accept", response_model=InvitationAccepted)
async def invitation_accept(
    body: InvitationToken,
    principal: CurrentPrincipal,
    db: DbSession,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> InvitationAccepted:
    """Join with the signed-in account, which must have the invited email address."""
    await limiter.hit(f"invitation:ip:{meta.ip_address}", 60, 3600)
    return InvitationAccepted(org_id=await _join(db, meta, body.token, principal.user))
