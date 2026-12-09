"""Cross-tenant isolation, at the API layer and at the database (RLS) layer."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.db import Database, set_tenant_context

ORGS = "/api/v1/organizations"


async def _two_tenants(make_user: Any) -> tuple[Any, Any, dict[str, Any], dict[str, Any], str]:
    alice = await make_user("alice@example.com")
    mallory = await make_user("mallory@example.com")
    org_a = await alice.create_org("Alpha")
    org_m = await mallory.create_org("Mallory Inc")
    project = (await alice.post(f"{ORGS}/{org_a['id']}/projects", json={"name": "Secret"})).json()
    return alice, mallory, org_a, org_m, project["id"]


async def test_idor_attempts_on_every_resource(make_user: Any) -> None:
    _alice, mallory, org_a, org_m, pid = await _two_tenants(make_user)
    a, m = org_a["id"], org_m["id"]
    attempts = [
        ("get", f"{ORGS}/{a}"),
        ("patch", f"{ORGS}/{a}"),
        ("get", f"{ORGS}/{a}/members"),
        ("post", f"{ORGS}/{a}/members"),
        ("get", f"{ORGS}/{a}/projects"),
        ("post", f"{ORGS}/{a}/projects"),
        ("get", f"{ORGS}/{a}/projects/{pid}"),
        ("patch", f"{ORGS}/{a}/projects/{pid}"),
        ("delete", f"{ORGS}/{a}/projects/{pid}"),
        ("get", f"{ORGS}/{a}/audit-events"),
        # Alice's project addressed through Mallory's own organization:
        ("get", f"{ORGS}/{m}/projects/{pid}"),
        ("patch", f"{ORGS}/{m}/projects/{pid}"),
        ("delete", f"{ORGS}/{m}/projects/{pid}"),
    ]
    bodies = {"patch": {"name": "pwned"}, "post": {"name": "pwned", "email": "mallory@example.com"}}
    for method, url in attempts:
        fn = getattr(mallory, method)
        resp = await (fn(url, json=bodies[method]) if method in bodies else fn(url))
        assert resp.status_code == 404, (method, url, resp.status_code)


async def test_project_listing_never_crosses_tenants(make_user: Any) -> None:
    alice, mallory, org_a, org_m, _pid = await _two_tenants(make_user)
    assert (await mallory.get(f"{ORGS}/{org_m['id']}/projects")).json()["items"] == []
    assert len((await alice.get(f"{ORGS}/{org_a['id']}/projects")).json()["items"]) == 1


@pytest.fixture
async def app_role_db(settings: Settings) -> Any:
    database = Database(settings)
    yield database
    await database.dispose()


async def test_application_connections_use_non_privileged_role(app_role_db: Database) -> None:
    async for s in app_role_db.session():
        row = (
            await s.execute(
                text(
                    "SELECT current_user, r.rolsuper, r.rolbypassrls FROM pg_roles r "
                    "WHERE r.rolname = current_user"
                )
            )
        ).one()
    assert row == ("dbchangelab_app", False, False)


async def test_rls_hides_rows_without_tenant_context(make_user: Any, app_role_db: Database) -> None:
    await _two_tenants(make_user)
    async for s in app_role_db.session():
        projects = (await s.execute(text("SELECT count(*) FROM projects"))).scalar_one()
        orgs = (await s.execute(text("SELECT count(*) FROM organizations"))).scalar_one()
        audit = (await s.execute(text("SELECT count(*) FROM audit_events"))).scalar_one()
    assert (projects, orgs, audit) == (0, 0, 0)


async def test_rls_scopes_to_current_org(make_user: Any, app_role_db: Database) -> None:
    _alice, _mallory, org_a, org_m, _pid = await _two_tenants(make_user)
    async for s in app_role_db.session():
        await set_tenant_context(s, org_id=uuid.UUID(org_m["id"]))
        visible = (await s.execute(text("SELECT org_id FROM projects"))).scalars().all()
        # Even an explicit filter on another tenant's id returns nothing:
        other = (
            await s.execute(
                text("SELECT count(*) FROM projects WHERE org_id = :o"), {"o": org_a["id"]}
            )
        ).scalar_one()
    assert visible == [] and other == 0


async def test_rls_blocks_cross_tenant_writes(make_user: Any, app_role_db: Database) -> None:
    _alice, _mallory, org_a, org_m, pid = await _two_tenants(make_user)
    with pytest.raises(DBAPIError, match="row-level security"):
        async for s in app_role_db.session():
            await set_tenant_context(s, org_id=uuid.UUID(org_m["id"]))
            await s.execute(
                text(
                    "INSERT INTO projects (id, org_id, name, slug) "
                    "VALUES (gen_random_uuid(), :o, 'x', 'x')"
                ),
                {"o": org_a["id"]},
            )
    async for s in app_role_db.session():
        await set_tenant_context(s, org_id=uuid.UUID(org_m["id"]))
        result = await s.execute(
            text("UPDATE projects SET name = 'pwned' WHERE id = :p"), {"p": pid}
        )
        assert result.rowcount == 0  # type: ignore[attr-defined]


async def test_tenant_context_does_not_leak_between_transactions(
    make_user: Any, app_role_db: Database
) -> None:
    _alice, _mallory, org_a, _org_m, _pid = await _two_tenants(make_user)
    async for s in app_role_db.session():
        await set_tenant_context(s, org_id=uuid.UUID(org_a["id"]))
        assert (await s.execute(text("SELECT count(*) FROM projects"))).scalar_one() == 1
    async for s in app_role_db.session():
        assert (await s.execute(text("SELECT count(*) FROM projects"))).scalar_one() == 0


async def test_audit_log_is_append_only(
    make_user: Any, app_role_db: Database, owner_engine: AsyncEngine
) -> None:
    _alice, _mallory, org_a, _org_m, _pid = await _two_tenants(make_user)
    with pytest.raises(DBAPIError, match="permission denied"):
        async for s in app_role_db.session():
            await set_tenant_context(s, org_id=uuid.UUID(org_a["id"]))
            await s.execute(text("DELETE FROM audit_events"))
    # Even the owner role cannot modify rows (trigger), only TRUNCATE in test cleanup.
    with pytest.raises(DBAPIError, match="append-only"):
        async with owner_engine.begin() as conn:
            await conn.execute(text("UPDATE audit_events SET action = 'tampered'"))
