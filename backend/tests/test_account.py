"""Two-factor authentication, password reset and change, session list."""

from __future__ import annotations

import base64
import re
import time
from collections.abc import Iterator
from email.message import Message
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.handlers import Message as MessageHandler

from app import admin
from app.core import totp
from app.core.config import Settings
from app.core.db import Database
from tests.conftest import PASSWORD, TEST_KEK

AUTH = "/api/v1/auth"
ORGS = "/api/v1/organizations"
NEW_PASSWORD = "a-completely-new-passphrase"


@pytest.mark.parametrize(
    ("at", "expected"),
    [(59, "94287082"), (1111111109, "07081804"), (20000000000, "65353130")],
)
def test_codes_match_the_rfc_6238_vectors(at: int, expected: str) -> None:
    assert totp.code_at(b"12345678901234567890", at // 30, digits=8) == expected


def test_a_code_cannot_be_used_twice() -> None:
    secret, now = b"x" * 20, 1_700_000_000.0
    code = totp.code_at(secret, int(now // 30))
    step = totp.matching_step(secret, code, now, None)
    assert step is not None
    assert totp.matching_step(secret, code, now + 5, step) is None
    assert totp.matching_step(secret, code, now + 90, None) is None  # too old


def _code(secret_text: str, offset: int = 0) -> str:
    padded = secret_text + "=" * (-len(secret_text) % 8)
    return totp.code_at(base64.b32decode(padded), int(time.time() // 30) + offset)


async def _enable(user: Any) -> tuple[str, list[str]]:
    setup = await user.post(f"{AUTH}/mfa/setup", json={"password": PASSWORD})
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert parse_qs(urlparse(setup.json()["otpauth_uri"]).query)["secret"] == [secret]
    # The previous step, so that the current one is still unused for the login.
    done = await user.post(f"{AUTH}/mfa/enable", json={"code": _code(secret, -1)})
    assert done.status_code == 200, done.text
    return secret, done.json()["recovery_codes"]


async def _login(client: httpx.AsyncClient, email: str, **extra: str) -> httpx.Response:
    return await client.post(f"{AUTH}/login", json={"email": email, "password": PASSWORD, **extra})


async def test_login_needs_the_second_factor(make_user: Any, client: httpx.AsyncClient) -> None:
    user = await make_user("mfa@example.com")
    assert (await _login(client, user.email)).status_code == 200  # not on yet
    secret, recovery = await _enable(user)
    client.cookies.clear()

    missing = await _login(client, user.email)
    assert missing.status_code == 401 and missing.json()["code"] == "mfa_required"
    assert "set-cookie" not in missing.headers
    wrong_password = await client.post(
        f"{AUTH}/login", json={"email": user.email, "password": "not-the-password"}
    )
    assert wrong_password.json()["code"] == "invalid_credentials"  # reveals nothing about MFA
    wrong = await _login(client, user.email, code="000000")
    assert wrong.status_code == 401 and wrong.json()["code"] == "invalid_mfa_code"

    code = _code(secret)
    assert (await _login(client, user.email, code=code)).status_code == 200
    assert (await _login(client, user.email, code=code)).status_code == 401  # replay

    assert (await _login(client, user.email, code=recovery[0].upper())).status_code == 200
    assert (await _login(client, user.email, code=recovery[0])).status_code == 401
    state = (await user.get(f"{AUTH}/security")).json()
    assert (state["mfa_enabled"], state["recovery_codes_left"]) == (True, 9)

    off = {"password": PASSWORD, "code": recovery[1]}
    assert (
        await user.post(f"{AUTH}/mfa/disable", json={**off, "code": "zzzzzz"})
    ).status_code == 401
    assert (await user.post(f"{AUTH}/mfa/disable", json=off)).status_code == 204
    assert (await _login(client, user.email)).status_code == 200


async def test_an_unconfirmed_setup_changes_nothing(
    make_user: Any, client: httpx.AsyncClient
) -> None:
    user = await make_user("half@example.com")
    assert (await user.post(f"{AUTH}/mfa/setup", json={"password": "wrong"})).status_code == 400
    await user.post(f"{AUTH}/mfa/setup", json={"password": PASSWORD})
    assert (await user.post(f"{AUTH}/mfa/enable", json={"code": "000000"})).status_code == 401
    assert (await _login(client, user.email)).status_code == 200


async def test_key_rotation_and_operator_reset(
    make_user: Any, client: httpx.AsyncClient, settings: Settings
) -> None:
    user = await make_user("lost@example.com")
    await _enable(user)
    database = Database(settings)
    rotated = settings.model_copy(
        update={
            "secrets_kek": Settings(secrets_kek=base64.b64encode(b"n" * 32).decode()).secrets_kek,
            "secrets_kek_id": "next",
            "secrets_previous_keks": Settings(
                secrets_previous_keks=f"local-1:{TEST_KEK}"
            ).secrets_previous_keks,
        }
    )
    try:
        assert await admin.rewrap_keys(database, rotated) == 1
        assert await admin.rewrap_keys(database, rotated) == 0
        await admin.disable_mfa(database, user.email)
    finally:
        await database.dispose()
    client.cookies.clear()
    assert (await _login(client, user.email)).status_code == 200


class _Inbox(MessageHandler):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[Message] = []

    def handle_message(self, message: Message) -> None:
        self.messages.append(message)


@pytest.fixture
def inbox(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Inbox]:
    """A real SMTP server on a local port."""
    handler = _Inbox()
    controller = Controller(handler, hostname="127.0.0.1", port=18025)
    controller.start()
    monkeypatch.setattr(settings, "smtp_host", "127.0.0.1")
    monkeypatch.setattr(settings, "smtp_port", 18025)
    monkeypatch.setattr(settings, "smtp_security", "none")
    monkeypatch.setattr(settings, "mail_from", "noreply@example.com")
    monkeypatch.setattr(settings, "public_url", "https://app.example.com")
    yield handler
    controller.stop()


async def test_password_reset_by_email(
    make_user: Any, client: httpx.AsyncClient, inbox: _Inbox
) -> None:
    user = await make_user("reset@example.com")
    unknown = await client.post(f"{AUTH}/password-reset", json={"email": "nobody@example.com"})
    known = await client.post(f"{AUTH}/password-reset", json={"email": "Reset@example.com"})
    assert (unknown.status_code, unknown.text) == (known.status_code, known.text) == (202, "null")
    resets = [m for m in inbox.messages if str(m["Subject"]).startswith("Reset")]
    assert [m["To"] for m in resets] == [user.email]
    text = bytes(resets[0].get_payload(decode=True)).decode()
    found = re.search(r"https://app\.example\.com/reset-password#token=(\S+)", text)
    assert found
    token = found[1]

    weak = await client.post(
        f"{AUTH}/password-reset/confirm", json={"token": token, "new_password": "aaaaaaaaaaaaaa"}
    )
    assert weak.status_code == 400  # and the link still works:
    body = {"token": token, "new_password": NEW_PASSWORD}
    assert (await client.post(f"{AUTH}/password-reset/confirm", json=body)).status_code == 204
    assert (await client.post(f"{AUTH}/password-reset/confirm", json=body)).status_code == 400
    assert (await user.get(f"{AUTH}/me")).status_code == 401  # every session is signed out
    assert (await _login(client, user.email)).status_code == 401
    login = await client.post(f"{AUTH}/login", json={"email": user.email, "password": NEW_PASSWORD})
    assert login.status_code == 200


async def test_reset_links_expire_and_replace_each_other(
    make_user: Any, client: httpx.AsyncClient, settings: Settings, owner_engine: Any
) -> None:
    from sqlalchemy import text

    user = await make_user("link@example.com")
    database = Database(settings)
    try:
        first = (await admin.reset_link(database, settings, user.email)).split("token=")[1]
        second = (await admin.reset_link(database, settings, user.email)).split("token=")[1]
    finally:
        await database.dispose()
    for token in (first, second):
        if token == second:
            async with owner_engine.begin() as conn:
                await conn.execute(text("update password_resets set expires_at = now()"))
        body = {"token": token, "new_password": NEW_PASSWORD}
        assert (await client.post(f"{AUTH}/password-reset/confirm", json=body)).status_code == 400


async def test_reset_without_email_says_so(client: httpx.AsyncClient) -> None:
    response = await client.post(f"{AUTH}/password-reset", json={"email": "a@example.com"})
    assert response.status_code == 409


async def test_password_change_and_sessions(make_user: Any, client: httpx.AsyncClient) -> None:
    user = await make_user("sessions@example.com")
    other = await make_user("other@example.com")
    assert (await _login(client, user.email)).status_code == 200
    listed = (await user.get(f"{AUTH}/sessions")).json()
    assert len(listed) == 2 and sum(s["current"] for s in listed) == 1
    foreign = next(s["id"] for s in listed if not s["current"])
    assert (await other.delete(f"{AUTH}/sessions/{foreign}")).status_code == 404
    assert (await user.delete(f"{AUTH}/sessions/{foreign}")).status_code == 204
    assert (await client.get(f"{AUTH}/me")).status_code == 401

    assert (await _login(client, user.email)).status_code == 200
    wrong = {"current_password": "nope", "new_password": NEW_PASSWORD}
    assert (await user.post(f"{AUTH}/password", json=wrong)).status_code == 400
    right = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
    assert (await user.post(f"{AUTH}/password", json=right)).status_code == 204
    assert (await user.get(f"{AUTH}/me")).status_code == 200
    assert (await client.get(f"{AUTH}/me")).status_code == 401


def _verification(inbox: _Inbox, to: str) -> str:
    mail = [m for m in inbox.messages if m["To"] == to and "Confirm" in str(m["Subject"])][-1]
    text = bytes(mail.get_payload(decode=True)).decode()
    found = re.search(r"https://app\.example\.com/verify-email#token=(\S+)", text)
    assert found
    return found[1]


async def test_email_is_confirmed_with_the_link(make_user: Any, inbox: _Inbox) -> None:
    alice = await make_user("alice-mail@example.com")
    mallory = await make_user("mallory-mail@example.com")
    assert (await alice.get(f"{AUTH}/me")).json()["email_verified_at"] is None
    state = (await alice.get(f"{AUTH}/security")).json()
    assert (state["email_verified"], state["email_delivery"]) == (False, True)
    first = _verification(inbox, alice.email)
    assert (await alice.post(f"{AUTH}/email-verification")).status_code == 202
    second = _verification(inbox, alice.email)
    confirm = f"{AUTH}/email-verification/confirm"
    # A newer link replaces the older one, and a link works only for its own account.
    assert (await alice.post(confirm, json={"token": first})).status_code == 400
    assert (await mallory.post(confirm, json={"token": second})).status_code == 400
    assert (await alice.post(confirm, json={"token": second})).status_code == 204
    assert (await alice.post(confirm, json={"token": second})).status_code == 400
    assert (await alice.get(f"{AUTH}/me")).json()["email_verified_at"] is not None
    assert (await alice.post(f"{AUTH}/email-verification")).status_code == 409


async def test_verification_links_expire_and_need_a_session(
    make_user: Any, client: httpx.AsyncClient, inbox: _Inbox, owner_engine: Any
) -> None:
    from sqlalchemy import text

    user = await make_user("late-mail@example.com")
    token = _verification(inbox, user.email)
    body = {"token": token}
    client.cookies.clear()
    assert (await client.post(f"{AUTH}/email-verification/confirm", json=body)).status_code == 401
    async with owner_engine.begin() as conn:
        stored = await conn.scalars(text("select token_hash from email_verifications"))
        assert token not in set(stored)
        await conn.execute(text("update email_verifications set expires_at = now()"))
    assert (await user.post(f"{AUTH}/email-verification/confirm", json=body)).status_code == 400


async def test_required_verification_blocks_everything_else(
    make_user: Any, inbox: _Inbox, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await make_user("owner-mail@example.com")
    org = (await owner.post(ORGS, json={"name": "Acme", "slug": "acme-mail"})).json()["id"]
    monkeypatch.setattr(settings, "email_verification_required", True)
    refused = [
        await owner.get(ORGS), await owner.get(f"{ORGS}/{org}"),
        await owner.post(ORGS, json={"name": "Other", "slug": "other-mail"}),
        await owner.post(f"{AUTH}/invitations/accept", json={"token": "x" * 40}),
    ]  # fmt: skip
    assert {(r.status_code, r.json()["code"]) for r in refused} == {
        (403, "email_verification_required")
    }
    assert (await owner.get(f"{AUTH}/me")).json()["must_verify_email"] is True
    body = {"token": _verification(inbox, owner.email)}
    assert (await owner.post(f"{AUTH}/email-verification/confirm", json=body)).status_code == 204
    assert (await owner.get(f"{AUTH}/me")).json()["must_verify_email"] is False
    assert (await owner.get(f"{ORGS}/{org}")).status_code == 200


async def test_verification_without_email_and_by_the_operator(
    make_user: Any, settings: Settings
) -> None:
    user = await make_user("quiet-mail@example.com")
    assert (await user.post(f"{AUTH}/email-verification")).status_code == 409
    with pytest.raises(ValueError, match="DBCL_EMAIL_VERIFICATION_REQUIRED"):
        Settings(email_verification_required=True)
    database = Database(settings)
    try:
        await admin.verify_email(database, user.email)
        await admin.create_user(database, "operator-made@example.com", "Op", PASSWORD)
    finally:
        await database.dispose()
    assert (await user.get(f"{AUTH}/security")).json()["email_verified"] is True
