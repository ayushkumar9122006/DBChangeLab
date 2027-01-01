"""Account security: two-factor authentication, password change and reset, sessions."""

from __future__ import annotations

import hmac
import re
import secrets
import time
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import EmailVerification, PasswordReset, User, UserSession
from app.auth.service import _now, revoke_all_sessions, validate_password_policy
from app.core import totp
from app.core.config import Settings
from app.core.errors import BadRequest, Conflict, InvalidMfaCode, NotFound
from app.core.security import hash_password, hash_token, new_token, verify_password
from app.vault.crypto import KeyProvider

RECOVERY_CODES = 10
# FOR NO KEY UPDATE: an audit event about the user can still be written meanwhile.
LOCK = {"key_share": True}


def _aad(user_id: uuid.UUID) -> bytes:
    return f"dbchangelab:totp:{user_id}".encode()


def require_password(user: User, password: str) -> None:
    if not verify_password(user.password_hash, password):
        raise BadRequest("The current password is not correct.")


# -- two-factor authentication ----------------------------------------------------------------
async def begin_mfa(db: AsyncSession, user: User, keys: KeyProvider) -> bytes:
    if user.totp_enabled_at is not None:
        raise Conflict("Two-factor authentication is already on.")
    secret = secrets.token_bytes(20)
    user.totp_secret = keys.wrap(secret, _aad(user.id))
    user.totp_kek_id = keys.current_key_id
    user.totp_last_step = None
    await db.flush()
    return secret


async def enable_mfa(db: AsyncSession, user: User, keys: KeyProvider, code: str) -> list[str]:
    await db.refresh(user, with_for_update=LOCK)
    if user.totp_enabled_at is not None:
        raise Conflict("Two-factor authentication is already on.")
    if user.totp_secret is None:
        raise Conflict("Start the setup first.")
    _use_totp(user, keys, code)
    codes = [
        f"{secrets.token_hex(3)}-{secrets.token_hex(3)}-{secrets.token_hex(3)}"
        for _ in range(RECOVERY_CODES)
    ]
    user.recovery_code_hashes = [hash_token(c) for c in codes]
    user.totp_enabled_at = _now()
    await db.flush()
    return codes


async def disable_mfa(db: AsyncSession, user: User) -> None:
    user.totp_secret = user.totp_kek_id = user.totp_enabled_at = user.totp_last_step = None
    user.recovery_code_hashes = []
    await db.flush()


def _use_totp(user: User, keys: KeyProvider, code: str) -> None:
    assert user.totp_secret is not None and user.totp_kek_id is not None
    secret = keys.unwrap(user.totp_kek_id, user.totp_secret, _aad(user.id))
    step = totp.matching_step(secret, code.replace(" ", ""), time.time(), user.totp_last_step)
    if step is None:
        raise InvalidMfaCode()
    user.totp_last_step = step


async def verify_second_factor(db: AsyncSession, user: User, keys: KeyProvider, code: str) -> str:
    """Accept a code from the app, or a recovery code, once. Returns which one it was."""
    await db.refresh(user, with_for_update=LOCK)  # two requests cannot spend the same code
    code = code.strip().lower()
    if re.fullmatch(r"[\d ]{6,7}", code):
        _use_totp(user, keys, code)
        await db.flush()
        return "totp"
    hashed = hash_token(code)
    left = [h for h in user.recovery_code_hashes if not hmac.compare_digest(h, hashed)]
    if len(left) == len(user.recovery_code_hashes):
        raise InvalidMfaCode()
    user.recovery_code_hashes = left
    await db.flush()
    return "recovery_code"


async def rewrap_mfa(db: AsyncSession, keys: KeyProvider) -> int:
    users = await db.scalars(
        select(User)
        .where(User.totp_secret.is_not(None), User.totp_kek_id != keys.current_key_id)
        .with_for_update()
    )
    changed = 0
    for user in users:
        assert user.totp_secret is not None and user.totp_kek_id is not None
        secret = keys.unwrap(user.totp_kek_id, user.totp_secret, _aad(user.id))
        user.totp_secret = keys.wrap(secret, _aad(user.id))
        user.totp_kek_id = keys.current_key_id
        changed += 1
    return changed


# -- passwords --------------------------------------------------------------------------------
async def _cancel_resets(db: AsyncSession, user: User) -> None:
    await db.execute(
        update(PasswordReset)
        .where(PasswordReset.user_id == user.id, PasswordReset.used_at.is_(None))
        .values(used_at=_now())
    )


async def change_password(
    db: AsyncSession, user: User, keep: UserSession, current: str, new: str
) -> None:
    require_password(user, current)
    validate_password_policy(user.email, new)
    user.password_hash = hash_password(new)
    await _cancel_resets(db, user)
    await db.execute(
        update(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.id != keep.id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=_now())
    )


async def create_reset(db: AsyncSession, user: User, settings: Settings) -> str:
    """A single-use link; an earlier unused one stops working."""
    await _cancel_resets(db, user)
    token = new_token()
    db.add(
        PasswordReset(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=_now() + timedelta(minutes=settings.password_reset_ttl_minutes),
        )
    )
    await db.flush()
    # In the fragment, so the token never reaches a server log or a Referer header.
    return f"{(settings.public_url or '').rstrip('/')}/reset-password#token={token}"


async def reset_password(db: AsyncSession, token: str, password: str) -> User:
    row = (
        await db.execute(
            select(PasswordReset, User)
            .join(User, User.id == PasswordReset.user_id)
            .where(PasswordReset.token_hash == hash_token(token))
            .with_for_update()
        )
    ).first()
    if (
        row is None
        or row[0].used_at is not None
        or row[0].expires_at <= _now()
        or not row[1].is_active
    ):
        raise BadRequest("This link is invalid, was already used, or has expired.")
    user: User = row[1]
    validate_password_policy(user.email, password)
    user.password_hash = hash_password(password)
    await _cancel_resets(db, user)
    await revoke_all_sessions(db, user)
    return user


# -- email address ----------------------------------------------------------------------------
async def create_verification(db: AsyncSession, user: User, settings: Settings) -> str:
    """A single-use link; an earlier unused one stops working."""
    await db.execute(
        update(EmailVerification)
        .where(EmailVerification.user_id == user.id, EmailVerification.used_at.is_(None))
        .values(used_at=_now())
    )
    token = new_token()
    db.add(
        EmailVerification(
            user_id=user.id,
            token_hash=hash_token(token),
            expires_at=_now() + timedelta(hours=settings.email_verification_ttl_hours),
        )
    )
    await db.flush()
    return f"{(settings.public_url or '').rstrip('/')}/verify-email#token={token}"


async def verify_email(db: AsyncSession, user: User, token: str) -> None:
    """``user`` is signed in: whoever only receives the mail cannot confirm an account that
    somebody else opened with their address."""
    row = await db.scalar(
        select(EmailVerification)
        .where(
            EmailVerification.token_hash == hash_token(token),
            EmailVerification.user_id == user.id,
        )
        .with_for_update()
    )
    if row is None or row.used_at is not None or row.expires_at <= _now():
        raise BadRequest(
            "This link is invalid, was already used, has expired, or is for another account."
        )
    row.used_at = _now()
    user.email_verified_at = user.email_verified_at or _now()
    await db.flush()


# -- sessions ---------------------------------------------------------------------------------
async def list_sessions(db: AsyncSession, user: User, settings: Settings) -> list[UserSession]:
    idle = timedelta(hours=settings.session_idle_timeout_hours)
    rows = await db.scalars(
        select(UserSession)
        .where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.expires_at > func.now(),
            UserSession.last_seen_at > _now() - idle,
        )
        .order_by(UserSession.last_seen_at.desc())
        .limit(100)
    )
    return list(rows)


async def revoke_own_session(db: AsyncSession, user: User, session_id: uuid.UUID) -> None:
    session = await db.scalar(
        select(UserSession).where(UserSession.id == session_id, UserSession.user_id == user.id)
    )
    if session is None:
        raise NotFound("Session not found.")
    session.revoked_at = session.revoked_at or _now()
    await db.flush()
