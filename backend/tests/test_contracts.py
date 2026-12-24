"""Data contracts end to end against a real PostgreSQL database."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.contracts.evaluate import compare, verdict
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def _result(outcome: str, violations: int | None = 0, **extra: Any) -> dict[str, Any]:
    return {"contract_id": "c", "name": "n", "version": 1, "severity": "high", "total": 3,
            "value": None, "outcome": outcome, "violations": violations, **extra}  # fmt: skip


@pytest.mark.unit
def test_verdicts_and_comparisons() -> None:
    assert verdict([]) == "inconclusive"
    assert verdict([_result("passed"), _result("error", None)]) == "inconclusive"
    assert verdict([_result("violated", 1), _result("error", None)]) == "block"
    assert verdict([_result("violated", 1, severity="low")]) == "warning"
    assert verdict([_result("passed"), _result("measured", None)]) == "pass"
    changes = {
        compare([before], [after])[0]["change"]
        for before, after in (
            (_result("passed"), _result("violated", 2)),
            (_result("violated", 2), _result("passed")),
            (_result("measured", None, value="1"), _result("measured", None, value="2")),
            (_result("passed"), _result("passed", version=2)),
            (_result("error", None), _result("passed")),
        )
    }
    assert changes == {"newly_violated", "fixed", "value_changed", "not_comparable"}


async def test_contracts_run_compare_and_report(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project = demo["owner"], demo["project_url"]
    contracts, runs = f"{project}/contracts", f"{project}/contract-runs"

    async def add(name: str, table: str, rule: dict[str, Any], **extra: Any) -> str:
        body = {"name": name, "table": table, "rule": rule, **extra}
        resp = await owner.post(contracts, json=body)
        assert resp.status_code == 201, resp.text
        return str(resp.json()["id"])

    amount = await add("total is not negative", "orders",
                       {"type": "range", "column": "total", "minimum": 0})  # fmt: skip
    await add("emails are unique", "public.customers", {"type": "unique", "columns": ["email"]})
    await add("bad column", "orders", {"type": "not_null", "columns": ["nope"]}, severity="low")
    await add("order count", "orders", {"type": "metric", "measure": "count"})
    assert (await owner.post(contracts, json={
        "name": "order count", "table": "orders", "rule": {"type": "metric", "measure": "count"},
    })).status_code == 409  # fmt: skip

    async def run(label: str) -> dict[str, Any]:
        resp = await owner.post(runs, json={"connection_id": demo["pg"]["id"], "label": label})
        assert resp.status_code == 202, resp.text
        await _run_all(demo["app"], resp.json())
        job = (await owner.get(f"{demo['org_url']}/jobs/{resp.json()['id']}")).json()
        assert job["status"] == "succeeded", job
        found = await owner.get(f"{runs}/{job['result']['run_id']}")
        result: dict[str, Any] = found.json()
        return result

    before = await run("before")
    by_name = {r["name"]: r for r in before["results"]}
    assert by_name["bad column"]["outcome"] == "error"
    assert before["verdict"] == "inconclusive", before["results"]
    assert by_name["emails are unique"]["outcome"] == "passed"

    # A second version tightens the rule so that existing rows break it.
    revised = await owner.post(f"{contracts}/{amount}/versions", json={
        "rule": {"type": "range", "column": "total", "maximum": -1},
    })  # fmt: skip
    assert revised.status_code == 201
    assert [v["version"] for v in revised.json()["versions"]] == [2, 1]
    after = await run("after")
    broken = next(r for r in after["results"] if r["name"] == "total is not negative")
    total = by_name["order count"]["value"]
    if total != "0":
        assert broken["outcome"] == "violated" and after["verdict"] == "block"
        assert broken["samples"] and set(broken["samples"][0]) == {"id", "total"}

    compared = await owner.get(
        f"{project}/contract-comparison", params={"base": before["id"], "head": after["id"]}
    )
    changes = {i["name"]: i["change"] for i in compared.json()["items"]}
    assert changes["total is not negative"] == "not_comparable"
    assert changes["order count"] == "unchanged"
    report = await owner.get(f"{runs}/{after['id']}/report")
    assert report.headers["content-type"].startswith("text/markdown")
    assert "Data contract evidence report" in report.text

    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    body = {"connection_id": demo["pg"]["id"]}
    assert (await viewer.get(f"{runs}/{after['id']}")).status_code == 200
    assert (await viewer.post(runs, json=body)).status_code == 403
    redis = {"connection_id": demo["redis"]["id"]}
    wrong = await owner.post(runs, json=redis)
    assert wrong.status_code == 422 and "not available for redis" in wrong.text
    assert (await owner.delete(f"{contracts}/{amount}")).status_code == 204
    assert len((await owner.get(contracts)).json()) == 3
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        count = text("SELECT count(*) FROM contract_runs")
        assert (await conn.execute(count)).scalar() == 0
