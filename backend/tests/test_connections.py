"""External database connections: API, encryption at rest, RBAC, tenancy and real tests.

The "external" databases are real: a dedicated database and read-only role created on
the test PostgreSQL server, and a SQLite file in the allowed directory.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.main import create_app
from tests.conftest import SQLITE_DIR, TEST_DB_URL, ApiUser

ORGS = "/api/v1/organizations"
EXT_DB = "dbcl_external_test"
EXT_ROLE = "dbcl_external_ro"
EXT_PASSWORD = "ext-ro-pass-7f3a9c"  # gitleaks:allow
_url = make_url(TEST_DB_URL)
PG_CONFIG = {
    "host": _url.host or "localhost",
    "port": _url.port or 5432,
    "database": EXT_DB,
    "username": EXT_ROLE,
    "sslmode": "prefer",
}


@pytest.fixture(scope="session")
async def external_pg() -> AsyncIterator[None]:
    """A real PostgreSQL database with a read-only role, standing in for a customer DB."""
    admin = create_async_engine(_url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{EXT_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{EXT_DB}"'))
        exists = await conn.scalar(
            text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": EXT_ROLE}
        )
        verb = "ALTER" if exists else "CREATE"
        await conn.execute(text(f"{verb} ROLE {EXT_ROLE} LOGIN PASSWORD '{EXT_PASSWORD}'"))
    await admin.dispose()
    ext = create_async_engine(_url.set(database=EXT_DB), isolation_level="AUTOCOMMIT")
    async with ext.connect() as conn:
        await conn.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
        await conn.execute(text("CREATE TABLE customers (id int primary key, email text)"))
        await conn.execute(
            text("INSERT INTO customers SELECT g, 'u' || g FROM generate_series(1, 5) g")
        )
        await conn.execute(text(f"GRANT SELECT ON customers TO {EXT_ROLE}"))
    await ext.dispose()
    yield


@pytest.fixture
async def setup(make_user: Any, external_pg: None) -> dict[str, Any]:
    owner: ApiUser = await make_user("owner@example.com")
    org = await owner.create_org("Acme")
    project = (await owner.post(f"{ORGS}/{org['id']}/projects", json={"name": "Shop"})).json()
    base = f"{ORGS}/{org['id']}/projects/{project['id']}/connections"
    return {"owner": owner, "org": org, "project": project, "base": base}


async def _member(make_user: Any, s: dict[str, Any], email: str, role: str) -> ApiUser:
    user: ApiUser = await make_user(email)
    resp = await s["owner"].post(
        f"{ORGS}/{s['org']['id']}/members", json={"email": email, "role": role}
    )
    assert resp.status_code == 201, resp.text
    return user


async def _create_pg(
    s: dict[str, Any],
    name: str = "orders-db",
    environment: str = "development",
    password: str = EXT_PASSWORD,
    user: ApiUser | None = None,
) -> Any:
    return await (user or s["owner"]).post(
        s["base"],
        json={
            "name": name,
            "adapter_id": "postgresql",
            "environment": environment,
            "config": PG_CONFIG,
            "secrets": {"password": password},
        },
    )


async def test_adapter_catalogue(setup: dict[str, Any]) -> None:
    resp = await setup["owner"].get("/api/v1/adapters")
    assert resp.status_code == 200
    body = resp.json()
    adapters = {a["id"]: a for a in body["items"]}
    assert set(adapters) == {"postgresql", "mysql", "sqlite", "mongodb", "redis"}
    pg = adapters["postgresql"]
    assert pg["status"] == "available" and pg["enabled"] and pg["family"] == "relational"
    assert pg["secret_fields"] == ["password"]
    prop = pg["config_schema"]["properties"]["password"]
    assert any(b.get("writeOnly") for b in [prop, *prop.get("anyOf", [])])
    levels = {c["key"]: c for c in pg["capabilities"]}
    assert levels["schema.diff"]["level"] == "unsupported"
    assert levels["schema.diff"]["planned_phase"] == 3
    assert adapters["mongodb"]["family"] == "document"
    assert adapters["redis"]["family"] == "key_value"


async def test_adapters_require_authentication(client: Any) -> None:
    assert (await client.get("/api/v1/adapters")).status_code == 401


async def test_create_never_returns_or_stores_plaintext_secrets(
    setup: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    resp = await _create_pg(setup)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert EXT_PASSWORD not in resp.text
    assert body["secret_fields"] == ["password"] and "password" not in body["config"]
    assert body["config"]["host"] == PG_CONFIG["host"]
    for url in (setup["base"], f"{setup['base']}/{body['id']}"):
        got = await setup["owner"].get(url)
        assert got.status_code == 200 and EXT_PASSWORD not in got.text
    async with owner_engine.connect() as conn:
        rows = (
            await conn.execute(
                text(
                    "SELECT c.config::text, s.ciphertext, k.wrapped_key "
                    "FROM database_connections c "
                    "JOIN connection_secrets s ON s.connection_id = c.id "
                    "JOIN org_data_keys k ON k.id = s.data_key_id"
                )
            )
        ).all()
        audit = (await conn.execute(text("SELECT details::text FROM audit_events"))).scalars()
        audit_text = " ".join(audit)
    assert len(rows) == 1
    config_text, ciphertext, wrapped = rows[0]
    assert EXT_PASSWORD not in config_text
    assert EXT_PASSWORD.encode() not in ciphertext and len(wrapped) > 32
    assert EXT_PASSWORD not in audit_text and "write_only_fields" in audit_text


@pytest.mark.parametrize(
    ("payload", "fragment"),
    [
        ({"adapter_id": "oracle"}, "Unknown adapter"),
        ({"config": {**PG_CONFIG, "password": "x"}}, "secret fields"),
        ({"config": {**PG_CONFIG, "port": "not-a-port-9d2f"}}, "port"),
        ({"config": {**PG_CONFIG, "host": "http://evil"}}, "host"),
        ({"secrets": {"token": "x"}}, "unknown secret"),
    ],
)
async def test_invalid_configuration_is_rejected(
    setup: dict[str, Any], payload: dict[str, Any], fragment: str
) -> None:
    body = {
        "name": "x",
        "adapter_id": "postgresql",
        "environment": "development",
        "config": PG_CONFIG,
        "secrets": {"password": "pw-value-1234"},
        **payload,
    }
    resp = await setup["owner"].post(setup["base"], json=body)
    assert resp.status_code == 422, resp.text
    assert fragment in resp.json()["detail"]
    assert "pw-value-1234" not in resp.text and "not-a-port-9d2f" not in resp.text


async def test_duplicate_name_conflicts(setup: dict[str, Any]) -> None:
    assert (await _create_pg(setup)).status_code == 201
    assert (await _create_pg(setup)).status_code == 409


async def test_saved_connection_test_against_real_postgres(
    setup: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    conn = (await _create_pg(setup)).json()
    resp = await setup["owner"].post(f"{setup['base']}/{conn['id']}/test")
    assert resp.status_code == 200, resp.text
    result = resp.json()
    assert result["ok"] is True, result["error"]
    assert result["server"]["engine"] == "postgresql"
    assert result["permissions"]["can_write"] is False
    caps = {c["key"]: c["level"] for c in result["capabilities"]}
    assert caps["connection.read_only_session"] == "supported"
    assert caps["schema.snapshot"] == "unsupported"
    stored = (await setup["owner"].get(f"{setup['base']}/{conn['id']}")).json()
    assert stored["last_test_ok"] is True and stored["last_tested_at"]
    assert stored["last_test_result"]["server"]["version"] == result["server"]["version"]
    async with owner_engine.connect() as c:
        actions = set((await c.execute(text("SELECT action FROM audit_events"))).scalars())
    assert "connection.test" in actions


async def test_wrong_password_is_reported_without_leaking(setup: dict[str, Any]) -> None:
    conn = (await _create_pg(setup, password="wrong-pass-5b1e")).json()  # gitleaks:allow
    resp = await setup["owner"].post(f"{setup['base']}/{conn['id']}/test")
    result = resp.json()
    assert resp.status_code == 200 and result["ok"] is False
    assert result["error"]["category"] == "authentication_failed"
    assert "wrong-pass-5b1e" not in resp.text
    stored = (await setup["owner"].get(f"{setup['base']}/{conn['id']}")).json()
    assert stored["last_test_ok"] is False
    assert stored["last_test_result"]["error"]["category"] == "authentication_failed"


async def test_metadata_endpoint_is_blocked(setup: dict[str, Any]) -> None:
    resp = await setup["owner"].post(
        f"{ORGS}/{setup['org']['id']}/connections/test",
        json={
            "adapter_id": "postgresql",
            "config": {**PG_CONFIG, "host": "169.254.169.254"},
            "secrets": {"password": "x"},
        },
    )
    assert resp.status_code == 200
    assert resp.json()["error"]["category"] == "policy_violation"


async def test_unsaved_sqlite_test_and_filesystem_policy(setup: dict[str, Any]) -> None:
    path = os.path.join(SQLITE_DIR, "app.db")
    db = sqlite3.connect(path)
    db.execute("create table if not exists t (id int)")
    db.close()
    url = f"{ORGS}/{setup['org']['id']}/connections/test"
    ok = await setup["owner"].post(url, json={"adapter_id": "sqlite", "config": {"path": path}})
    assert ok.status_code == 200 and ok.json()["ok"] is True, ok.text
    assert ok.json()["server"]["engine"] == "sqlite"
    bad = await setup["owner"].post(
        url, json={"adapter_id": "sqlite", "config": {"path": "/etc/passwd"}}
    )
    assert bad.json()["error"]["category"] == "policy_violation"


async def test_update_rules(setup: dict[str, Any], owner_engine: AsyncEngine) -> None:
    conn = (await _create_pg(setup)).json()
    url = f"{setup['base']}/{conn['id']}"
    owner = setup["owner"]
    renamed = await owner.patch(url, json={"name": "renamed"})
    assert renamed.status_code == 200 and renamed.json()["name"] == "renamed"
    assert (await owner.post(f"{url}/test")).json()["ok"] is True  # secret kept
    # Re-pointing a connection must not reuse the stored password.
    moved = await owner.patch(url, json={"config": {**PG_CONFIG, "host": "attacker.example"}})
    assert moved.status_code == 422 and "re-entering" in moved.json()["detail"]
    moved = await owner.patch(
        url,
        json={"config": {**PG_CONFIG, "host": "127.0.0.1"}, "secrets": {"password": EXT_PASSWORD}},
    )
    assert moved.status_code == 200 and moved.json()["config"]["host"] == "127.0.0.1"
    cleared = await owner.patch(url, json={"secrets": {"password": None}})
    assert cleared.status_code == 200 and cleared.json()["secret_fields"] == []
    async with owner_engine.connect() as c:
        count = await c.scalar(text("SELECT count(*) FROM connection_secrets"))
        details = " ".join(
            (
                await c.execute(
                    text(
                        "SELECT details::text FROM audit_events WHERE action = 'connection.update'"
                    )
                )
            ).scalars()
        )
    assert count == 0
    assert EXT_PASSWORD not in details and '"write_only_fields": ["password"]' in details


async def test_role_permissions(setup: dict[str, Any], make_user: Any) -> None:
    conn = (await _create_pg(setup)).json()
    viewer = await _member(make_user, setup, "viewer@example.com", "viewer")
    analyst = await _member(make_user, setup, "analyst@example.com", "analyst")
    maintainer = await _member(make_user, setup, "maintainer@example.com", "maintainer")
    admin = await _member(make_user, setup, "admin@example.com", "admin")
    item = f"{setup['base']}/{conn['id']}"

    assert (await viewer.get(item)).status_code == 200
    assert (await viewer.post(f"{item}/test")).status_code == 403
    assert (await _create_pg(setup, "v", user=viewer)).status_code == 403
    assert (await analyst.post(f"{item}/test")).status_code == 200
    assert (await analyst.delete(item)).status_code == 403
    assert (await _create_pg(setup, "m", user=maintainer)).status_code == 201
    prod = await _create_pg(setup, "p", environment="production", user=maintainer)
    assert prod.status_code == 403
    prod = await _create_pg(setup, "p", environment="production", user=admin)
    assert prod.status_code == 201
    prod_item = f"{setup['base']}/{prod.json()['id']}"
    assert (await maintainer.patch(prod_item, json={"name": "x"})).status_code == 403
    assert (await maintainer.delete(prod_item)).status_code == 403
    assert (await maintainer.patch(item, json={"environment": "production"})).status_code == 403
    assert (await admin.delete(prod_item)).status_code == 204


async def test_tenant_isolation(
    setup: dict[str, Any], make_user: Any, owner_engine: AsyncEngine
) -> None:
    conn = (await _create_pg(setup)).json()
    mallory: ApiUser = await make_user("mallory@example.com")
    other = await mallory.create_org("Other")
    assert (await mallory.get(f"{setup['base']}/{conn['id']}")).status_code == 404
    # Row-level security: as the application role with another org's context, the
    # connection and its encrypted secret are invisible.
    async with owner_engine.connect() as c, c.begin():
        await c.execute(text("SET LOCAL ROLE dbchangelab_app"))
        await c.execute(
            text("SELECT set_config('app.current_org_id', :o, true)"), {"o": other["id"]}
        )
        for table in ("database_connections", "connection_secrets", "org_data_keys"):
            assert await c.scalar(text(f"SELECT count(*) FROM {table}")) == 0  # noqa: S608
        await c.execute(
            text("SELECT set_config('app.current_org_id', :o, true)"), {"o": setup["org"]["id"]}
        )
        assert await c.scalar(text("SELECT count(*) FROM connection_secrets")) == 1


async def test_tampered_ciphertext_is_detected(
    setup: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    conn = (await _create_pg(setup)).json()
    async with owner_engine.begin() as c:
        await c.execute(
            text(
                "UPDATE connection_secrets SET ciphertext = "
                "overlay(ciphertext placing '\\x00'::bytea from 20 for 1)"
            )
        )
    resp = await setup["owner"].post(f"{setup['base']}/{conn['id']}/test")
    assert resp.status_code == 422 and "could not be decrypted" in resp.json()["detail"]


async def test_delete_removes_secrets(setup: dict[str, Any], owner_engine: AsyncEngine) -> None:
    conn = (await _create_pg(setup)).json()
    assert (await setup["owner"].delete(f"{setup['base']}/{conn['id']}")).status_code == 204
    async with owner_engine.connect() as c:
        assert await c.scalar(text("SELECT count(*) FROM connection_secrets")) == 0


async def test_without_kek_secrets_cannot_be_stored(settings: Any, setup: dict[str, Any]) -> None:
    import httpx

    app = create_app(settings.model_copy(update={"secrets_kek": None}))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as c:
            c.cookies = setup["owner"].client.cookies
            resp = await c.post(
                setup["base"],
                headers=setup["owner"]._csrf(),
                json={
                    "name": "x",
                    "adapter_id": "postgresql",
                    "environment": "development",
                    "config": PG_CONFIG,
                    "secrets": {"password": "pw"},
                },
            )
    assert resp.status_code == 503
    assert "DBCL_SECRETS_KEK" in json.dumps(resp.json())
