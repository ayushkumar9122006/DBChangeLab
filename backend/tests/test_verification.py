"""Post-deployment verification: the comparisons, and a real deployment on PostgreSQL."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import make_url, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.verification import engine
from tests.test_connections import _member
from tests.test_graph import (  # noqa: F401  (fixtures)
    DEMO_DB,
    TEST_DB_URL,
    _run_all,
    demo,
    demo_databases_ready,
)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def _q(name: str, calls: int, total: float) -> dict[str, Any]:
    return {"fingerprint": name, "text": name, "calls": calls, "total_ms": total}


def test_queries_are_compared_over_the_window_between_captures() -> None:
    before = {"stats_since": None, "queries": [_q("a", 100, 100.0), _q("b", 10, 10.0)]}
    # "a" averaged 1 ms; its 10 new calls average 20 ms although the total average is 2.7 ms.
    after = {"stats_since": None, "queries": [_q("a", 110, 300.0), _q("b", 12, 12.0),
                                              _q("c", 9, 9.0)]}  # fmt: skip
    found = engine.queries(before, after)
    assert not found["statistics_reset"] and found["regressed"] == 1
    assert found["compared"][0]["after_ms"] == 20.0 and found["compared"][0]["calls"] == 10
    assert (found["new_queries"], found["too_few_calls"]) == (1, 1)
    reset = engine.queries(before, {"stats_since": None, "queries": [_q("a", 50, 50.0)]})
    assert reset["statistics_reset"] and reset["compared"][0]["state"] == "similar"


def test_contracts_errors_and_prediction() -> None:
    def result(key: str, outcome: str) -> dict[str, Any]:
        return {"contract_id": key, "name": key, "outcome": outcome}

    found = engine.contracts(
        [result("a", "passed"), result("b", "violated"), result("c", "passed")],
        [result("a", "violated"), result("b", "violated")],
    )
    assert found["newly_violated"] == ["a"] and found["already_violated"] == ["b"]
    assert found["no_longer_run"] == 1
    assert engine.error_rate(None, 1.0) is None
    assert engine.error_rate(0.1, 2.0) == {"before_pct": 0.1, "after_pct": 2.0, "increased": True}
    empty = engine.queries({"queries": []}, {"queries": []})
    run = {"operations": [], "operations_checked": True, "snapshot_complete": True,
           "unexpected_changes": [], "contracts": None, "queries": empty, "error_rate": None,
           "prediction": {"duration_result": None}}  # fmt: skip
    assert "no query statistics" in str(engine.outcome(run)[1])
    predicted = {"verdict": "warning", "duration_s": [1, 2]}
    assert engine.prediction(predicted, 3)["duration_result"] == "above"
    assert engine.prediction(predicted, None)["duration_result"] is None


async def test_a_real_deployment_is_verified(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project, pg = demo["owner"], demo["project_url"], demo["pg"]["id"]

    async def capture(path: str, body: dict[str, Any]) -> None:
        resp = await owner.post(f"{project}/{path}", json=body)
        assert resp.status_code == 202, resp.text
        await _run_all(demo["app"], resp.json())

    async def snapshot() -> None:
        await capture(f"connections/{pg}/snapshots", {})

    contract = {"name": "status present", "table": "orders", "severity": "high",
                "rule": {"type": "not_null", "columns": ["status"]}}  # fmt: skip
    assert (await owner.post(f"{project}/contracts", json=contract)).status_code == 201
    change = "ALTER TABLE orders ADD COLUMN note text; CREATE INDEX orders_note ON orders (note)"
    analysis = (await owner.post(f"{project}/change-analyses",
                                 json={"connection_id": pg, "sql": change})).json()  # fmt: skip
    assessment = (await owner.post(f"{project}/risk-assessments",
                                   json={"analysis_id": analysis["id"]})).json()  # fmt: skip
    await snapshot()
    await capture("contract-runs", {"connection_id": pg})

    url = f"{project}/verifications"
    body = {"assessment_id": assessment["id"], "label": "add note", "approved": True}
    refused = await owner.post(url, json={**body, "approved": False})
    assert refused.status_code == 422
    analyst = await _member(make_user, demo, "analyst@example.com", "analyst")
    assert (await analyst.post(url, json=body)).status_code == 403
    created = await owner.post(url, json=body)
    assert created.status_code == 201, created.text
    runs = f"{url}/{created.json()['id']}/runs"

    def now() -> dict[str, Any]:
        return {"deployed_at": datetime.now(UTC).isoformat()}

    early = await owner.post(runs, json={"deployed_at": "2020-01-01T00:00:00Z"})
    assert early.status_code == 422 and "baseline" in early.text
    deployed = now()
    missing = await owner.post(runs, json=deployed)
    assert missing.status_code == 422 and "after the deployment" in missing.text

    # Only half of the change is deployed, plus something nobody asked for.
    database = create_async_engine(make_url(TEST_DB_URL).set(database=DEMO_DB))

    async def execute(*statements: str) -> None:
        async with database.begin() as conn:
            for statement in statements:
                await conn.execute(text(statement))

    try:
        await execute("ALTER TABLE orders ADD COLUMN note text",
                      "CREATE TABLE surprise (id int)")  # fmt: skip
        deployed = now()
        await snapshot()
        await capture("contract-runs", {"connection_id": pg})
        half = (await owner.post(runs, json={**deployed, "actual_duration_s": 900})).json()
        run = half["runs"][-1]
        assert half["outcome"] == "fail", run
        states = {o["operation"].split()[0]: o["state"] for o in run["operations"]}
        assert states == {"add": "applied", "create": "not_applied"}, run["operations"]
        surprises = sorted(run["unexpected_changes"])
        assert surprises == ["added column public.surprise.id", "added table public.surprise"]
        assert run["contracts"]["newly_violated"] == [] and run["contracts"]["checked"] == 1
        assert run["prediction"]["duration_result"] == "above"

        await execute("CREATE INDEX orders_note ON orders (note)", "DROP TABLE surprise")
        await snapshot()
        done = (await owner.post(runs, json=deployed)).json()
        run = done["runs"][-1]
        # Everything is there; without a workload capture the result is not a pass.
        assert done["outcome"] == "inconclusive" and len(done["runs"]) == 2, run
        assert [r["level"] for r in run["reasons"]] == ["inconclusive"], run["reasons"]
        assert "workload" in run["reasons"][0]["detail"]
        assert run["unexpected_changes"] == []
    finally:
        await execute("DROP TABLE IF EXISTS surprise",
                      "ALTER TABLE orders DROP COLUMN IF EXISTS note")  # fmt: skip
        await database.dispose()
    report = await owner.get(f"{url}/{created.json()['id']}/report")
    assert "## Run 2: inconclusive" in report.text
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (await conn.execute(text("SELECT count(*) FROM verifications"))).scalar() == 0
