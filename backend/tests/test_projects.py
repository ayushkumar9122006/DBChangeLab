from __future__ import annotations

from typing import Any

ORGS = "/api/v1/organizations"


async def test_project_crud(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = await owner.create_org()
    base = f"{ORGS}/{org['id']}/projects"
    created = await owner.post(base, json={"name": "Payments API", "description": "core"})
    assert created.status_code == 201
    project = created.json()
    assert project["slug"] == "payments-api" and project["org_id"] == org["id"]

    got = await owner.get(f"{base}/{project['id']}")
    assert got.json()["name"] == "Payments API"

    updated = await owner.patch(f"{base}/{project['id']}", json={"name": "Payments"})
    assert updated.status_code == 200 and updated.json()["name"] == "Payments"

    conflict = await owner.post(base, json={"name": "Other", "slug": "payments-api"})
    assert conflict.status_code == 409

    assert (await owner.delete(f"{base}/{project['id']}")).status_code == 204
    assert (await owner.get(f"{base}/{project['id']}")).status_code == 404


async def test_pagination(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    org = await owner.create_org()
    base = f"{ORGS}/{org['id']}/projects"
    for i in range(5):
        assert (await owner.post(base, json={"name": f"P{i}"})).status_code == 201
    first = (await owner.get(base, params={"limit": 2})).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    seen = [p["name"] for p in first["items"]]
    cursor = first["next_cursor"]
    while cursor:
        page = (await owner.get(base, params={"limit": 2, "cursor": cursor})).json()
        seen += [p["name"] for p in page["items"]]
        cursor = page["next_cursor"]
    assert seen == [f"P{i}" for i in range(5)]
    assert (await owner.get(base, params={"limit": 0})).status_code == 422


async def test_role_matrix_for_projects(make_user: Any) -> None:
    owner = await make_user("owner@example.com")
    maint = await make_user("maint@example.com")
    viewer = await make_user("viewer@example.com")
    org = await owner.create_org()
    for u, role in ((maint, "maintainer"), (viewer, "viewer")):
        await owner.post(f"{ORGS}/{org['id']}/members", json={"email": u.email, "role": role})
    base = f"{ORGS}/{org['id']}/projects"

    assert (await viewer.post(base, json={"name": "V"})).status_code == 403
    created = await maint.post(base, json={"name": "M"})
    assert created.status_code == 201
    pid = created.json()["id"]
    assert (await viewer.get(f"{base}/{pid}")).status_code == 200
    assert (await viewer.patch(f"{base}/{pid}", json={"name": "x"})).status_code == 403
    assert (await maint.patch(f"{base}/{pid}", json={"name": "M2"})).status_code == 200
    assert (await maint.delete(f"{base}/{pid}")).status_code == 403
    assert (await owner.delete(f"{base}/{pid}")).status_code == 204
