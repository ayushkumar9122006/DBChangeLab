"""Scheduled snapshots and drift, against the real internal and external PostgreSQL."""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.audit.models import AuditEvent
from app.core.db import set_tenant_context
from app.core.errors import InvalidInput
from app.graph import service as graphs
from app.graph.builder import build_graph
from app.snapshots import alerts
from app.snapshots.models import SnapshotSchedule
from app.snapshots.scheduler import queue_due_snapshots
from tests.test_account import inbox  # noqa: F401  (pytest fixture)
from tests.test_connections import _member
from tests.test_snapshots import _capture, _ext_ddl, _run, ctx  # noqa: F401


def _url(c: dict[str, Any]) -> str:
    return f"{c['project_url']}/connections/{c['conn']['id']}/schedule"


async def _due(c: dict[str, Any], later_h: int = 0) -> list[tuple[uuid.UUID, uuid.UUID]]:
    now = datetime.now(UTC) + timedelta(hours=later_h, seconds=1)
    return await queue_due_snapshots(c["app"].state.database, c["app"].state.settings, now=now)


async def _scheduled_run(c: dict[str, Any], later_h: int) -> dict[str, Any]:
    ((job_id, _),) = await _due(c, later_h)
    job = (await c["owner"].get(f"{c['jobs']}/{job_id}")).json()
    await _run(c["app"], job)
    return (await c["owner"].get(f"{c['jobs']}/{job_id}")).json()


async def test_schedule_is_set_read_and_removed(ctx: dict[str, Any]) -> None:  # noqa: F811
    client = ctx["owner"]
    assert (await client.get(_url(ctx))).json() is None
    for wrong in (0, 721):
        assert (await client.put(_url(ctx), json={"interval_hours": wrong})).status_code == 422
    set_to = await client.put(_url(ctx), json={"interval_hours": 6})
    assert set_to.status_code == 200, set_to.text
    assert (await client.get(_url(ctx))).json()["interval_hours"] == 6
    assert (await client.delete(_url(ctx))).status_code == 204
    assert (await client.get(_url(ctx))).json() is None
    assert await _due(ctx, 100) == []


async def test_scheduled_snapshots_keep_only_changes(ctx: dict[str, Any]) -> None:  # noqa: F811
    client = ctx["owner"]
    await client.put(_url(ctx), json={"interval_hours": 1})
    first = await _scheduled_run(ctx, 0)
    assert first["status"] == "succeeded", first
    assert await _due(ctx) == []  # not due again for an hour

    same = await _scheduled_run(ctx, 2)
    assert same["result"]["unchanged"] is True
    assert same["result"]["version"] == first["result"]["version"]

    await _ext_ddl("CREATE TABLE IF NOT EXISTS drift_probe (id int)")
    try:
        changed = await _scheduled_run(ctx, 4)
    finally:
        await _ext_ddl("DROP TABLE IF EXISTS drift_probe")
    assert changed["result"]["version"] == first["result"]["version"] + 1
    listed = (
        await client.get(
            f"{ctx['project_url']}/snapshots", params={"connection_id": ctx["conn"]["id"]}
        )
    ).json()["items"]
    assert [s["changed_from_previous"] for s in listed] == [True, None]
    async with ctx["app"].state.database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=uuid.UUID(ctx["org"]["id"]))
        drift = await db.scalars(
            select(AuditEvent).where(AuditEvent.action == "schema.drift_detected")
        )
        assert len(list(drift)) == 1

    # A snapshot a person asks for is stored whether or not anything changed.
    await _capture(ctx)


async def test_other_organizations_see_no_schedule(
    ctx: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
) -> None:
    await ctx["owner"].put(_url(ctx), json={"interval_hours": 24})
    count = text("SELECT count(*) FROM snapshot_schedules")
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        await conn.execute(
            text("SELECT set_config('app.current_org_id', :o, false)"), {"o": str(uuid.uuid4())}
        )
        assert await conn.scalar(count) == 0
        await conn.execute(text("SELECT set_config('app.scheduler', 'on', false)"))
        assert await conn.scalar(count) == 1
        await conn.execute(text("RESET ROLE"))
        await conn.rollback()


async def test_viewers_may_look_but_not_set(ctx: dict[str, Any], make_user: Any) -> None:  # noqa: F811
    viewer = await _member(make_user, ctx, "viewer@example.com", "viewer")
    assert (await viewer.get(_url(ctx))).status_code == 200
    assert (await viewer.put(_url(ctx), json={"interval_hours": 1})).status_code == 403
    assert (await viewer.delete(_url(ctx))).status_code == 403
    stranger = await make_user("stranger@example.com")
    assert (await stranger.get(_url(ctx))).status_code in (403, 404)


@pytest.fixture
def receiver() -> Iterator[dict[str, Any]]:
    """A real HTTP server standing in for a chat service's incoming webhook."""
    state: dict[str, Any] = {"got": [], "answers": []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["content-length"]))
            state["got"].append((self.path, self.headers["host"], json.loads(body)))
            self.send_response(state["answers"].pop(0) if state["answers"] else 200)
            self.end_headers()

        def log_message(self, *_: Any) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    state["url"] = f"http://localhost:{server.server_port}/hooks/very-secret-token"
    yield state
    server.shutdown()


@pytest.fixture
def private_webhooks(ctx: dict[str, Any]) -> Iterator[None]:  # noqa: F811
    runtime = ctx["app"].state.connector_runtime
    originals = ctx["app"].state.settings, runtime.settings
    changes = {"alert_webhook_allow_private": True, "alert_retry_base_s": 0.0}
    ctx["app"].state.settings = originals[0].model_copy(update=changes)
    runtime.settings = originals[1].model_copy(update=changes)
    yield
    ctx["app"].state.settings, runtime.settings = originals


async def test_drift_is_announced_to_a_webhook(
    ctx: dict[str, Any],  # noqa: F811
    receiver: dict[str, Any],
    private_webhooks: None,
) -> None:
    owner = ctx["owner"]
    saved = await owner.put(_url(ctx), json={"interval_hours": 1, "webhook_url": receiver["url"]})
    assert saved.status_code == 200, saved.text
    assert saved.json()["webhook_host"] == "localhost"
    async with ctx["app"].state.database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=uuid.UUID(ctx["org"]["id"]))
        stored = await db.get(SnapshotSchedule, uuid.UUID(ctx["conn"]["id"]))
        assert stored is not None and b"very-secret-token" not in stored.webhook_ciphertext
    await _scheduled_run(ctx, 0)
    await _scheduled_run(ctx, 2)
    assert receiver["got"] == []  # the first look and an unchanged one say nothing

    receiver["answers"] = [503]  # tried again
    await _ext_ddl("CREATE TABLE IF NOT EXISTS alert_probe (id int)")
    try:
        await _scheduled_run(ctx, 4)
    finally:
        await _ext_ddl("DROP TABLE IF EXISTS alert_probe")
    assert len(receiver["got"]) == 2
    path, host, payload = receiver["got"][-1]
    assert path == "/hooks/very-secret-token" and host.startswith("localhost:")
    assert payload["event"] == "schema.drift_detected"
    assert payload["changes"] == {"added": 2, "removed": 0, "modified": 0}
    assert payload["connection"]["name"] in payload["text"]
    after = (await owner.get(_url(ctx))).json()
    assert after["last_alert_at"] and after["last_alert_error"] is None
    assert "very-secret-token" not in (await owner.get(_url(ctx))).text

    # Saving without an address keeps it; the alert's failure is shown, not raised.
    await owner.put(_url(ctx), json={"interval_hours": 1})
    receiver["answers"] = [404]
    assert (await _scheduled_run(ctx, 6))["status"] == "succeeded"
    assert (await owner.get(_url(ctx))).json()["last_alert_error"] == "answered HTTP 404"
    gone = await owner.put(_url(ctx), json={"interval_hours": 1, "webhook_url": ""})
    assert gone.json()["webhook_host"] is None


async def test_every_address_of_a_host_is_tried(
    app: Any, receiver: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = app.state.settings.model_copy(update={"alert_webhook_allow_private": True})
    monkeypatch.setattr(alerts, "_addresses", lambda *_: ["127.0.0.2", "127.0.0.1"])
    assert await alerts.post(receiver["url"], {"event": "test"}, settings) is None
    assert len(receiver["got"]) == 1


async def test_drift_is_mailed_to_whoever_saved_the_schedule(
    ctx: dict[str, Any],  # noqa: F811
    inbox: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = ctx["app"].state.connector_runtime
    for name in ("smtp_host", "smtp_port", "smtp_security", "mail_from", "public_url"):
        monkeypatch.setattr(runtime.settings, name, getattr(ctx["app"].state.settings, name))
    saved = await ctx["owner"].put(_url(ctx), json={"interval_hours": 1, "alert_email": True})
    assert saved.json()["email_available"] is True
    await _scheduled_run(ctx, 0)
    await _ext_ddl("CREATE TABLE IF NOT EXISTS mail_probe (id int)")
    try:
        await _scheduled_run(ctx, 2)
    finally:
        await _ext_ddl("DROP TABLE IF EXISTS mail_probe")
    alerts_sent = [m for m in inbox.messages if str(m["Subject"]).startswith("Schema drift")]
    assert [m["To"] for m in alerts_sent] == [ctx["owner"].email]
    text_ = bytes(alerts_sent[0].get_payload(decode=True)).decode()
    assert "2 added" in text_ and "https://app.example.com/orgs/" in text_


async def test_webhooks_may_not_reach_private_addresses(
    ctx: dict[str, Any],  # noqa: F811
    receiver: dict[str, Any],
) -> None:
    settings = ctx["app"].state.settings
    for url in (receiver["url"], "https://user@example.com/x", "ftp://example.com", "https://"):
        with pytest.raises(InvalidInput):
            alerts.check_url(url, settings)
    https = receiver["url"].replace("http:", "https:")
    assert await alerts.post(https, {}, settings) == "the host has a private address"
    metadata = settings.model_copy(update={"alert_webhook_allow_private": True})
    refused = await alerts.post("http://169.254.169.254/latest", {}, metadata)
    assert refused == "the host has an address that may not be called"
    assert receiver["got"] == []


async def test_retention_keeps_analysed_versions(ctx: dict[str, Any]) -> None:  # noqa: F811
    owner = ctx["owner"]
    first = await _capture(ctx)
    await owner.post(
        f"{ctx['project_url']}/change-analyses",
        json={"connection_id": ctx["conn"]["id"], "sql": "CREATE TABLE kept (id int)"},
    )
    graphed = await _capture(ctx)
    async with ctx["app"].state.database.sessionmaker() as db, db.begin():
        await set_tenant_context(db, org_id=uuid.UUID(ctx["org"]["id"]))
        for _ in range(3):  # only the newest may stay, and it needs the snapshot
            graph = await graphs.store_graph(
                db, org_id=uuid.UUID(ctx["org"]["id"]), project_id=uuid.UUID(ctx["project"]["id"]),
                job_id=None, created_by=None, scan_ids=[],
                snapshot_ids=[uuid.UUID(graphed["result"]["snapshot_id"])],
                built=build_graph([], []), duration_ms=1.0,
            )  # fmt: skip
        removed = await graphs.apply_retention(db, uuid.UUID(ctx["project"]["id"]), 1)
        assert removed == [1, 2] and graph.version == 3
    for _ in range(3):
        await _capture(ctx)
    await owner.put(_url(ctx), json={"interval_hours": 1, "keep_versions": 2})
    await _ext_ddl("CREATE TABLE IF NOT EXISTS keep_probe (id int)")
    try:
        last = await _scheduled_run(ctx, 1)
    finally:
        await _ext_ddl("DROP TABLE IF EXISTS keep_probe")
    listed = await owner.get(
        f"{ctx['project_url']}/snapshots", params={"connection_id": ctx["conn"]["id"]}
    )
    versions = [s["version"] for s in listed.json()["items"]]
    newest = last["result"]["version"]
    assert versions == [
        newest, newest - 1, graphed["result"]["version"], first["result"]["version"],
    ]  # fmt: skip
    current = await owner.get(f"{ctx['project_url']}/graphs/latest")
    assert current.json()["id"]


async def test_export_and_possible_renames(ctx: dict[str, Any]) -> None:  # noqa: F811
    await _ext_ddl("DROP TABLE IF EXISTS rename_a, rename_b")
    await _ext_ddl("CREATE TABLE rename_a (id int PRIMARY KEY, code varchar(17), n bigint)")
    url = f"{ctx['project_url']}/snapshots"
    try:
        one = (await _capture(ctx))["result"]["snapshot_id"]
        await _ext_ddl("ALTER TABLE rename_a RENAME COLUMN code TO reference")
        two = (await _capture(ctx))["result"]["snapshot_id"]
        await _ext_ddl("ALTER TABLE rename_a RENAME TO rename_b")
        three = (await _capture(ctx))["result"]["snapshot_id"]
    finally:
        await _ext_ddl("DROP TABLE IF EXISTS rename_a, rename_b")
    column = (await ctx["owner"].get(f"{url}/{two}/diff", params={"base": one})).json()
    assert [(r["kind"], r["before_path"][-1], r["after_path"][-1]) for r in
            column["possible_renames"]] == [("column", "code", "reference")]  # fmt: skip
    assert column["summary"]["added"] == column["summary"]["removed"] == 1
    table = (await ctx["owner"].get(f"{url}/{three}/diff", params={"base": two})).json()
    assert [(r["kind"], r["before_path"][-1], r["after_path"][-1]) for r in
            table["possible_renames"]] == [("table", "rename_a", "rename_b")]  # fmt: skip

    exported = (await ctx["owner"].get(f"{url}/{three}/export")).json()
    assert exported["format"] == "dbchangelab-snapshot-v1"
    assert len(exported["objects"]) == exported["snapshot"]["object_count"]
