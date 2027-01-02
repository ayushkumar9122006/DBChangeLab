"""Experiments end to end on real PostgreSQL and SQLite databases."""

from __future__ import annotations

import os
import sqlite3
from typing import Any

import pymysql
import pytest
from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.jobs.models import JobStatus
from tests.conftest import SQLITE_DIR
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)

ROLE, SOURCE, PASSWORD = "dbcl_test_exp", "dbcl_test_experiments", "exp-test-password"


@pytest.fixture
async def experiment_database(owner_engine: AsyncEngine) -> Any:
    """A database owned by an account without server-wide powers."""
    url = owner_engine.url
    admin = create_async_engine(url, isolation_level="AUTOCOMMIT")
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {SOURCE} WITH (FORCE)"))
        await conn.execute(text(f"DROP ROLE IF EXISTS {ROLE}"))
        await conn.execute(text(f"CREATE ROLE {ROLE} LOGIN CREATEDB PASSWORD '{PASSWORD}'"))
        await conn.execute(text(f"CREATE DATABASE {SOURCE} OWNER {ROLE}"))
    source = create_async_engine(url.set(username=ROLE, password=PASSWORD, database=SOURCE))
    async with source.begin() as conn:
        for statement in (
            "CREATE TABLE orders (id serial PRIMARY KEY, customer_id int)",
            "INSERT INTO orders (customer_id) SELECT g % 1000 FROM generate_series(1, 100000) g",
            "CREATE INDEX orders_customer ON orders (customer_id)",
        ):
            await conn.execute(text(statement))
    await source.dispose()
    yield admin
    async with admin.connect() as conn:
        await conn.execute(text(f"DROP DATABASE IF EXISTS {SOURCE} WITH (FORCE)"))
        await conn.execute(text(f"DROP ROLE IF EXISTS {ROLE}"))
    await admin.dispose()


async def _connection(demo: dict[str, Any], name: str, **extra: Any) -> str:  # noqa: F811
    body = {"name": name, "environment": "test", "secrets": {}, **extra}
    resp = await demo["owner"].post(f"{demo['project_url']}/connections", json=body)
    assert resp.status_code == 201, resp.text
    return str(resp.json()["id"])


async def test_experiment_on_disposable_copies(
    demo: dict[str, Any],  # noqa: F811
    experiment_database: AsyncEngine,
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project = demo["owner"], demo["project_url"]
    experiments = f"{project}/experiments"
    server = make_url(os.environ.get("DBCL_TEST_DATABASE_URL") or str(
        owner_engine.url.render_as_string(hide_password=False)))  # fmt: skip
    config = {"host": server.host, "port": server.port or 5432, "database": SOURCE,
              "username": ROLE, "sslmode": "disable"}  # fmt: skip
    pg = await _connection(demo, "exp-pg", adapter_id="postgresql", config=config,
                           secrets={"password": PASSWORD})  # fmt: skip
    path = f"{SQLITE_DIR}/experiment.db"
    with sqlite3.connect(path) as db:
        db.executescript("drop table if exists t; create table t (a int, b text);")
        db.execute("insert into t values (1, 'x')")
    lite = await _connection(demo, "exp-sqlite", adapter_id="sqlite", config={"path": path})

    def body(connection: str, change: str, query: str, **extra: Any) -> dict[str, Any]:
        return {"connection_id": connection, "change": change, "queries": [query],
                "iterations": 5, "authorized": True, **extra}  # fmt: skip

    async def run(payload: dict[str, Any]) -> dict[str, Any]:
        resp = await owner.post(experiments, json=payload)
        assert resp.status_code == 202, resp.text
        await _run_all(demo["app"], resp.json())
        job = (await owner.get(f"{demo['org_url']}/jobs/{resp.json()['id']}")).json()
        assert job["status"] in (JobStatus.SUCCEEDED, JobStatus.FAILED), job
        listed = (await owner.get(experiments)).json()["items"][0]
        found: dict[str, Any] = (await owner.get(f"{experiments}/{listed['id']}")).json()
        return found

    query = "SELECT id FROM orders WHERE customer_id = 7"
    slower = await run(body(pg, "DROP INDEX orders_customer", query, label="drop index"))
    assert slower["status"] == "completed", slower
    assert slower["result"]["outcome"] == "slower" and slower["cleaned"]
    report = await owner.get(f"{experiments}/{slower['id']}/report")
    assert "Outcome: **slower**" in report.text and "Seq Scan" in report.text
    async with experiment_database.connect() as conn:
        count = text(
            "SELECT count(*) FROM pg_database WHERE datname LIKE 'dbcl!_exp!_%' ESCAPE '!'"
        )
        assert (await conn.execute(count)).scalar() == 0

    broke = await run(body(lite, "ALTER TABLE t DROP COLUMN b", "SELECT b FROM t"))
    assert broke["result"]["outcome"] == "queries_broke", broke

    # A read-only account that owns nothing cannot clone; a superuser is refused outright.
    superuser = await _connection(
        demo, "exp-super", adapter_id="postgresql",
        config={**config, "username": server.username}, secrets={"password": server.password},
    )  # fmt: skip
    for connection, message in ((demo["pg"]["id"], "must own"), (superuser, "server-wide")):
        refused = await run(body(connection, "DROP TABLE orders", "SELECT 1"))
        assert refused["status"] == "refused" and refused["result"] is None, refused
        assert message in refused["error"] and refused["cleaned"]

    for payload, message in (
        (body(pg, "DROP INDEX x", "SELECT 1", authorized=False), "authorisation"),
        (body(pg, "DROP DATABASE postgres", "SELECT 1"), "only table"),
        (body(demo["redis"]["id"], "DROP INDEX x", "SELECT 1"), "cannot be conducted safely"),
    ):
        resp = await owner.post(experiments, json=payload)
        assert resp.status_code == 422 and message in resp.text, resp.text
    cancelled = await owner.post(experiments, json=body(pg, "DROP INDEX orders_customer", query))
    await owner.post(f"{demo['org_url']}/jobs/{cancelled.json()['id']}/cancel")
    latest = (await owner.get(experiments)).json()["items"][0]
    assert latest["status"] == "cancelled" and latest["cleaned"], latest
    rehearsals = f"{project}/rehearsals"
    resp = await owner.post(
        f"{project}/contracts",
        json={"name": "customer known", "table": "orders", "severity": "high",
              "rule": {"type": "not_null", "columns": ["customer_id"]}},
    )  # fmt: skip
    assert resp.status_code == 201, resp.text

    async def rehearse(**fields: Any) -> dict[str, Any]:
        payload = {"connection_id": pg, "failure": "interruption", "authorized": True,
                   "change": "UPDATE orders SET customer_id = NULL; "
                             "ALTER TABLE orders ADD COLUMN note text", **fields}  # fmt: skip
        resp = await owner.post(rehearsals, json=payload)
        assert resp.status_code == 202, resp.text
        await _run_all(demo["app"], resp.json())
        listed = (await owner.get(rehearsals)).json()["items"][0]
        found: dict[str, Any] = (await owner.get(f"{rehearsals}/{listed['id']}")).json()
        assert found["status"] == "completed" and found["cleaned"], found
        return found

    rolled = await rehearse(recovery="none")
    assert rolled["result"]["outcome"] == "rolled_back", rolled
    partial = await rehearse(transactional=False, recovery="none", after_statement=1)
    assert partial["result"]["outcome"] == "left_partial", partial
    assert partial["result"]["broken_contracts"] == ["customer known"]
    text_report = await owner.get(f"{rehearsals}/{partial['id']}/report")
    assert "Outcome: **left partial**" in text_report.text
    # Rehearsals and experiments are separate collections.
    assert (await owner.get(f"{experiments}/{partial['id']}")).status_code == 404
    resp = await owner.post(rehearsals, json={**partial["spec"], "connection_id": pg,
                                              "authorized": False})  # fmt: skip
    assert resp.status_code == 422 and "authorisation" in resp.text
    analyst = await _member(make_user, demo, "analyst@example.com", "analyst")
    assert (await analyst.get(f"{experiments}/{slower['id']}")).status_code == 200
    assert (await analyst.post(experiments, json=body(pg, "DROP INDEX x", "SELECT 1"))
            ).status_code == 403  # fmt: skip
    production = await _connection(demo, "exp-prod", adapter_id="sqlite", config={"path": path})
    await owner.patch(f"{project}/connections/{production}", json={"environment": "production"})
    resp = await owner.post(experiments, json=body(production, "DROP TABLE t", "SELECT 1"))
    assert resp.status_code == 422 and "never on staging or production" in resp.text
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (await conn.execute(text("SELECT count(*) FROM experiments"))).scalar() == 0


MYSQL = os.environ.get("DBCL_TEST_MYSQL_URL")


@pytest.mark.skipif(MYSQL is None, reason="needs DBCL_TEST_MYSQL_URL")
async def test_experiment_on_a_mysql_copy(demo: dict[str, Any]) -> None:  # noqa: F811
    server = make_url(MYSQL or "")
    root = pymysql.connect(
        host=server.host or "", port=server.port or 3306, user=server.username,
        password=server.password or "", autocommit=True,
    )  # fmt: skip
    account = {"username": "dbcl_experimenter", "database": "dbcl_source"}
    setup = [
        "DROP DATABASE IF EXISTS dbcl_source", "DROP USER IF EXISTS dbcl_experimenter",
        "CREATE DATABASE dbcl_source",
        "CREATE TABLE dbcl_source.orders (id INT PRIMARY KEY, status VARCHAR(10))",
        "INSERT INTO dbcl_source.orders VALUES (1, 'new'), (2, 'paid')",
        f"CREATE USER dbcl_experimenter IDENTIFIED BY '{PASSWORD}'",
        "GRANT SELECT, SHOW VIEW ON dbcl_source.* TO dbcl_experimenter",
        r"GRANT ALL PRIVILEGES ON `dbcl\_exp\_%`.* TO dbcl_experimenter",
    ]  # fmt: skip
    with root, root.cursor() as cur:
        for statement in setup:
            cur.execute(statement)
        config = {"host": server.host, "port": server.port or 3306, "ssl_mode": "preferred"}
        made = [
            await _connection(demo, name, adapter_id="mysql", config={**config, **who},
                              secrets={"password": secret})
            for name, who, secret in (
                ("exp-mysql", account, PASSWORD),
                ("exp-root", {**account, "username": server.username}, server.password),
            )
        ]  # fmt: skip
        results = []
        for connection in made:
            resp = await demo["owner"].post(f"{demo['project_url']}/experiments", json={
                "connection_id": connection, "change": "ALTER TABLE orders DROP COLUMN status",
                "queries": ["SELECT status FROM orders"], "iterations": 5, "authorized": True,
            })  # fmt: skip
            assert resp.status_code == 202, resp.text
            await _run_all(demo["app"], resp.json())
            listed = await demo["owner"].get(f"{demo['project_url']}/experiments")
            latest = listed.json()["items"][0]["id"]
            full = await demo["owner"].get(f"{demo['project_url']}/experiments/{latest}")
            results.append(full.json())
        cur.execute("SHOW COLUMNS FROM dbcl_source.orders")
        assert len(cur.fetchall()) == 2  # the source keeps its column
        cur.execute("SHOW DATABASES LIKE 'dbcl\\_exp\\_%'")
        assert not cur.fetchall()
        for statement in setup[:2]:
            cur.execute(statement)
    done, refused = results
    assert done["status"] == "completed" and done["cleaned"], done
    assert done["result"]["outcome"] == "queries_broke", done
    assert refused["status"] == "refused" and "could change more" in refused["error"], refused
