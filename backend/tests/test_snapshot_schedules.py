"""Scheduled snapshots and drift, against the real internal and external PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.audit.models import AuditEvent
from app.core.db import set_tenant_context
from app.snapshots.scheduler import queue_due_snapshots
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
