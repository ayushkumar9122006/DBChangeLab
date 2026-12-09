from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ORGS = "/api/v1/organizations"


async def test_org_audit_trail(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = await owner.create_org()
    await owner.post(f"{ORGS}/{org['id']}/projects", json={"name": "P"})
    resp = await owner.get(f"{ORGS}/{org['id']}/audit-events")
    assert resp.status_code == 200
    actions = [e["action"] for e in resp.json()["items"]]
    assert actions == ["project.create", "organization.create"]  # newest first
    assert all(e["actor_user_id"] == owner.id for e in resp.json()["items"])
    assert resp.json()["items"][0]["request_id"]


async def test_audit_requires_admin(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    maint = await make_user("maint@example.com")
    org = await owner.create_org()
    await owner.post(
        f"{ORGS}/{org['id']}/members", json={"email": maint.email, "role": "maintainer"}
    )
    assert (await maint.get(f"{ORGS}/{org['id']}/audit-events")).status_code == 403


async def test_failed_login_is_audited_without_email(
    client: httpx.AsyncClient, owner_engine: AsyncEngine
) -> None:
    await client.post("/api/v1/auth/login", json={"email": "who@example.com", "password": "x"})
    async with owner_engine.connect() as conn:
        rows = (
            await conn.execute(text("SELECT action, outcome, details::text FROM audit_events"))
        ).all()
    assert len(rows) == 1
    action, outcome, details = rows[0]
    assert (action, outcome) == ("auth.login", "failure")
    assert "who@example.com" not in details and "email_hash" in details
