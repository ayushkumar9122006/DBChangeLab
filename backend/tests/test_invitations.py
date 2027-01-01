"""Invitations by email or link, and organizations that require two-factor authentication."""

from __future__ import annotations

import re
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.core.config import Settings
from tests.conftest import PASSWORD
from tests.test_account import _enable, _Inbox, inbox  # noqa: F401

ORGS, AUTH = "/api/v1/organizations", "/api/v1/auth"


def _token(link: str) -> str:
    return link.partition("#token=")[2]


async def _invite(owner: Any, org: str, email: str, role: str = "analyst") -> str:
    r = await owner.post(f"{ORGS}/{org}/invitations", json={"email": email, "role": role})
    assert r.status_code == 201, r.text
    return _token(r.json()["link"])


async def _register(client: httpx.AsyncClient, email: str, token: str) -> httpx.Response:
    return await client.post(
        f"{AUTH}/register",
        json={"email": email, "password": PASSWORD, "display_name": "New", "invitation": token},
    )


async def test_a_new_person_joins_by_email_while_sign_up_is_closed(
    make_user: Any,
    client: httpx.AsyncClient,
    inbox: _Inbox,  # noqa: F811
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = await make_user("owner@example.com")
    org = (await owner.create_org("Secret name"))["id"]
    monkeypatch.setattr(settings, "registration_enabled", False)
    r = await owner.post(
        f"{ORGS}/{org}/invitations", json={"email": "New@example.com", "role": "analyst"}
    )
    assert r.status_code == 201 and r.json()["link"] is None  # it went by email
    invites = [m for m in inbox.messages if "/invitation#" in str(m.get_payload())]
    assert [m["To"] for m in invites] == ["new@example.com"]
    body = bytes(invites[0].get_payload(decode=True)).decode()
    found = re.search(r"https://app\.example\.com/invitation#token=(\S+)", body)
    assert found
    token = found[1]
    preview = await client.post(f"{AUTH}/invitations/preview", json={"token": token})
    assert preview.json() == {
        "organization": "Secret name", "email": "new@example.com", "role": "analyst",
        "has_account": False,
    }  # fmt: skip
    assert (await _register(client, "other@example.com", token)).status_code == 403
    monkeypatch.setattr(settings, "invitation_registration_enabled", False)
    assert (await _register(client, "new@example.com", token)).status_code == 403
    monkeypatch.setattr(settings, "invitation_registration_enabled", True)
    assert (await _register(client, "new@example.com", token)).status_code == 201
    mine = (await client.get(ORGS)).json()
    assert [(o["id"], o["role"]) for o in mine] == [(org, "analyst")]
    # Used up, for everyone.
    again = await client.post(f"{AUTH}/invitations/preview", json={"token": token})
    assert again.status_code == 400
    assert (await owner.get(f"{ORGS}/{org}/invitations")).json() == []
    events = (await owner.get(f"{ORGS}/{org}/audit-events")).json()["items"]
    assert {"invitation.create", "invitation.accept"} <= {e["action"] for e in events}


async def test_an_existing_account_accepts_only_its_own_invitation(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = (await owner.create_org())["id"]
    guest = await make_user("guest@example.com")
    thief = await make_user("thief@example.com")
    first = await _invite(owner, org, guest.email)
    token = await _invite(owner, org, guest.email, "viewer")
    accept = f"{AUTH}/invitations/accept"
    assert (await guest.post(accept, json={"token": first})).status_code == 400  # replaced
    assert (await thief.post(accept, json={"token": token})).status_code == 403
    assert (await thief.get(f"{ORGS}/{org}")).status_code == 404
    joined = await guest.post(accept, json={"token": token})
    assert joined.status_code == 200 and joined.json() == {"org_id": org}
    assert (await guest.get(f"{ORGS}/{org}")).json()["role"] == "viewer"
    dup = await owner.post(f"{ORGS}/{org}/invitations", json={"email": guest.email})
    assert dup.status_code == 409


async def test_revoked_expired_and_foreign_tokens(
    make_user: Any, client: httpx.AsyncClient, owner_engine: Any
) -> None:
    owner = await make_user("owner@example.com")
    org = (await owner.create_org())["id"]
    other = (await owner.create_org("Other"))["id"]
    preview = f"{AUTH}/invitations/preview"

    token = await _invite(owner, org, "a@example.com")
    swapped = other.replace("-", "") + "." + token.partition(".")[2]
    for bad in (swapped, "x" * 50, "0" * 32 + "." + "y" * 40):
        assert (await client.post(preview, json={"token": bad})).status_code == 400
    pending = (await owner.get(f"{ORGS}/{org}/invitations")).json()
    assert token.partition(".")[2] not in str(pending)
    url = f"{ORGS}/{org}/invitations/{pending[0]['id']}"
    foreign = url.replace(org, other)
    assert (await owner.delete(foreign)).status_code == 404
    assert (await owner.delete(url)).status_code == 204
    assert (await client.post(preview, json={"token": token})).status_code == 400

    token = await _invite(owner, org, "b@example.com")
    async with owner_engine.begin() as conn:
        await conn.execute(text("SET LOCAL row_security = off"))
        await conn.execute(text("UPDATE org_invitations SET expires_at = now()"))
    assert (await client.post(preview, json={"token": token})).status_code == 400


async def test_only_owners_invite_owners(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = (await owner.create_org())["id"]
    admin = await make_user("admin@example.com")
    token = await _invite(owner, org, admin.email, "admin")
    await admin.post(f"{AUTH}/invitations/accept", json={"token": token})
    body = {"email": "x@example.com", "role": "owner"}
    assert (await admin.post(f"{ORGS}/{org}/invitations", json=body)).status_code == 403
    assert (await owner.post(f"{ORGS}/{org}/invitations", json=body)).status_code == 201


async def test_an_organization_can_require_two_factor(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = (await owner.create_org())["id"]
    member = await make_user("member@example.com")
    await owner.post(f"{ORGS}/{org}/members", json={"email": member.email, "role": "viewer"})
    require = {"require_mfa": True}
    assert (await owner.patch(f"{ORGS}/{org}", json=require)).status_code == 400  # not lock out
    await _enable(owner)
    changed = await owner.patch(f"{ORGS}/{org}", json=require)
    assert changed.status_code == 200 and changed.json()["require_mfa"] is True
    assert changed.json()["name"] == "Acme"
    for path in ("", "/members", "/projects"):
        refused = await member.get(f"{ORGS}/{org}{path}")
        assert (refused.status_code, refused.json()["code"]) == (403, "mfa_setup_required")
    assert (await member.get(ORGS)).json()[0]["require_mfa"] is True  # still listed
    await _enable(member)
    assert (await member.get(f"{ORGS}/{org}/projects")).status_code == 200
    # An outsider still learns nothing.
    outsider = await make_user("outsider@example.com")
    assert (await outsider.get(f"{ORGS}/{org}")).status_code == 404
