from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.conftest import PASSWORD

REGISTER = "/api/v1/auth/register"
LOGIN = "/api/v1/auth/login"
ME = "/api/v1/auth/me"


async def test_register_sets_secure_cookies_and_returns_user(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        REGISTER,
        json={"email": "Alice@Example.com", "password": PASSWORD, "display_name": "Alice"},
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["email"] == "alice@example.com"
    assert "password" not in body and "password_hash" not in body
    cookies = resp.headers.get_list("set-cookie")
    session_cookie = next(c for c in cookies if c.startswith("dbcl_session="))
    csrf_cookie = next(c for c in cookies if c.startswith("dbcl_csrf="))
    assert "HttpOnly" in session_cookie and "SameSite=lax" in session_cookie
    assert "HttpOnly" not in csrf_cookie
    me = await client.get(ME)
    assert me.status_code == 200 and me.json()["email"] == "alice@example.com"


async def test_session_token_is_stored_hashed(
    client: httpx.AsyncClient, owner_engine: AsyncEngine
) -> None:
    resp = await client.post(
        REGISTER, json={"email": "h@example.com", "password": PASSWORD, "display_name": "H"}
    )
    assert resp.status_code == 201, resp.text
    raw = client.cookies.get("dbcl_session")
    async with owner_engine.connect() as conn:
        stored = (await conn.execute(text("SELECT token_hash FROM user_sessions"))).scalar_one()
        pw = (await conn.execute(text("SELECT password_hash FROM users"))).scalar_one()
    assert raw and stored != raw and len(stored) == 64
    assert pw.startswith("$argon2id$") and PASSWORD not in pw


async def test_duplicate_email_conflict(client: httpx.AsyncClient) -> None:
    payload = {"email": "dup@example.com", "password": PASSWORD, "display_name": "D"}
    assert (await client.post(REGISTER, json=payload)).status_code == 201
    async with httpx.AsyncClient(transport=client._transport, base_url="http://testserver") as c2:
        resp = await c2.post(REGISTER, json={**payload, "email": "DUP@example.com"})
    assert resp.status_code == 409
    assert resp.headers["content-type"] == "application/problem+json"
    assert resp.json()["code"] == "conflict"


async def test_password_policy(client: httpx.AsyncClient) -> None:
    short = await client.post(
        REGISTER, json={"email": "p@example.com", "password": "Zq9#xk", "display_name": "P"}
    )
    assert short.status_code == 422
    assert "Zq9#xk" not in short.text  # submitted values are never echoed back
    repetitive = await client.post(
        REGISTER,
        json={"email": "p@example.com", "password": "aaaaaaaaaaaaaaaa", "display_name": "P"},
    )
    assert repetitive.status_code == 400
    weak = "xyz-patrick-12345"  # gitleaks:allow (synthetic test value)
    contains_email = await client.post(
        REGISTER, json={"email": "patrick@example.com", "password": weak, "display_name": "P"}
    )
    assert contains_email.status_code == 400


async def test_login_and_generic_failure_message(make_user: Any, client: httpx.AsyncClient) -> None:
    await make_user("bob@example.com")
    ok = await client.post(LOGIN, json={"email": "bob@example.com", "password": PASSWORD})
    assert ok.status_code == 200
    wrong_pw = await client.post(LOGIN, json={"email": "bob@example.com", "password": "nope"})
    no_user = await client.post(LOGIN, json={"email": "nobody@example.com", "password": "nope"})
    assert wrong_pw.status_code == no_user.status_code == 401
    assert wrong_pw.json()["detail"] == no_user.json()["detail"]


async def test_unauthenticated_requests_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.get(ME)
    assert resp.status_code == 401
    assert resp.json()["code"] == "authentication_required"
    client.cookies.set("dbcl_session", "forged-token")
    assert (await client.get(ME)).status_code == 401


async def test_csrf_required_for_state_changes(make_user: Any) -> None:
    user = await make_user("csrf@example.com")
    missing = await user.client.post("/api/v1/organizations", json={"name": "X"})
    assert missing.status_code == 403 and missing.json()["code"] == "csrf_failed"
    wrong = await user.client.post(
        "/api/v1/organizations", json={"name": "X"}, headers={"X-CSRF-Token": "not-the-token"}
    )
    assert wrong.status_code == 403
    ok = await user.post("/api/v1/organizations", json={"name": "X"})
    assert ok.status_code == 201


async def test_csrf_token_is_bound_to_session(make_user: Any) -> None:
    alice = await make_user("a1@example.com")
    bob = await make_user("b1@example.com")
    bob_token = bob.client.cookies.get("dbcl_csrf")
    resp = await alice.client.post(
        "/api/v1/organizations", json={"name": "X"}, headers={"X-CSRF-Token": bob_token}
    )
    assert resp.status_code == 403


async def test_logout_revokes_session(make_user: Any) -> None:
    user = await make_user("out@example.com")
    token = user.client.cookies.get("dbcl_session")
    assert (await user.post("/api/v1/auth/logout")).status_code == 204
    user.client.cookies.set("dbcl_session", token)  # replaying the old cookie must fail
    assert (await user.get(ME)).status_code == 401


async def test_logout_all_revokes_every_session(make_user: Any, client: httpx.AsyncClient) -> None:
    user = await make_user("all@example.com")
    await client.post(LOGIN, json={"email": "all@example.com", "password": PASSWORD})
    assert (await client.get(ME)).status_code == 200
    assert (await user.post("/api/v1/auth/logout-all")).status_code == 204
    assert (await client.get(ME)).status_code == 401


async def test_login_rate_limited(make_user: Any, client: httpx.AsyncClient) -> None:
    await make_user("rl@example.com")
    statuses = [
        (await client.post(LOGIN, json={"email": "rl@example.com", "password": "bad"})).status_code
        for _ in range(12)
    ]
    assert statuses[:10] == [401] * 10
    assert statuses[-1] == 429


async def test_non_json_body_rejected(client: httpx.AsyncClient) -> None:
    resp = await client.post(
        LOGIN,
        content=b"email=a&password=b",
        headers={"content-type": "application/x-www-form-urlencoded"},
    )
    assert resp.status_code == 415


async def test_inactive_user_cannot_use_session(make_user: Any, owner_engine: AsyncEngine) -> None:
    user = await make_user("inactive@example.com")
    async with owner_engine.begin() as conn:
        await conn.execute(text("UPDATE users SET is_active = false"))
    assert (await user.get(ME)).status_code == 401
