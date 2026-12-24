"""Migration analysis end to end: the demo application's migrations (from a real scan), real
PostgreSQL and Redis snapshots, the dependency graph, and proposed changes as SQL text."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.test_connections import _member
from tests.test_graph import demo, demo_databases_ready  # noqa: F401  (pytest fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)

ALEMBIC_2 = "orders-api/migrations/versions/0002_order_items.py"
SECRET = "do-not-store-this-literal"


async def _analyse(d: dict[str, Any], **body: Any) -> dict[str, Any]:
    body.setdefault("connection_id", d["pg"]["id"])
    resp = await d["owner"].post(f"{d['project_url']}/change-analyses", json=body)
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _codes(result: dict[str, Any]) -> dict[str, str]:
    return {f["code"]: f["severity"] for f in result["findings"]}


async def test_migrations_are_discovered_in_order(demo: dict[str, Any]) -> None:  # noqa: F811
    listed = (await demo["owner"].get(f"{demo['project_url']}/migrations")).json()
    assert len(listed) == 1 and listed[0]["needs_rescan"] is False
    chains = {c["tool"]: c for c in listed[0]["chains"]}
    assert [m["revision"] for m in chains["alembic"]["migrations"]] == ["0001", "0002"]
    assert [m["head"] for m in chains["alembic"]["migrations"]] == [False, True]
    assert chains["alembic"]["problems"] == [] and chains["prisma"]["migrations"]


async def test_a_migration_that_has_run_is_recognised(demo: dict[str, Any]) -> None:  # noqa: F811
    result = await _analyse(demo, repository_id=demo["repo"]["id"], path=ALEMBIC_2)
    assert result["source_kind"] == "repository" and result["migration_path"] == ALEMBIC_2
    assert [o["status"] for o in result["operations"]] == ["already_applied", "already_applied"]
    assert result["risk_level"] == "none" and result["conclusive"] is True, result["checks"]
    assert {c["status"] for c in result["checks"]} == {"ran"}


async def test_dropping_a_column_traces_the_application(demo: dict[str, Any]) -> None:  # noqa: F811
    result = await _analyse(demo, sql="ALTER TABLE orders DROP COLUMN status;")
    assert result["engine"] == "postgresql" and result["snapshot_version"] == 1
    assert result["conclusive"] is True, result["checks"]
    assert result["risk_level"] == "critical"
    codes = _codes(result)
    assert codes["data_loss"] == "high" and codes["application_impact"] == "critical"
    impact = result["impact"][0]
    assert impact["object"] == "status"
    found = {(i["kind"], i["label"]): i for i in impact["items"]}
    # The same components the Phase 5 acceptance test derives by hand, minus migrations.
    for key in (
        ("endpoint", "GET /customers/top"),
        ("endpoint", "POST /orders/{order_id}/cancel"),
        ("orm_model", "Order"),
    ):
        assert found[key]["certainty"] == "confirmed", key
    assert found[("job", "orders.expire_pending")]["certainty"] == "inferred"
    assert found[("endpoint", "POST /orders")]["certainty"] == "uncertain"
    assert not any(kind == "migration" for kind, _ in found)
    url = found[("orm_model", "Order")]["url"]
    assert url and "/acme/shop/blob/" in url and "models.py#L" in url

    listed = (await demo["owner"].get(f"{demo['project_url']}/change-analyses")).json()
    assert [a["id"] for a in listed["items"]] == [result["id"]]
    again = await demo["owner"].get(f"{demo['project_url']}/change-analyses/{result['id']}")
    assert again.json() == result


async def test_incomplete_analysis_is_never_risk_free(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
) -> None:
    sql = (
        "CREATE TABLE audit_log (id int PRIMARY KEY);\n"
        f"CREATE TRIGGER x BEFORE UPDATE ON orders EXECUTE FUNCTION f('{SECRET}');"
    )
    result = await _analyse(demo, sql=sql)
    assert _codes(result) == {"not_analysed": "medium"}
    assert result["conclusive"] is False and result["risk_level"] == "medium"
    assert {c["name"]: c["status"] for c in result["checks"]}["static_analysis"] == "partial"
    # The submitted text is not stored anywhere in the analysis or the audit log.
    async with owner_engine.connect() as conn:
        for table in ("change_analyses", "audit_events"):
            hits = await conn.scalar(
                text(f"SELECT count(*) FROM {table} t WHERE t::text LIKE :s"),  # noqa: S608
                {"s": f"%{SECRET}%"},
            )
            assert hits == 0, table


async def test_locking_and_constraints_on_the_real_schema(demo: dict[str, Any]) -> None:  # noqa: F811
    result = await _analyse(
        demo,
        sql="ALTER TABLE orders ADD COLUMN channel text NOT NULL;"
        "CREATE INDEX ix_orders_status ON orders (status);"
        "ALTER TABLE orders ALTER COLUMN status TYPE varchar(5);"
        "ALTER TABLE nothing DROP COLUMN x;",
    )
    codes = _codes(result)
    assert codes["not_null_without_default"] in ("medium", "high")
    assert codes["type_narrowing"] == "high" and codes["conflict"] == "high"
    assert "blocking_operation" in codes
    ops = result["operations"]
    assert ops[1]["behaviour"]["lock"] == "SHARE" and ops[1]["behaviour"]["blocks_writes"]
    assert ops[2]["behaviour"]["work"] == "rewrite" and ops[3]["status"] == "conflict"
    # POST /orders writes the table, so the new required column affects it.
    added = next(i for i in result["impact"] if i["operation"] == 0)
    assert any(i["label"] == "POST /orders" for i in added["items"])


async def test_requests_permissions_and_isolation(
    demo: dict[str, Any],  # noqa: F811
    make_user: Any,
    owner_engine: AsyncEngine,
) -> None:
    url = f"{demo['project_url']}/change-analyses"
    body = {"connection_id": demo["pg"]["id"], "sql": "ALTER TABLE orders DROP COLUMN total"}
    redis = await demo["owner"].post(url, json={**body, "connection_id": demo["redis"]["id"]})
    assert redis.status_code == 422 and "redis" in redis.text
    both = await demo["owner"].post(url, json={**body, "path": ALEMBIC_2})
    assert both.status_code == 422
    empty = await demo["owner"].post(url, json={**body, "sql": "-- nothing"})
    assert empty.status_code == 422
    missing = await demo["owner"].post(
        url,
        json={"connection_id": demo["pg"]["id"], "repository_id": demo["repo"]["id"], "path": "no"},
    )
    assert missing.status_code == 404

    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(url)).status_code == 200
    assert (await viewer.post(url, json=body)).status_code == 403
    analyst = await _member(make_user, demo, "analyst@example.com", "analyst")
    created = await analyst.post(url, json=body)
    assert created.status_code == 201

    other = await make_user("mallory@example.com")
    await other.create_org("Other")
    assert (await other.get(f"{url}/{created.json()['id']}")).status_code in (403, 404)
    async with owner_engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM change_analyses")) == 1
        await conn.execute(text("SET ROLE dbchangelab_app"))
        await conn.execute(
            text("SELECT set_config('app.current_org_id', :o, false)"), {"o": str(uuid.uuid4())}
        )
        assert await conn.scalar(text("SELECT count(*) FROM change_analyses")) == 0
        await conn.rollback()

    # An analysis never outlives the evidence it was derived from.
    resp = await demo["owner"].delete(f"{demo['repos']}/{demo['repo']['id']}")
    assert resp.status_code == 204, resp.text
    assert (await demo["owner"].get(url)).json()["items"] == []
