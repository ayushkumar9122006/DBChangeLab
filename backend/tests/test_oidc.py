"""Single sign-on.

The provider is a fake that signs real tokens with its own key, so that every kind of bad answer
can be given; ``test_sign_in_through_dex`` goes through a real one (Dex, in a container) and runs
when ``DBCL_TEST_DEX=1``.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import subprocess
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urljoin, urlsplit

import bcrypt
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from app.auth import oidc, oidc_router
from app.auth.models import User
from app.core import totp
from tests.conftest import PASSWORD

AUTH = "/api/v1/auth"
ISSUER = "https://id.example.test"
CLIENT, SECRET = "dbchangelab", "made-up-client-secret"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeProvider:
    def __init__(self) -> None:
        self.claims: dict[str, Any] = {}
        self.sign_with, self.alg, self.challenge = KEY, "RS256", ""

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/.well-known/openid-configuration":
            return httpx.Response(200, json={
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/keys",
            })  # fmt: skip
        if request.url.path == "/keys":
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
            return httpx.Response(200, json={"keys": [{**jwk, "kid": "k1", "use": "sig"}]})
        assert request.url.path == "/token"
        form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
        login = base64.b64encode(f"{CLIENT}:{SECRET}".encode()).decode()
        digest = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest())
        if (
            request.headers["authorization"] != f"Basic {login}"
            or digest.decode().rstrip("=") != self.challenge
            or form["code"] != "good"
        ):
            return httpx.Response(400, json={"error": "invalid_grant"})
        token = jwt.encode(self.claims, self.sign_with, self.alg, headers={"kid": "k1"})
        return httpx.Response(200, json={"id_token": token, "access_token": "unused"})


@pytest.fixture
def fake(app: Any) -> Iterator[FakeProvider]:
    provider = FakeProvider()
    original, settings = oidc_router.provider, app.state.settings
    oidc_router.provider = oidc.Provider(httpx.MockTransport(provider.handle))
    app.state.settings = settings.model_copy(update={
        "oidc_issuer": ISSUER, "oidc_client_id": CLIENT, "oidc_client_secret": SecretStr(SECRET),
        "public_url": "http://test", "oidc_label": "Example ID",
    })  # fmt: skip
    yield provider
    oidc_router.provider, app.state.settings = original, settings


@pytest.fixture
async def browser(app: Any, owner_engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:
        yield c


async def _sign_in(
    browser: httpx.AsyncClient, fake: FakeProvider, *, code: str = "good", **claims: Any
) -> str:
    """Where the browser ends up."""
    started = await browser.get(f"{AUTH}/oidc/start")
    assert started.status_code == 303, started.text
    query = {k: v[0] for k, v in parse_qs(urlsplit(started.headers["location"]).query).items()}
    assert query["redirect_uri"] == f"http://test{AUTH}/oidc/callback"
    fake.challenge = query["code_challenge"]
    now = int(time.time())
    fake.claims = {
        "iss": ISSUER, "aud": CLIENT, "sub": "person-1", "iat": now, "exp": now + 300,
        "nonce": query["nonce"], "email": "Sam@Example.com", "email_verified": True,
        "name": "Sam Doe",
    } | claims  # fmt: skip
    fake.claims = {k: v for k, v in fake.claims.items() if v is not None}
    back = await browser.get(
        f"{AUTH}/oidc/callback", params={"code": code, "state": query["state"]}
    )
    assert back.status_code == 303, back.text
    return back.headers["location"].removeprefix("http://test")


async def test_first_and_later_sign_in(browser: httpx.AsyncClient, fake: FakeProvider) -> None:
    assert (await browser.get(f"{AUTH}/options")).json() == {"sso_label": "Example ID"}
    assert await _sign_in(browser, fake) == "/"
    me = (await browser.get(f"{AUTH}/me")).json()
    assert (me["email"], me["display_name"]) == ("sam@example.com", "Sam Doe")
    assert (await browser.get(f"{AUTH}/security")).json()["email_verified"] is True
    # The provider's identifier decides, not the address.
    browser.cookies.clear()
    assert await _sign_in(browser, fake, email="sam.new@example.com") == "/"
    assert (await browser.get(f"{AUTH}/me")).json()["id"] == me["id"]
    browser.cookies.clear()
    assert await _sign_in(browser, fake, sub="person-2") == "/login?sso_error=already_linked"
    # An account without a password cannot be entered with one.
    login = {"email": "sam@example.com", "password": PASSWORD}
    assert (await browser.post(f"{AUTH}/login", json=login)).status_code == 401


@pytest.mark.parametrize(
    ("claims", "error"),
    [
        ({"aud": "someone-else"}, "rejected"),
        ({"iss": "https://evil.example.test"}, "rejected"),
        ({"nonce": "other"}, "rejected"),
        ({"exp": 1}, "rejected"),
        ({"azp": "someone-else"}, "rejected"),
        ({"email_verified": False}, "email_unverified"),
        ({"email_verified": "true"}, "email_unverified"),
        ({"email": None}, "email_unverified"),
        ({"code": "bad"}, "unavailable"),
    ],
)
async def test_bad_answers_are_refused(
    browser: httpx.AsyncClient, fake: FakeProvider, claims: dict[str, Any], error: str
) -> None:
    assert await _sign_in(browser, fake, **claims) == f"/login?sso_error={error}"
    assert (await browser.get(f"{AUTH}/me")).status_code == 401


async def test_forged_tokens_and_states_are_refused(
    browser: httpx.AsyncClient, fake: FakeProvider
) -> None:
    fake.sign_with = OTHER
    assert await _sign_in(browser, fake) == "/login?sso_error=rejected"
    fake.sign_with, fake.alg = "x" * 64, "HS256"  # type: ignore[assignment]
    assert await _sign_in(browser, fake) == "/login?sso_error=rejected"
    started = await browser.get(f"{AUTH}/oidc/start")
    state = parse_qs(urlsplit(started.headers["location"]).query)["state"][0]
    callback = f"{AUTH}/oidc/callback"
    wrong = await browser.get(callback, params={"code": "good", "state": "other"})
    assert wrong.headers["location"].endswith("sso_error=expired")
    # Another browser cannot finish the sign-in.
    browser.cookies.clear()
    stolen = await browser.get(callback, params={"code": "good", "state": state})
    assert stolen.headers["location"].endswith("sso_error=expired")


async def test_an_account_is_linked_only_when_its_address_was_confirmed(
    browser: httpx.AsyncClient, fake: FakeProvider, make_user: Any, owner_engine: AsyncEngine
) -> None:
    user = await make_user("sam@example.com")
    assert await _sign_in(browser, fake) == "/login?sso_error=link_unverified"
    async with owner_engine.begin() as conn:
        await conn.execute(
            User.__table__.update()  # type: ignore[attr-defined]
            .where(User.email == user.email)
            .values(email_verified_at=User.created_at)
        )
    assert await _sign_in(browser, fake) == "/"
    assert (await browser.get(f"{AUTH}/me")).json()["id"] == (await user.get(f"{AUTH}/me")).json()[
        "id"
    ]

    # Two-factor authentication of the account is still asked for.
    setup = (await user.post(f"{AUTH}/mfa/setup", json={"password": PASSWORD})).json()
    secret = base64.b32decode(setup["secret"] + "=" * (-len(setup["secret"]) % 8))
    step = int(time.time()) // 30
    enabled = await user.post(f"{AUTH}/mfa/enable", json={"code": totp.code_at(secret, step)})
    recovery = enabled.json()["recovery_codes"][0]
    browser.cookies.clear()
    assert await _sign_in(browser, fake) == "/login?sso=code"
    assert (await browser.get(f"{AUTH}/me")).status_code == 401
    assert (await browser.post(f"{AUTH}/oidc/code", json={"code": "000000"})).status_code == 401
    assert (await browser.post(f"{AUTH}/oidc/code", json={"code": recovery})).status_code == 200
    assert (await browser.get(f"{AUTH}/me")).status_code == 200


async def test_who_may_get_an_account(
    browser: httpx.AsyncClient, fake: FakeProvider, app: Any
) -> None:
    allowed = app.state.settings
    app.state.settings = allowed.model_copy(update={"registration_enabled": False})
    assert await _sign_in(browser, fake) == "/login?sso_error=closed"
    domains = {"registration_enabled": False, "oidc_allowed_domains": ["example.com"]}
    app.state.settings = allowed.model_copy(update=domains)
    outside = await _sign_in(browser, fake, email="sam@notexample.com")
    assert outside == "/login?sso_error=domain"
    assert await _sign_in(browser, fake) == "/"


async def test_without_a_provider(browser: httpx.AsyncClient) -> None:
    assert (await browser.get(f"{AUTH}/options")).json() == {"sso_label": None}
    assert (await browser.get(f"{AUTH}/oidc/start")).status_code == 404
    assert (await browser.post(f"{AUTH}/oidc/code", json={"code": "000000"})).status_code == 401


@pytest.fixture
def dex(tmp_path: Path) -> Iterator[str]:
    issuer = "http://127.0.0.1:15556/dex"
    password = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt(10)).decode()
    (tmp_path / "config.json").write_text(json.dumps({
        "issuer": issuer, "storage": {"type": "memory"}, "web": {"http": "0.0.0.0:5556"},
        "oauth2": {"skipApprovalScreen": True}, "enablePasswordDB": True,
        "staticClients": [{"id": CLIENT, "name": "DBChangeLab", "secret": SECRET,
                           "redirectURIs": [f"http://test{AUTH}/oidc/callback"]}],
        "staticPasswords": [{"email": "dex@example.com", "username": "Dex Person",
                             "userID": "42", "hash": password}],
    }))  # fmt: skip
    tmp_path.chmod(0o755)
    run = ["docker", "run", "-d", "--rm", "-p", "127.0.0.1:15556:5556", "-v",
           f"{tmp_path}:/etc/test:ro", "dexidp/dex:v2.41.1", "dex", "serve",
           "/etc/test/config.json"]  # fmt: skip
    container = subprocess.run(  # noqa: S603
        run, capture_output=True, text=True, check=True
    ).stdout.strip()
    try:
        for _ in range(100):
            try:
                if httpx.get(f"{issuer}/.well-known/openid-configuration").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        yield issuer
    finally:
        stop = ["docker", "stop", "-t", "1", container]
        subprocess.run(stop, capture_output=True, check=False)  # noqa: S603


@pytest.mark.skipif(os.environ.get("DBCL_TEST_DEX") != "1", reason="set DBCL_TEST_DEX=1")
async def test_sign_in_through_dex(
    app: Any, browser: httpx.AsyncClient, fake: FakeProvider, dex: str
) -> None:
    oidc_router.provider = oidc.Provider()  # over the network
    app.state.settings = app.state.settings.model_copy(update={"oidc_issuer": dex})
    started = await browser.get(f"{AUTH}/oidc/start")
    async with httpx.AsyncClient(follow_redirects=True) as web:  # what a person does at Dex
        page = await web.get(started.headers["location"])
        action = re.search(r'<form[^>]+action="([^"]+)"', page.text)
        assert action, page.text
        answer = await web.post(
            urljoin(str(page.url), html.unescape(action[1])),
            data={"login": "dex@example.com", "password": PASSWORD},
            follow_redirects=False,
        )
        while not answer.headers["location"].startswith("http://test"):
            answer = await web.get(
                urljoin(str(answer.url), answer.headers["location"]), follow_redirects=False
            )
    back = await browser.get(answer.headers["location"])
    assert back.headers["location"] == "http://test/", back.headers["location"]
    me = (await browser.get(f"{AUTH}/me")).json()
    assert (me["email"], me["display_name"]) == ("dex@example.com", "Dex Person")
    # The code works once.
    assert "sso_error" in (await browser.get(answer.headers["location"])).headers["location"]
