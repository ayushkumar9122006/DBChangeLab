from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

ORGS = "/api/v1/organizations"


async def test_create_org_makes_creator_owner(make_user: Any) -> None:
    alice = await make_user("alice@example.com")
    org = await alice.create_org("Acme Corp")
    assert org["slug"] == "acme-corp"
    assert org["role"] == "owner"
    assert "members.manage" in org["permissions"]
    listed = (await alice.get(ORGS)).json()
    assert [o["id"] for o in listed] == [org["id"]]


async def test_slug_handling(make_user: Any) -> None:
    alice = await make_user("alice@example.com")
    first = await alice.create_org("Acme")
    second = await alice.create_org("Acme")  # auto-suffixed
    assert second["slug"] != first["slug"] and second["slug"].startswith("acme-")
    explicit = await alice.post(ORGS, json={"name": "Other", "slug": "acme"})
    assert explicit.status_code == 409
    invalid = await alice.post(ORGS, json={"name": "Other", "slug": "Not A Slug"})
    assert invalid.status_code == 422


async def test_non_member_gets_404(make_user: Any) -> None:
    alice = await make_user("alice@example.com")
    mallory = await make_user("mallory@example.com")
    org = await alice.create_org()
    for url in (f"{ORGS}/{org['id']}", f"{ORGS}/{org['id']}/members"):
        resp = await mallory.get(url)
        assert resp.status_code == 404, url
    assert (await mallory.get(ORGS)).json() == []


async def test_member_management(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    bob = await make_user("bob@example.com")
    org = await owner.create_org()
    added = await owner.post(
        f"{ORGS}/{org['id']}/members", json={"email": "BOB@example.com", "role": "viewer"}
    )
    assert added.status_code == 201, added.text
    membership_id = added.json()["id"]
    assert (await bob.get(f"{ORGS}/{org['id']}")).json()["role"] == "viewer"

    dup = await owner.post(f"{ORGS}/{org['id']}/members", json={"email": "bob@example.com"})
    assert dup.status_code == 409
    unknown = await owner.post(f"{ORGS}/{org['id']}/members", json={"email": "x@example.com"})
    assert unknown.status_code == 404

    promoted = await owner.patch(
        f"{ORGS}/{org['id']}/members/{membership_id}", json={"role": "maintainer"}
    )
    assert promoted.status_code == 200
    assert (await bob.get(f"{ORGS}/{org['id']}")).json()["role"] == "maintainer"

    removed = await owner.delete(f"{ORGS}/{org['id']}/members/{membership_id}")
    assert removed.status_code == 204
    assert (await bob.get(f"{ORGS}/{org['id']}")).status_code == 404


async def test_viewer_cannot_manage_members_and_denial_is_audited(
    make_user: Any, owner_engine: AsyncEngine
) -> None:
    owner = await make_user("owner@example.com")
    viewer = await make_user("viewer@example.com")
    await make_user("third@example.com")
    org = await owner.create_org()
    await owner.post(f"{ORGS}/{org['id']}/members", json={"email": viewer.email})
    resp = await viewer.post(f"{ORGS}/{org['id']}/members", json={"email": "third@example.com"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "permission_denied"
    async with owner_engine.connect() as conn:
        denied = (
            (
                await conn.execute(
                    text("SELECT details->>'permission' FROM audit_events WHERE outcome = 'denied'")
                )
            )
            .scalars()
            .all()
        )
    assert denied == ["members.manage"]


async def test_only_owner_can_grant_owner(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    admin = await make_user("admin@example.com")
    await make_user("target@example.com")
    org = await owner.create_org()
    await owner.post(f"{ORGS}/{org['id']}/members", json={"email": admin.email, "role": "admin"})
    resp = await admin.post(
        f"{ORGS}/{org['id']}/members", json={"email": "target@example.com", "role": "owner"}
    )
    assert resp.status_code == 403
    members = (await admin.get(f"{ORGS}/{org['id']}/members")).json()
    owner_membership = next(m for m in members if m["role"] == "owner")
    demote = await admin.patch(
        f"{ORGS}/{org['id']}/members/{owner_membership['id']}", json={"role": "viewer"}
    )
    assert demote.status_code == 403
    remove = await admin.delete(f"{ORGS}/{org['id']}/members/{owner_membership['id']}")
    assert remove.status_code == 403


async def test_last_owner_is_protected(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = await owner.create_org()
    members = (await owner.get(f"{ORGS}/{org['id']}/members")).json()
    mid = members[0]["id"]
    assert (
        await owner.patch(f"{ORGS}/{org['id']}/members/{mid}", json={"role": "admin"})
    ).status_code == 400
    assert (await owner.delete(f"{ORGS}/{org['id']}/members/{mid}")).status_code == 400


async def test_update_org_requires_permission(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    maint = await make_user("maint@example.com")
    org = await owner.create_org("Old")
    await owner.post(
        f"{ORGS}/{org['id']}/members", json={"email": maint.email, "role": "maintainer"}
    )
    assert (await maint.patch(f"{ORGS}/{org['id']}", json={"name": "X"})).status_code == 403
    resp = await owner.patch(f"{ORGS}/{org['id']}", json={"name": "New"})
    assert resp.status_code == 200 and resp.json()["name"] == "New"
