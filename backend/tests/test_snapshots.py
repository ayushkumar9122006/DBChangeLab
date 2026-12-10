"""Schema snapshots, background jobs, the explorer API and schema diff.

Discovery runs for real, against the external PostgreSQL database from ``conftest``
(read-only role) and a SQLite file. Jobs are executed in-process with the same code
the Celery worker runs (``execute_job``); only the queue transport is replaced.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.jobs.runner import EXECUTORS, execute_job
from tests.conftest import EXT_PASSWORD, ORGS, PG_CONFIG, SQLITE_DIR, TEST_DB_URL, ApiUser
from tests.test_connections import _create_pg, _member

EXT_ADMIN_URL = TEST_DB_URL.rsplit("/", 1)[0] + "/" + str(PG_CONFIG["database"])


@pytest.fixture
async def ctx(setup: dict[str, Any], app: Any) -> AsyncIterator[dict[str, Any]]:
    app.state.job_dispatcher.enqueued.clear()
    conn = (await _create_pg(setup)).json()
    org_id, project_id = setup["org"]["id"], setup["project"]["id"]
    project = f"{ORGS}/{org_id}/projects/{project_id}"
    yield {
        **setup,
        "app": app,
        "conn": conn,
        "project_url": project,
        "capture": f"{project}/connections/{conn['id']}/snapshots",
        "jobs": f"{ORGS}/{org_id}/jobs",
    }


async def _run(app: Any, job: dict[str, Any]) -> Any:
    return await execute_job(
        app.state.database,
        app.state.vault,
        app.state.connector_runtime,
        uuid.UUID(job["id"]),
        uuid.UUID(job["org_id"]),
    )


async def _capture(c: dict[str, Any], url: str | None = None, **options: Any) -> dict[str, Any]:
    resp = await c["owner"].post(url or c["capture"], json=options or None)
    assert resp.status_code == 202, resp.text
    job: dict[str, Any] = resp.json()
    outcome = await _run(c["app"], job)
    assert outcome.retry_in is None
    done: dict[str, Any] = (await c["owner"].get(f"{c['jobs']}/{job['id']}")).json()
    assert done["status"] == "succeeded", done
    return done


async def _snapshot(c: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
    sid = job["result"]["snapshot_id"]
    resp = await c["owner"].get(f"{c['project_url']}/snapshots/{sid}")
    assert resp.status_code == 200, resp.text
    data: dict[str, Any] = resp.json()
    return data


async def _ext_ddl(sql: str) -> None:
    engine = create_async_engine(EXT_ADMIN_URL, isolation_level="AUTOCOMMIT")
    async with engine.connect() as conn:
        await conn.execute(text(sql))
    await engine.dispose()


async def test_capture_real_postgres_snapshot(
    ctx: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    resp = await ctx["owner"].post(ctx["capture"])
    assert resp.status_code == 202, resp.text
    job = resp.json()
    assert job["status"] == "queued" and job["kind"] == "schema.snapshot"
    assert job["resource_id"] == ctx["conn"]["id"]
    assert [(str(j), str(o)) for j, o, _ in ctx["app"].state.job_dispatcher.enqueued] == [
        (job["id"], job["org_id"])
    ]
    # A second request while the job is queued returns the same job.
    again = await ctx["owner"].post(ctx["capture"])
    assert again.status_code == 202 and again.json()["id"] == job["id"]
    assert len(ctx["app"].state.job_dispatcher.enqueued) == 1

    await _run(ctx["app"], job)
    done = (await ctx["owner"].get(f"{ctx['jobs']}/{job['id']}")).json()
    assert done["status"] == "succeeded", done
    assert done["progress"] == 1.0 and done["attempts"] == 1 and done["finished_at"]
    snap = await _snapshot(ctx, done)
    assert snap["version"] == 1 and snap["engine"] == "postgresql"
    assert snap["adapter_id"] == "postgresql" and snap["complete"] is True
    assert snap["fingerprint"] == done["result"]["fingerprint"]
    assert len(snap["fingerprint"]) == 64
    assert snap["fingerprint_algorithm"] == "sha256/dbcl-canonical-v1"
    assert snap["kinds"]["table"] == 1 and snap["kinds"]["column"] == 2
    assert snap["object_count"] == sum(snap["kinds"].values())
    assert snap["server"]["version"] and snap["canonicalization"]
    assert snap["scope"]["database"] == PG_CONFIG["database"]

    # No secret anywhere: job rows, snapshot rows, objects, audit.
    async with owner_engine.connect() as conn:
        dump = " ".join(
            (
                await conn.execute(
                    text(
                        "SELECT (SELECT coalesce(string_agg(t::text, ' '), '') "
                        "FROM background_jobs t) || "
                        "(SELECT coalesce(string_agg(t::text, ' '), '') FROM schema_snapshots t)"
                        " || (SELECT coalesce(string_agg(t::text, ' '), '') FROM schema_objects t)"
                        " || (SELECT coalesce(string_agg(t::text, ' '), '') FROM audit_events t)"
                    )
                )
            ).scalars()
        )
        actions = (
            await conn.execute(text("SELECT action FROM audit_events ORDER BY occurred_at"))
        ).scalars()
        actions_list = list(actions)
    assert EXT_PASSWORD not in dump
    assert "schema.snapshot.request" in actions_list and "schema.snapshot.capture" in actions_list


async def test_explorer_browsing_and_search(ctx: dict[str, Any]) -> None:
    snap = await _snapshot(ctx, await _capture(ctx))
    objects = f"{ctx['project_url']}/snapshots/{snap['id']}/objects"
    roots = (await ctx["owner"].get(objects)).json()["items"]
    assert {o["kind"] for o in roots} >= {"database", "schema", "extension"}
    assert all(o["parent_key"] is None for o in roots)
    public = next(o for o in roots if o["kind"] == "schema" and o["name"] == "public")
    assert public["children"] >= 1
    tables = (await ctx["owner"].get(objects, params={"parent_key": public["key"]})).json()
    customers = next(o for o in tables["items"] if o["name"] == "customers")
    assert customers["kind"] == "table" and customers["origin"] == "catalog"
    assert customers["children"] >= 3  # two columns + primary key (+ its index)
    cols = (await ctx["owner"].get(objects, params={"parent_key": customers["key"]})).json()
    by_name = {o["name"]: o for o in cols["items"]}
    assert by_name["id"]["definition"]["data_type"] == "integer"
    assert by_name["email"]["definition"]["data_type"] == "text"
    assert any(o["kind"] == "primary_key" for o in cols["items"])

    one = await ctx["owner"].get(
        f"{ctx['project_url']}/snapshots/{snap['id']}/object", params={"key": customers["key"]}
    )
    assert one.status_code == 200 and one.json()["path"] == ["public", "customers"]
    missing = await ctx["owner"].get(
        f"{ctx['project_url']}/snapshots/{snap['id']}/object", params={"key": "table:nope"}
    )
    assert missing.status_code == 404

    found = (await ctx["owner"].get(objects, params={"q": "email"})).json()["items"]
    assert [o["key"] for o in found] == [by_name["email"]["key"]]
    only_tables = (await ctx["owner"].get(objects, params={"kind": "table", "q": "cust"})).json()
    assert [o["name"] for o in only_tables["items"]] == ["customers"]

    # Cursor pagination over children.
    first = (
        await ctx["owner"].get(objects, params={"parent_key": customers["key"], "limit": 1})
    ).json()
    assert len(first["items"]) == 1 and first["next_cursor"]
    second = (
        await ctx["owner"].get(
            objects,
            params={"parent_key": customers["key"], "limit": 1, "cursor": first["next_cursor"]},
        )
    ).json()
    assert second["items"][0]["key"] > first["items"][0]["key"]


async def test_versions_fingerprint_and_diff(ctx: dict[str, Any]) -> None:
    first = await _snapshot(ctx, await _capture(ctx))
    second = await _snapshot(ctx, await _capture(ctx, include_statistics=False))
    assert second["version"] == 2
    # Same schema, different options: same fingerprint, empty diff.
    assert second["fingerprint"] == first["fingerprint"]
    same = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots/{second['id']}/diff", params={"base": first["id"]}
        )
    ).json()
    assert same["same_fingerprint"] is True and same["total_changes"] == 0

    await _ext_ddl("ALTER TABLE customers ADD COLUMN note varchar(40) NOT NULL DEFAULT ''")
    try:
        await _ext_ddl("ALTER TABLE customers ALTER COLUMN email SET NOT NULL")
        await _ext_ddl("CREATE INDEX customers_email ON customers (email)")
        third = await _snapshot(ctx, await _capture(ctx))
    finally:
        await _ext_ddl("DROP INDEX IF EXISTS customers_email")
        await _ext_ddl("ALTER TABLE customers DROP COLUMN IF EXISTS note")
        await _ext_ddl("ALTER TABLE customers ALTER COLUMN email DROP NOT NULL")
    assert third["version"] == 3 and third["fingerprint"] != first["fingerprint"]

    diff = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots/{third['id']}/diff", params={"base": first["id"]}
        )
    ).json()
    assert diff["comparable"] is True and diff["same_fingerprint"] is False
    assert diff["base"]["version"] == 1 and diff["target"]["version"] == 3
    changes = {(c["kind"], c["path"][-1]): c for c in diff["changes"]}
    added = changes[("column", "note")]
    assert added["change"] == "added" and added["structural"] is True
    assert changes[("index", "customers_email")]["change"] == "added"
    email = changes[("column", "email")]
    assert email["change"] == "modified"
    nullable = next(a for a in email["attributes"] if a["attribute"] == "nullable")
    assert nullable["before"] is True and nullable["after"] is False
    assert diff["summary"]["added"] >= 2 and diff["summary"]["modified"] >= 1
    assert diff["summary"]["removed"] == 0

    # Reverse direction reports removals.
    back = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots/{first['id']}/diff", params={"base": third["id"]}
        )
    ).json()
    assert {(c["kind"], c["path"][-1], c["change"]) for c in back["changes"]} >= {
        ("column", "note", "removed"),
        ("index", "customers_email", "removed"),
    }

    limited = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots/{third['id']}/diff",
            params={"base": first["id"], "max_changes": 1},
        )
    ).json()
    assert limited["truncated"] is True and len(limited["changes"]) == 1
    assert limited["total_changes"] == diff["total_changes"]

    listing = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots", params={"connection_id": ctx["conn"]["id"]}
        )
    ).json()
    assert [s["version"] for s in listing["items"]] == [3, 2, 1]


async def test_cross_engine_diff_is_rejected(ctx: dict[str, Any]) -> None:
    path = os.path.join(SQLITE_DIR, f"snap-{uuid.uuid4().hex}.db")
    db = sqlite3.connect(path)
    db.execute("create table customers (id integer primary key, email text)")
    db.close()
    lite = await ctx["owner"].post(
        ctx["base"],
        json={
            "name": "lite",
            "adapter_id": "sqlite",
            "environment": "development",
            "config": {"path": path},
        },
    )
    assert lite.status_code == 201, lite.text
    url = f"{ctx['project_url']}/connections/{lite.json()['id']}/snapshots"
    lite_snap = await _snapshot(ctx, await _capture(ctx, url=url))
    assert lite_snap["engine"] == "sqlite" and lite_snap["kinds"]["table"] == 1
    pg_snap = await _snapshot(ctx, await _capture(ctx))
    resp = await ctx["owner"].get(
        f"{ctx['project_url']}/snapshots/{pg_snap['id']}/diff", params={"base": lite_snap["id"]}
    )
    assert resp.status_code == 422, resp.text


async def test_cancel_queued_job(ctx: dict[str, Any]) -> None:
    job = (await ctx["owner"].post(ctx["capture"])).json()
    resp = await ctx["owner"].post(f"{ctx['jobs']}/{job['id']}/cancel")
    assert resp.status_code == 200 and resp.json()["status"] == "cancelled"
    await _run(ctx["app"], job)  # the worker sees a final job and does nothing
    after = (await ctx["owner"].get(f"{ctx['jobs']}/{job['id']}")).json()
    assert after["status"] == "cancelled" and after["attempts"] == 0
    listing = (
        await ctx["owner"].get(
            f"{ctx['project_url']}/snapshots", params={"connection_id": ctx["conn"]["id"]}
        )
    ).json()
    assert listing["items"] == []
    # A new capture is possible once the previous job is final.
    new = (await ctx["owner"].post(ctx["capture"])).json()
    assert new["id"] != job["id"]


async def test_retryable_failure_is_retried_then_fails(ctx: dict[str, Any]) -> None:
    bad = await ctx["owner"].post(
        ctx["base"],
        json={
            "name": "down",
            "adapter_id": "postgresql",
            "environment": "development",
            "config": {**PG_CONFIG, "port": 1},
            "secrets": {"password": EXT_PASSWORD},
        },
    )
    assert bad.status_code == 201, bad.text
    url = f"{ctx['project_url']}/connections/{bad.json()['id']}/snapshots"
    job = (await ctx["owner"].post(url)).json()
    assert job["max_attempts"] == 3
    delays = []
    for _ in range(3):
        outcome = await _run(ctx["app"], job)
        delays.append(outcome.retry_in)
    assert delays == [15.0, 30.0, None]
    done = (await ctx["owner"].get(f"{ctx['jobs']}/{job['id']}")).json()
    assert done["status"] == "failed" and done["attempts"] == 3
    assert done["error"]["category"] == "connection_failed"
    assert EXT_PASSWORD not in str(done)


async def test_authentication_failure_is_not_retried(ctx: dict[str, Any]) -> None:
    wrong = "wrong-pass-91ce"  # gitleaks:allow
    conn = (await _create_pg(ctx, name="wrong", password=wrong)).json()
    url = f"{ctx['project_url']}/connections/{conn['id']}/snapshots"
    job = (await ctx["owner"].post(url)).json()
    assert (await _run(ctx["app"], job)).retry_in is None
    resp = await ctx["owner"].get(f"{ctx['jobs']}/{job['id']}")
    done = resp.json()
    assert done["status"] == "failed" and done["attempts"] == 1
    assert done["error"]["category"] == "authentication_failed"
    assert wrong not in resp.text


async def test_permissions(ctx: dict[str, Any], make_user: Any) -> None:
    viewer = await _member(make_user, ctx, "viewer@example.com", "viewer")
    analyst = await _member(make_user, ctx, "analyst@example.com", "analyst")
    assert (await viewer.post(ctx["capture"])).status_code == 403
    job = (await analyst.post(ctx["capture"])).json()
    assert job["created_by"] == analyst.id
    await _run(ctx["app"], job)
    done = (await viewer.get(f"{ctx['jobs']}/{job['id']}")).json()
    sid = done["result"]["snapshot_id"]
    snap_url = f"{ctx['project_url']}/snapshots/{sid}"
    assert (await viewer.get(snap_url)).status_code == 200
    assert (await viewer.get(snap_url + "/objects")).status_code == 200
    assert (await viewer.post(f"{ctx['jobs']}/{job['id']}/cancel")).status_code == 403
    assert (await analyst.delete(snap_url)).status_code == 403
    assert (await ctx["owner"].delete(snap_url)).status_code == 204
    assert (await viewer.get(snap_url)).status_code == 404


async def test_tenant_isolation(ctx: dict[str, Any], make_user: Any) -> None:
    snap = await _snapshot(ctx, await _capture(ctx))
    jobs = (await ctx["owner"].get(ctx["jobs"])).json()["items"]
    other: ApiUser = await make_user("mallory@example.com")
    other_org = await other.create_org("Evil")
    snap_url = f"{ctx['project_url']}/snapshots/{snap['id']}"
    # Not a member of the organization.
    assert (await other.get(snap_url)).status_code in (403, 404)
    assert (await other.post(ctx["capture"])).status_code in (403, 404)
    # Own organization id with foreign resource ids: nothing is visible.
    mine = f"{ORGS}/{other_org['id']}"
    project = (await other.post(f"{mine}/projects", json={"name": "P"})).json()
    foreign = f"{mine}/projects/{project['id']}/snapshots/{snap['id']}"
    assert (await other.get(foreign)).status_code == 404
    assert (await other.get(f"{mine}/jobs/{jobs[0]['id']}")).status_code == 404
    assert (await other.get(f"{mine}/jobs")).json()["items"] == []
    capture = f"{mine}/projects/{project['id']}/connections/{ctx['conn']['id']}/snapshots"
    assert (await other.post(capture)).status_code == 404


async def test_rls_hides_snapshots_from_other_tenants(
    ctx: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    await _capture(ctx)
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        await conn.execute(
            text("SELECT set_config('app.current_org_id', :o, false)"),
            {"o": str(uuid.uuid4())},
        )
        counts = [
            await conn.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
            for table in ("schema_snapshots", "schema_objects", "background_jobs")
        ]
        await conn.execute(text("RESET ROLE"))
        await conn.rollback()
    assert counts == [0, 0, 0]


async def test_snapshot_request_validation(ctx: dict[str, Any]) -> None:
    resp = await ctx["owner"].post(ctx["capture"], json={"sample_documents": 5000})
    assert resp.status_code == 422


def test_worker_registers_every_table() -> None:
    """The worker imports tasks without the API; foreign keys must still resolve."""
    code = (
        "import app.jobs.tasks\n"
        "from app.core.models import Base\n"
        "assert {'users', 'background_jobs', 'schema_snapshots'} <= set(Base.metadata.tables)\n"
    )
    done = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


async def test_unexpected_executor_error_fails_the_job(
    ctx: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*_: Any) -> Any:
        raise RuntimeError("unexpected")

    monkeypatch.setitem(EXECUTORS, "schema.snapshot", boom)
    job = (await ctx["owner"].post(ctx["capture"])).json()
    assert (await _run(ctx["app"], job)).retry_in is None
    done = (await ctx["owner"].get(f"{ctx['jobs']}/{job['id']}")).json()
    assert done["status"] == "failed" and done["error"]["category"] == "internal_error"
