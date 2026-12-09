"""Accounts and server-side sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, UserSession
from app.core.config import Settings
from app.core.deps import RequestMeta
from app.core.errors import BadRequest, Conflict, InvalidCredentials
from app.core.security import (
    hash_password,
    hash_token,
    new_token,
    password_needs_rehash,
    verify_password,
)

LAST_SEEN_WRITE_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class IssuedSession:
    session: UserSession
    token: str
    csrf_token: str


def _now() -> datetime:
    return datetime.now(UTC)


def validate_password_policy(email: str, password: str) -> None:
    if password.strip() != password:
        raise BadRequest("Password must not start or end with whitespace.")
    local_part = email.split("@", 1)[0]
    if len(local_part) >= 4 and local_part in password.lower():
        raise BadRequest("Password must not contain the email address.")
    if len(set(password)) < 6:
        raise BadRequest("Password is too repetitive.")


async def register_user(db: AsyncSession, *, email: str, password: str, display_name: str) -> User:
    validate_password_policy(email, password)
    user = User(email=email, password_hash=hash_password(password), display_name=display_name)
    try:
        async with db.begin_nested():  # savepoint: a duplicate keeps the request usable
            db.add(user)
            await db.flush()
    except IntegrityError as exc:
        raise Conflict("An account with this email already exists.") from exc
    return user


async def authenticate(db: AsyncSession, *, email: str, password: str) -> User:
    user = await db.scalar(select(User).where(User.email == email))
    # verify_password always runs (against a dummy hash if needed) to equalise timing.
    ok = verify_password(user.password_hash if user else None, password)
    if user is None or not ok or not user.is_active:
        raise InvalidCredentials()
    assert user.password_hash is not None
    if password_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    user.last_login_at = _now()
    return user


async def issue_session(
    db: AsyncSession, user: User, settings: Settings, meta: RequestMeta
) -> IssuedSession:
    token, csrf = new_token(), new_token()
    session = UserSession(
        user_id=user.id,
        token_hash=hash_token(token),
        csrf_token_hash=hash_token(csrf),
        expires_at=_now() + timedelta(hours=settings.session_ttl_hours),
        ip_address=meta.ip_address,
        user_agent=meta.user_agent,
    )
    db.add(session)
    await db.flush()
    return IssuedSession(session=session, token=token, csrf_token=csrf)


async def resolve_session(
    db: AsyncSession, token: str, settings: Settings
) -> tuple[UserSession, User] | None:
    row = (
        await db.execute(
            select(UserSession, User)
            .join(User, User.id == UserSession.user_id)
            .where(UserSession.token_hash == hash_token(token))
        )
    ).first()
    if row is None:
        return None
    session, user = row
    now = _now()
    idle_limit = timedelta(hours=settings.session_idle_timeout_hours)
    if (
        session.revoked_at is not None
        or session.expires_at <= now
        or session.last_seen_at + idle_limit <= now
        or not user.is_active
    ):
        return None
    if now - session.last_seen_at > LAST_SEEN_WRITE_INTERVAL:
        session.last_seen_at = now
    return session, user


async def revoke_session(db: AsyncSession, session: UserSession) -> None:
    session.revoked_at = _now()
    await db.flush()


async def revoke_all_sessions(db: AsyncSession, user: User) -> None:
    await db.execute(
        update(UserSession)
        .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
        .values(revoked_at=_now())
    )
