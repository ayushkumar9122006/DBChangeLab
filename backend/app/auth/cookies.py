"""Session cookies, and the signed-in user as the API shows them."""

from __future__ import annotations

from fastapi import Response

from app.auth import service
from app.auth.models import User
from app.auth.schemas import UserOut
from app.core.config import Settings


def set_session_cookies(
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


def user_out(user: User, settings: Settings) -> UserOut:
    out = UserOut.model_validate(user)
    out.must_verify_email = settings.email_verification_required and user.email_verified_at is None
    return out
