"""Single sign-on through one OpenID Connect provider, chosen by whoever runs the platform.

The authorization code flow with PKCE. What has to survive the trip to the provider travels in a
signed cookie that only this browser has. The ID token's signature, issuer, audience, time and
nonce are checked with the provider's published keys.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User, UserIdentity
from app.core.config import Settings

ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "ES256", "ES384", "EdDSA"]
FLOW_TTL_S = 600
CACHE_S = 3600


class OidcError(Exception):
    """Sign-in cannot go on. ``code`` is what the sign-in page is told."""

    def __init__(self, code: str, reason: str = "") -> None:
        super().__init__(reason or code)
        self.code = code


@dataclass(frozen=True)
class Claims:
    issuer: str
    subject: str
    email: str | None
    email_verified: bool
    name: str | None


def configured(settings: Settings) -> bool:
    return bool(
        settings.oidc_issuer
        and settings.oidc_client_id
        and settings.oidc_client_secret
        and settings.public_url
    )


def redirect_uri(settings: Settings) -> str:
    return f"{(settings.public_url or '').rstrip('/')}/api/v1/auth/oidc/callback"


# -- signed values kept by the browser ------------------------------------------------------
def _mac(settings: Settings, purpose: str, payload: bytes) -> bytes:
    assert settings.oidc_client_secret is not None
    secret = settings.oidc_client_secret.get_secret_value().encode()
    key = hashlib.sha256(b"dbcl-oidc:" + purpose.encode() + b":" + secret).digest()
    return hmac.new(key, payload, hashlib.sha256).digest()


def seal(settings: Settings, purpose: str, data: dict[str, str]) -> str:
    body = {**data, "exp": int(time.time()) + FLOW_TTL_S}
    payload = base64.urlsafe_b64encode(json.dumps(body).encode())
    return f"{payload.decode()}.{_mac(settings, purpose, payload).hex()}"


def unseal(settings: Settings, purpose: str, value: str | None) -> dict[str, Any]:
    payload, _, mac = (value or "").partition(".")
    expected = _mac(settings, purpose, payload.encode()).hex()
    if not hmac.compare_digest(mac.encode(), expected.encode()):
        raise OidcError("expired")
    data: dict[str, Any] = json.loads(base64.urlsafe_b64decode(payload))
    if data["exp"] < time.time():
        raise OidcError("expired")
    return data


# -- the provider ---------------------------------------------------------------------------
class Provider:
    """Reads the provider's published settings and keys, and remembers them for an hour."""

    def __init__(self, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport
        self._metadata: tuple[float, str, dict[str, Any]] | None = None
        self._keys: tuple[float, str, list[dict[str, Any]]] | None = None

    async def _request(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=15, transport=self._transport) as client:
                response = await client.request(method, url, **kwargs)
            body = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OidcError("unavailable", type(exc).__name__) from exc
        if not response.is_success or not isinstance(body, dict):
            raise OidcError("unavailable", f"HTTP {response.status_code} from the provider")
        return body

    async def metadata(self, settings: Settings) -> dict[str, Any]:
        issuer = settings.oidc_issuer or ""
        if (
            self._metadata is None
            or self._metadata[1] != issuer
            or self._metadata[0] < time.time() - CACHE_S
        ):
            found = await self._request(
                "GET", issuer.rstrip("/") + "/.well-known/openid-configuration"
            )
            if found.get("issuer") != issuer:
                raise OidcError("unavailable", "the provider calls itself by another name")
            self._metadata = (time.time(), issuer, found)
        return self._metadata[2]

    async def _key(self, settings: Settings, kid: str | None) -> jwt.PyJWK:
        uri = (await self.metadata(settings))["jwks_uri"]
        for fresh in (False, True):
            if (
                fresh
                or self._keys is None
                or self._keys[1] != uri
                or self._keys[0] < time.time() - CACHE_S
            ):
                keys = (await self._request("GET", uri)).get("keys", [])
                self._keys = (time.time(), uri, keys)
            usable = [
                k
                for k in self._keys[2]
                if k.get("use", "sig") == "sig" and k.get("kty") != "oct"
                and (kid is None or k.get("kid") == kid)
            ]  # fmt: skip
            if len(usable) == 1:
                return jwt.PyJWK(usable[0])
        raise OidcError("rejected", "the ID token names no known key")

    async def start(self, settings: Settings) -> tuple[str, str]:
        """(address to send the browser to, value of the flow cookie)."""
        state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        endpoint = str((await self.metadata(settings))["authorization_endpoint"])
        query = urlencode(
            {
                "response_type": "code",
                "client_id": settings.oidc_client_id,
                "redirect_uri": redirect_uri(settings),
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge.decode().rstrip("="),
                "code_challenge_method": "S256",
            }
        )
        flow = {"state": state, "nonce": nonce, "verifier": verifier}
        return f"{endpoint}{'&' if '?' in endpoint else '?'}{query}", seal(settings, "flow", flow)

    async def finish(self, settings: Settings, flow: dict[str, Any], code: str) -> Claims:
        assert settings.oidc_client_id is not None and settings.oidc_client_secret is not None
        token = await self._request(
            "POST",
            str((await self.metadata(settings))["token_endpoint"]),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri(settings),
                "code_verifier": flow["verifier"],
            },
            auth=(settings.oidc_client_id, settings.oidc_client_secret.get_secret_value()),
            headers={"accept": "application/json"},
        )
        try:
            raw = str(token["id_token"])
            key = await self._key(settings, jwt.get_unverified_header(raw).get("kid"))
            claims = jwt.decode(
                raw,
                key,
                algorithms=ALGORITHMS,
                audience=settings.oidc_client_id,
                issuer=settings.oidc_issuer,
                leeway=60,
                options={"require": ["exp", "iat", "sub", "aud", "iss"]},
            )
        except (KeyError, jwt.PyJWTError) as exc:
            raise OidcError("rejected", type(exc).__name__) from exc
        if not hmac.compare_digest(str(claims.get("nonce", "")), flow["nonce"]):
            raise OidcError("rejected", "nonce")
        if claims.get("azp", settings.oidc_client_id) != settings.oidc_client_id:
            raise OidcError("rejected", "azp")
        email = claims.get("email")
        return Claims(
            issuer=str(claims["iss"]),
            subject=str(claims["sub"]),
            email=str(email).strip().lower() if email else None,
            email_verified=claims.get("email_verified") is True,
            name=str(claims["name"]) if claims.get("name") else None,
        )


# -- accounts -------------------------------------------------------------------------------
async def find_or_create(db: AsyncSession, settings: Settings, claims: Claims) -> tuple[User, bool]:
    """(account, whether it is new). The provider's identifier decides; the address only helps
    the first time, and only when both the provider and this platform have confirmed it."""
    known = await db.scalar(
        select(User)
        .join(UserIdentity, UserIdentity.user_id == User.id)
        .where(UserIdentity.issuer == claims.issuer, UserIdentity.subject == claims.subject)
    )
    if known is not None:
        if not known.is_active:
            raise OidcError("inactive")
        return known, False
    if not claims.email or not claims.email_verified:
        raise OidcError("email_unverified")
    domains = [d.lower() for d in settings.oidc_allowed_domains]
    if domains and claims.email.rpartition("@")[2] not in domains:
        raise OidcError("domain")
    user = await db.scalar(select(User).where(User.email == claims.email))
    created = user is None
    if user is None:
        if not settings.registration_enabled and not domains:
            raise OidcError("closed")
        user = User(
            email=claims.email,
            display_name=(claims.name or claims.email.partition("@")[0])[:120],
            email_verified_at=datetime.now(UTC),
        )
        db.add(user)
    elif not user.is_active:
        raise OidcError("inactive")
    elif user.email_verified_at is None:
        # Anyone can register an address that is not theirs and wait for its owner.
        raise OidcError("link_unverified")
    try:
        async with db.begin_nested():
            await db.flush()
            db.add(UserIdentity(user_id=user.id, issuer=claims.issuer, subject=claims.subject))
            await db.flush()
    except IntegrityError as exc:
        raise OidcError("already_linked") from exc
    return user, created


def pending_user(settings: Settings, cookie: str | None) -> uuid.UUID:
    return uuid.UUID(unseal(settings, "code", cookie)["user"])
