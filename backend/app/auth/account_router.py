"""Account security endpoints. All act on the signed-in user, except the password reset."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Outcome, record, record_detached
from app.auth import account
from app.auth.deps import SignedInPrincipal
from app.auth.models import User
from app.auth.schemas import (
    AccountSecurityOut,
    EmailToken,
    MfaCode,
    MfaDisable,
    MfaSetupOut,
    PasswordChange,
    PasswordConfirm,
    PasswordResetConfirm,
    PasswordResetRequest,
    RecoveryCodesOut,
    SessionOut,
)
from app.core import totp
from app.core.config import Settings
from app.core.deps import (
    DatabaseDep,
    DbSession,
    RateLimiterDep,
    RequestMeta,
    RequestMetaDep,
    SettingsDep,
)
from app.core.errors import Conflict, InvalidMfaCode, ServiceUnavailable
from app.core.mail import mail_configured, send_mail
from app.core.security import hash_token
from app.vault.crypto import KeyProvider
from app.vault.service import Vault

router = APIRouter(prefix="/auth", tags=["account"])


def key_provider(request: Request) -> KeyProvider:
    vault: Vault = request.app.state.vault
    if vault.keys is None:
        raise ServiceUnavailable("Two-factor authentication needs DBCL_SECRETS_KEK.")
    return vault.keys


@router.get("/security", response_model=AccountSecurityOut)
async def security(principal: SignedInPrincipal, settings: SettingsDep) -> AccountSecurityOut:
    user = principal.user
    return AccountSecurityOut(
        mfa_enabled=user.totp_enabled_at is not None,
        recovery_codes_left=len(user.recovery_code_hashes),
        email_verified=user.email_verified_at is not None,
        email_delivery=mail_configured(settings),
    )


@router.post("/mfa/setup", response_model=MfaSetupOut)
async def mfa_setup(
    body: PasswordConfirm,
    principal: SignedInPrincipal,
    request: Request,
    db: DbSession,
    limiter: RateLimiterDep,
) -> MfaSetupOut:
    """Create a secret for an authenticator app. Nothing changes until a code confirms it."""
    await limiter.hit(f"reauth:{principal.user.id}", 10, 600)
    account.require_password(principal.user, body.password)
    secret = await account.begin_mfa(db, principal.user, key_provider(request))
    return MfaSetupOut(
        secret=totp.encode_secret(secret),
        otpauth_uri=totp.provisioning_uri(secret, principal.user.email),
    )


@router.post("/mfa/enable", response_model=RecoveryCodesOut)
async def mfa_enable(
    body: MfaCode,
    principal: SignedInPrincipal,
    request: Request,
    db: DbSession,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> RecoveryCodesOut:
    await limiter.hit(f"mfa:{principal.user.id}", 20, 3600)
    codes = await account.enable_mfa(db, principal.user, key_provider(request), body.code)
    await record(
        db, "auth.mfa_enable", meta=meta, actor_user_id=principal.user.id,
        resource_type="user", resource_id=principal.user.id,
    )  # fmt: skip
    return RecoveryCodesOut(recovery_codes=codes)


@router.post("/mfa/disable", status_code=status.HTTP_204_NO_CONTENT)
async def mfa_disable(
    body: MfaDisable,
    principal: SignedInPrincipal,
    request: Request,
    db: DbSession,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> None:
    user = principal.user
    await limiter.hit(f"reauth:{user.id}", 10, 600)
    if user.totp_enabled_at is None:
        raise Conflict("Two-factor authentication is not on.")
    account.require_password(user, body.password)
    await limiter.hit(f"mfa:{user.id}", 20, 3600)
    await account.verify_second_factor(db, user, key_provider(request), body.code)
    await account.disable_mfa(db, user)
    await record(
        db, "auth.mfa_disable", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
async def password_change(
    body: PasswordChange,
    principal: SignedInPrincipal,
    db: DbSession,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> None:
    """Change the password and sign out every other session."""
    user = principal.user
    await limiter.hit(f"reauth:{user.id}", 10, 600)
    await account.change_password(
        db, user, principal.session, body.current_password, body.new_password
    )
    await record(
        db, "auth.password_change", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip


@router.post("/password-reset", status_code=status.HTTP_202_ACCEPTED)
async def password_reset_request(
    body: PasswordResetRequest,
    background: BackgroundTasks,
    db: DbSession,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> None:
    """Email a reset link. The answer is the same whether or not the account exists."""
    await limiter.hit(f"reset:ip:{meta.ip_address}", 20, 3600)
    await limiter.hit(f"reset:email:{hash_token(body.email)}", 5, 3600)
    if not mail_configured(settings):
        raise Conflict("Email is not configured on this server; ask an administrator.")
    user = await db.scalar(select(User).where(User.email == body.email, User.is_active))
    if user is None:
        return
    link = await account.create_reset(db, user, settings)
    await record(
        db, "auth.password_reset_request", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip
    # After the response, so that slow mail delivery does not reveal the account.
    background.add_task(
        send_mail,
        settings,
        user.email,
        "Reset your DBChangeLab password",
        f"Someone asked to reset the password of this account.\n\n{link}\n\n"
        f"The link works once, for {settings.password_reset_ttl_minutes} minutes. "
        "If this was not you, ignore this message; your password has not changed.\n",
    )


@router.post("/password-reset/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def password_reset_confirm(
    body: PasswordResetConfirm, db: DbSession, limiter: RateLimiterDep, meta: RequestMetaDep
) -> None:
    """Set a new password with an emailed link, and sign out every session.

    Two-factor authentication stays on: a stolen mailbox alone does not open the account.
    """
    await limiter.hit(f"reset-confirm:ip:{meta.ip_address}", 20, 3600)
    user = await account.reset_password(db, body.token, body.new_password)
    await record(
        db, "auth.password_reset", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip


async def send_verification(
    background: BackgroundTasks,
    db: AsyncSession,
    settings: Settings,
    meta: RequestMeta,
    user: User,
) -> None:
    link = await account.create_verification(db, user, settings)
    await record(
        db, "auth.email_verification_request", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip
    background.add_task(
        send_mail,
        settings,
        user.email,
        "Confirm your email address for DBChangeLab",
        f"Open this link and sign in to confirm that this address is yours.\n\n{link}\n\n"
        f"The link works once, for {settings.email_verification_ttl_hours} hours. "
        "If you did not create an account, ignore this message.\n",
    )


@router.post("/email-verification", status_code=status.HTTP_202_ACCEPTED)
async def email_verification_request(
    principal: SignedInPrincipal,
    background: BackgroundTasks,
    db: DbSession,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> None:
    """Send a new link to the address of the signed-in account."""
    user = principal.user
    await limiter.hit(f"verify-email:{user.id}", 5, 3600)
    if user.email_verified_at is not None:
        raise Conflict("The email address is already confirmed.")
    if not mail_configured(settings):
        raise Conflict("Email is not configured on this server; ask an administrator.")
    await send_verification(background, db, settings, meta, user)


@router.post("/email-verification/confirm", status_code=status.HTTP_204_NO_CONTENT)
async def email_verification_confirm(
    body: EmailToken,
    principal: SignedInPrincipal,
    db: DbSession,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
) -> None:
    """Confirm the address with the emailed link, signed in to the account it was sent for."""
    user = principal.user
    await limiter.hit(f"verify-email-confirm:{user.id}", 20, 3600)
    await account.verify_email(db, user, body.token)
    await record(
        db, "auth.email_verified", meta=meta, actor_user_id=user.id,
        resource_type="user", resource_id=user.id,
    )  # fmt: skip


@router.get("/sessions", response_model=list[SessionOut])
async def sessions(
    principal: SignedInPrincipal, db: DbSession, settings: SettingsDep
) -> list[SessionOut]:
    return [
        SessionOut(
            id=s.id,
            created_at=s.created_at,
            last_seen_at=s.last_seen_at,
            ip_address=s.ip_address,
            user_agent=s.user_agent,
            current=s.id == principal.session.id,
        )
        for s in await account.list_sessions(db, principal.user, settings)
    ]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def session_revoke(
    session_id: uuid.UUID, principal: SignedInPrincipal, db: DbSession, meta: RequestMetaDep
) -> None:
    await account.revoke_own_session(db, principal.user, session_id)
    await record(
        db, "auth.session_revoke", meta=meta, actor_user_id=principal.user.id,
        resource_type="session", resource_id=session_id,
    )  # fmt: skip


async def check_login_code(
    request: Request,
    db: DbSession,
    database: DatabaseDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
    user: User,
    code: str,
) -> None:
    """Second step of a login whose password was right."""
    await limiter.hit(f"mfa:{user.id}", 20, 3600)
    try:
        method = await account.verify_second_factor(db, user, key_provider(request), code)
    except InvalidMfaCode:
        await record_detached(
            database, "auth.mfa", outcome=Outcome.FAILURE, meta=meta, actor_user_id=user.id
        )
        raise
    if method == "recovery_code":
        await record(
            db, "auth.recovery_code_used", meta=meta, actor_user_id=user.id,
            resource_type="user", resource_id=user.id,
        )  # fmt: skip
