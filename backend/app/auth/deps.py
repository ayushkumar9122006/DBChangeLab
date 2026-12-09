"""Authentication dependencies: session cookie resolution and CSRF enforcement."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request

from app.auth.models import User, UserSession
from app.auth.service import resolve_session
from app.core.db import set_tenant_context
from app.core.deps import DbSession, SettingsDep
from app.core.errors import AuthenticationRequired, CsrfFailed
from app.core.security import hash_token, tokens_equal

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@dataclass(frozen=True)
class Principal:
    user: User
    session: UserSession


async def current_principal(request: Request, db: DbSession, settings: SettingsDep) -> Principal:
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise AuthenticationRequired()
    resolved = await resolve_session(db, token, settings)
    if resolved is None:
        raise AuthenticationRequired("Session is invalid or has expired.")
    session, user = resolved
    if request.method not in SAFE_METHODS:
        header = request.headers.get(settings.csrf_header_name, "")
        if not header or not tokens_equal(hash_token(header), session.csrf_token_hash):
            raise CsrfFailed()
    await set_tenant_context(db, user_id=user.id)
    return Principal(user=user, session=session)


# Marker read by the route-coverage test: every API route must be public (allow-listed),
# require authentication, or require a specific permission.
current_principal.__dbcl_auth__ = "authenticated"  # type: ignore[attr-defined]

CurrentPrincipal = Annotated[Principal, Depends(current_principal)]
