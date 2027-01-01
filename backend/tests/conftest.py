"""Test fixtures.

Integration tests run against a real PostgreSQL (``DBCL_TEST_DATABASE_URL``, a
throw-away database that is dropped and recreated per test session) with the
real Alembic migrations applied, and against the real application role so that
row-level security is exercised exactly as in production.
"""

from __future__ import annotations

import asyncio
import base64
import os
import tempfile
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from alembic.config import Config
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import command
from app.core.config import Settings
from app.core.ratelimit import MemoryRateLimiter
from app.jobs.dispatch import RecordingDispatcher
from app.main import create_app

TEST_DB_URL = os.environ.get(
    "DBCL_TEST_DATABASE_URL",
    "postgresql+asyncpg://dbchangelab:dbchangelab@localhost:5432/dbchangelab_test",
)
TEST_REDIS_URL = os.environ.get("DBCL_TEST_REDIS_URL", "redis://localhost:6379/15")
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TABLES = (
    "connection_secrets, database_connections, org_data_keys, audit_events, user_sessions, "
    "projects, memberships, organizations, users, schema_objects, schema_snapshots, "
    "background_jobs, source_facts, source_components, source_files, source_scans, "
    "source_repositories, github_installations, source_calls, dependency_graphs, graph_inputs, "
    "graph_nodes, graph_edges, change_analyses, compatibility_reports, "
    "compatibility_report_scans, data_contracts, data_contract_versions, contract_runs, "
    "workload_captures, experiments, risk_assessments, verifications, change_passports"
)
# Per-session random key-encryption key for the tests.
TEST_KEK = base64.b64encode(os.urandom(32)).decode()
SQLITE_DIR = tempfile.mkdtemp(prefix="dbcl-test-sqlite-")


async def _recreate_database(url: str) -> None:
    parsed = make_url(url)
    admin = create_async_engine(parsed.set(database="postgres"), isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        name = parsed.database
        assert name and name.endswith("_test"), "refusing to recreate a non-test database"
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{name}"'))
    await admin.dispose()


@pytest.fixture(scope="session")
def migrated_database() -> str:
    asyncio.run(_recreate_database(TEST_DB_URL))
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    cfg.attributes["database_url"] = TEST_DB_URL
    cfg.attributes["configure_logger"] = False
    command.upgrade(cfg, "head")
    return TEST_DB_URL


@pytest.fixture(scope="session")
def settings(migrated_database: str) -> Settings:
    return Settings(
        environment="test",
        database_url=migrated_database,  # type: ignore[arg-type]
        redis_url=TEST_REDIS_URL,  # type: ignore[arg-type]
        rate_limit_backend="memory",
        cookie_secure=False,
        log_json=False,
        log_level="WARNING",
        secrets_kek=TEST_KEK,  # type: ignore[arg-type]
        sqlite_allowed_dirs=[SQLITE_DIR],
        connection_test_timeout_s=20,
    )


@pytest.fixture(scope="session")
async def owner_engine(migrated_database: str) -> AsyncIterator[AsyncEngine]:
    """Connection as the database owner (bypasses RLS) for setup/assertions only."""
    engine = create_async_engine(migrated_database)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
async def app(settings: Settings) -> AsyncIterator[Any]:
    application = create_app(settings)
    application.state.job_dispatcher = RecordingDispatcher()
    async with application.router.lifespan_context(application):
        yield application


@pytest.fixture(autouse=True)
async def _clean_state(request: pytest.FixtureRequest) -> AsyncIterator[None]:
    uses_db = "owner_engine" in request.fixturenames or "app" in request.fixturenames
    engine: AsyncEngine | None = request.getfixturevalue("owner_engine") if uses_db else None
    application = request.getfixturevalue("app") if "app" in request.fixturenames else None
    yield
    if application is not None and isinstance(application.state.rate_limiter, MemoryRateLimiter):
        application.state.rate_limiter.reset()
    if engine is not None:
        async with engine.begin() as conn:
            await conn.execute(text(f"TRUNCATE {TABLES} CASCADE"))


@pytest.fixture
async def client(app: Any, owner_engine: AsyncEngine) -> AsyncIterator[httpx.AsyncClient]:
    async with _new_client(app) as c:
        yield c


def _new_client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


@dataclass
class ApiUser:
    """A logged-in user with its own cookie jar and CSRF header."""

    client: httpx.AsyncClient
    id: str
    email: str

    async def get(self, url: str, **kw: Any) -> httpx.Response:
        return await self.client.get(url, **kw)

    async def post(self, url: str, json: Any = None, **kw: Any) -> httpx.Response:
        return await self.client.post(url, json=json, headers=self._csrf(), **kw)

    async def put(self, url: str, json: Any = None, **kw: Any) -> httpx.Response:
        return await self.client.put(url, json=json, headers=self._csrf(), **kw)

    async def patch(self, url: str, json: Any = None, **kw: Any) -> httpx.Response:
        return await self.client.patch(url, json=json, headers=self._csrf(), **kw)

    async def delete(self, url: str, **kw: Any) -> httpx.Response:
        return await self.client.delete(url, headers=self._csrf(), **kw)

    def _csrf(self) -> dict[str, str]:
        token = self.client.cookies.get("dbcl_csrf")
        return {"X-CSRF-Token": token} if token else {}

    async def create_org(self, name: str = "Acme") -> dict[str, Any]:
        resp = await self.post("/api/v1/organizations", json={"name": name})
        assert resp.status_code == 201, resp.text
        data: dict[str, Any] = resp.json()
        return data


PASSWORD = "correct-horse-battery-staple"


@pytest.fixture
async def make_user(app: Any, owner_engine: AsyncEngine) -> AsyncIterator[Any]:
    clients: list[httpx.AsyncClient] = []

    async def factory(email: str, display_name: str = "Test User") -> ApiUser:
        c = _new_client(app)
        clients.append(c)
        resp = await c.post(
            "/api/v1/auth/register",
            json={"email": email, "password": PASSWORD, "display_name": display_name},
        )
        assert resp.status_code == 201, resp.text
        return ApiUser(client=c, id=resp.json()["id"], email=email)

    yield factory
    for c in clients:
        await c.aclose()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def pytest_collection_modifyitems(items: Iterator[pytest.Item]) -> None:
    for item in items:
        if not any(m.name in ("unit", "integration") for m in item.iter_markers()):
            item.add_marker(pytest.mark.integration)


# --- A real "customer" PostgreSQL database with a read-only role -------------------------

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
