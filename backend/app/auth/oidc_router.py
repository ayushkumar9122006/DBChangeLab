"""Signing in through the OpenID Connect provider. Errors end on the sign-in page."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.service import Outcome, record, record_detached
from app.auth import oidc, service
from app.auth.account_router import check_login_code
from app.auth.cookies import set_session_cookies, user_out
from app.auth.models import User
from app.auth.schemas import SignInOptionsOut, SsoCode, UserOut
from app.core.config import Settings
from app.core.deps import (
    DatabaseDep,
    DbSession,
    RateLimiterDep,
    RequestMeta,
    RequestMetaDep,
    SettingsDep,
)
from app.core.errors import InvalidCredentials, NotFound

router = APIRouter(prefix="/auth", tags=["auth"])
COOKIE_PATH = "/api/v1/auth/oidc"
FLOW, CODE = "dbcl_sso_flow", "dbcl_sso_code"
provider = oidc.Provider()  # replaced in tests


def _keep(response: Response, settings: Settings, name: str, value: str) -> None:
    response.set_cookie(
        name, value, max_age=oidc.FLOW_TTL_S, httponly=True, secure=settings.cookie_secure,
        samesite="lax", path=COOKIE_PATH,
    )  # fmt: skip


def _to(settings: Settings, path: str) -> RedirectResponse:
    return RedirectResponse(f"{(settings.public_url or '').rstrip('/')}{path}", status_code=303)


async def _signed_in(db: AsyncSession, meta: RequestMeta, settings: Settings, user: User,
                     response: Response) -> None:  # fmt: skip
    issued = await service.issue_session(db, user, settings, meta)
    user.last_login_at = issued.session.created_at
    await record(
        db, "auth.login", meta=meta, actor_user_id=user.id, resource_type="user",
        resource_id=user.id, details={"method": "sso"},
    )  # fmt: skip
    set_session_cookies(response, settings, issued)


@router.get("/options", response_model=SignInOptionsOut)
async def sign_in_options(settings: SettingsDep) -> SignInOptionsOut:
    return SignInOptionsOut(sso_label=settings.oidc_label if oidc.configured(settings) else None)


@router.get("/oidc/start", response_class=RedirectResponse, status_code=303)
async def start(settings: SettingsDep, limiter: RateLimiterDep, meta: RequestMetaDep) -> Response:
    if not oidc.configured(settings):
        raise NotFound("Single sign-on is not set up.")
    await limiter.hit(f"sso:ip:{meta.ip_address}", 60, 60)
    try:
        url, flow = await provider.start(settings)
    except oidc.OidcError as exc:
        return _to(settings, f"/login?sso_error={exc.code}")
    response = RedirectResponse(url, status_code=303)
    _keep(response, settings, FLOW, flow)
    return response


@router.get("/oidc/callback", response_class=RedirectResponse, status_code=303)
async def callback(
    db: DbSession,
    database: DatabaseDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
    code: Annotated[str | None, Query(max_length=4000)] = None,
    state: Annotated[str | None, Query(max_length=200)] = None,
    flow_cookie: Annotated[str | None, Cookie(alias=FLOW)] = None,
) -> Response:
    """Where the provider sends the browser back to."""
    if not oidc.configured(settings):
        raise NotFound("Single sign-on is not set up.")
    await limiter.hit(f"sso:ip:{meta.ip_address}", 60, 60)
    try:
        flow = oidc.unseal(settings, "flow", flow_cookie)
        if state != flow["state"]:
            raise oidc.OidcError("expired")
        if code is None:
            raise oidc.OidcError("refused")
        claims = await provider.finish(settings, flow, code)
        user, created = await oidc.find_or_create(db, settings, claims)
    except oidc.OidcError as exc:
        await record_detached(
            database, "auth.login", outcome=Outcome.FAILURE, meta=meta,
            details={"method": "sso", "reason": exc.code},
        )  # fmt: skip
        response: Response = _to(settings, f"/login?sso_error={exc.code}")
        response.delete_cookie(FLOW, path=COOKIE_PATH)
        return response
    if created:
        await record(
            db, "auth.register", meta=meta, actor_user_id=user.id, resource_type="user",
            resource_id=user.id, details={"method": "sso"},
        )  # fmt: skip
    if user.totp_enabled_at is not None:
        response = _to(settings, "/login?sso=code")
        _keep(response, settings, CODE, oidc.seal(settings, "code", {"user": str(user.id)}))
    else:
        response = _to(settings, "/")
        await _signed_in(db, meta, settings, user, response)
    response.delete_cookie(FLOW, path=COOKIE_PATH)
    return response


@router.post("/oidc/code", response_model=UserOut)
async def second_factor(
    body: SsoCode,
    request: Request,
    response: Response,
    db: DbSession,
    database: DatabaseDep,
    settings: SettingsDep,
    limiter: RateLimiterDep,
    meta: RequestMetaDep,
    code_cookie: Annotated[str | None, Cookie(alias=CODE)] = None,
) -> UserOut:
    """The authentication code of an account that has two-factor authentication turned on here."""
    try:
        if not oidc.configured(settings):
            raise oidc.OidcError("expired")
        user = await db.get(User, oidc.pending_user(settings, code_cookie))
    except oidc.OidcError as exc:
        raise InvalidCredentials("This sign-in has expired; start again.") from exc
    if user is None or not user.is_active or user.totp_enabled_at is None:
        raise InvalidCredentials("This sign-in has expired; start again.")
    await check_login_code(request, db, database, limiter, meta, user, body.code)
    await _signed_in(db, meta, settings, user, response)
    response.delete_cookie(CODE, path=COOKIE_PATH)
    return user_out(user, settings)
