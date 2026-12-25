"""Workload captures and plans against a real PostgreSQL database."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.workload.analysis import compare, recommendations
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def _query(sql: str, calls: int = 50, mean: float = 5.0, **extra: Any) -> dict[str, Any]:
    return {"fingerprint": sql[-12:], "text": sql, "calls": calls, "mean_ms": mean,
            "total_ms": calls * mean, **extra}  # fmt: skip


def _index(name: str, columns: list[str], **extra: Any) -> dict[str, Any]:
    return {"table": "public.orders", "name": name, "columns": columns, "unique": False,
            "primary": False, "partial": False, "method": "btree", "scans": 7, **extra}  # fmt: skip


def _capture(**extra: Any) -> dict[str, Any]:
    return {
        "engine": "postgresql", "connection_id": "c", "stats_since": "s", "queries": [],
        "tables": [{"table": "public.orders", "rows": 100_000, "full_scans": 40,
                    "full_scan_rows": 4_000_000}],
        "indexes": [], **extra,
    }  # fmt: skip


@pytest.mark.unit
def test_recommendations_need_evidence() -> None:
    by_status = _query("SELECT id FROM orders WHERE status = ? AND created_at > ?")
    found = recommendations(_capture(queries=[by_status]))
    assert [r["kind"] for r in found] == ["missing_index"]
    assert found[0]["confidence"] == "medium"
    assert '("status", "created_at")' in found[0]["change"]
    assert any("100000 rows" in e for e in found[0]["evidence"])
    covered = _capture(queries=[by_status], indexes=[_index("i", ["status"])])
    assert recommendations(covered) == []
    for quiet in (
        _capture(queries=[_query("SELECT id FROM orders WHERE a = ? OR b = ?")]),
        _capture(queries=[by_status], tables=[{"table": "public.orders", "rows": 10}]),
        _capture(queries=[by_status], tables=[{"table": "public.orders", "rows": 100_000}]),
    ):
        assert recommendations(quiet) == []
    wrapped = _capture(queries=[_query("SELECT id FROM orders WHERE LOWER(email) = ?")])
    assert "function_on_column" in {r["kind"] for r in recommendations(wrapped)}
    indexes = [_index("a", ["x"]), _index("ab", ["x", "y"]), _index("z", ["z"], scans=0),
               _index("u", ["u"], unique=True, scans=0),
               _index("n", ["n"], scans=None)]  # fmt: skip
    kinds = {(r["kind"], r["change"]) for r in recommendations(_capture(indexes=indexes))}
    assert kinds == {
        ("redundant_index", 'DROP INDEX CONCURRENTLY "public"."a";'),
        ("unused_index", 'DROP INDEX CONCURRENTLY "public"."z";'),
    }


@pytest.mark.unit
def test_regressions_use_the_interval_between_captures() -> None:
    before = _capture(queries=[_query("slow", 100, 5.0), _query("gone", 30, 1.0),
                               _query("rare", 2, 1.0)])  # fmt: skip
    after = _capture(queries=[_query("slow", 200, 12.5), _query("added"), _query("rare", 3, 90.0)])
    result = compare(before, after)
    changes = {i["text"]: i for i in result["items"]}
    assert result["interval"]
    assert changes["slow"]["change"] == "regressed"
    assert changes["slow"]["head_mean_ms"] == 20.0 and changes["slow"]["head_calls"] == 100
    assert [changes[k]["change"] for k in ("added", "gone", "rare")] == [
        "new", "not_seen", "too_few_calls",
    ]  # fmt: skip
    reset = compare(before, {**after, "stats_since": "later"})
    assert not reset["interval"]
    assert next(i for i in reset["items"] if i["text"] == "slow")["head_mean_ms"] == 12.5


async def test_capture_explain_and_compare(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project = demo["owner"], demo["project_url"]
    captures = f"{project}/workload-captures"

    async def capture(label: str) -> dict[str, Any]:
        resp = await owner.post(captures, json={"connection_id": demo["pg"]["id"], "label": label})
        assert resp.status_code == 202, resp.text
        await _run_all(demo["app"], resp.json())
        job = (await owner.get(f"{demo['org_url']}/jobs/{resp.json()['id']}")).json()
        assert job["status"] == "succeeded", job
        found: dict[str, Any] = (
            await owner.get(f"{captures}/{job['result']['capture_id']}")
        ).json()
        return found

    first = await capture("first")
    assert any(i["primary"] for i in first["indexes"])
    assert any(t["table"].endswith("orders") for t in first["tables"])
    # Without pg_stat_statements the capture must say so instead of showing an empty workload.
    assert first["queries"] or any("pg_stat_statements" in x for x in first["limitations"])

    second = await capture("second")
    compared = await owner.get(
        f"{project}/workload-comparison", params={"base": second["id"], "head": first["id"]}
    )
    assert compared.status_code == 200, compared.text

    explain = f"{project}/connections/{demo['pg']['id']}/explain"
    plan = await owner.post(explain, json={"sql": "SELECT * FROM orders WHERE status = 'x'"})
    assert plan.status_code == 200, plan.text
    assert plan.json()["nodes"] and plan.json()["analyzed"] is False
    for sql in ("DELETE FROM orders", "EXPLAIN ANALYZE SELECT 1", "SELECT * FROM missing_table"):
        refused = await owner.post(explain, json={"sql": sql})
        assert refused.status_code == 422, refused.text

    redis = await owner.post(captures, json={"connection_id": demo["redis"]["id"]})
    assert redis.status_code == 422
    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(f"{captures}/{first['id']}")).status_code == 200
    assert (await viewer.post(explain, json={"sql": "SELECT 1"})).status_code == 403
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        count = text("SELECT count(*) FROM workload_captures")
        assert (await conn.execute(count)).scalar() == 0
