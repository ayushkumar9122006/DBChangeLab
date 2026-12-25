"""Deployment risk: the pure rules, and an assessment from real stored evidence."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.risk.engine import Evidence, TableSize, assess
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def _op(index: int, work: str, *, lock: str = "ACCESS EXCLUSIVE", **extra: Any) -> dict[str, Any]:
    behaviour = {"work": work, "lock": lock, "blocks_reads": lock == "ACCESS EXCLUSIVE",
                 "blocks_writes": True}  # fmt: skip
    return {"index": index, "description": f"op {index}", "table": "public.orders",
            "status": "applies", "behaviour": behaviour, "estimated_rows": None,
            **extra}  # fmt: skip


def _evidence(operations: list[dict[str, Any]], **extra: Any) -> Evidence:
    check = {"name": "application_impact", "status": "ran", "reason": ""}
    analysis = {"operations": operations, "findings": [], "risk_level": "none", "checks": [check]}
    complete: dict[str, Any] = {
        "sizes": {"public.orders": TableSize(10**9, 1_000_000)},
        "workload": {"seconds": 100.0, "queries": [
            {"text": "UPDATE orders SET a = $1", "kind": "update", "calls": 1000},
            {"text": "SELECT * FROM public.orders", "kind": "select", "calls": 500},
            {"text": "SELECT * FROM orders_archive", "kind": "select", "calls": 9},
        ]},
        "compatibility": {"recommended": "x", "issue_count": 0, "breaks": False},
        "contracts": {"verdict": "pass"},
    }  # fmt: skip
    return Evidence(analysis=analysis, **{**complete, **extra})


def _assess(evidence: Evidence, **policy: Any) -> dict[str, Any]:
    policy = {"required": ["workload", "contracts"], "max_blocking_s": None, **policy}
    return assess(evidence, engine="postgresql", **policy)


def test_durations_are_ranges_from_size_and_say_so() -> None:
    result = _assess(_evidence([_op(0, "rewrite")]))
    assert result["duration_s"] == [10.0, 100.0] and "assumed" in result["operations"][0]["basis"]
    assert result["extra_disk_bytes"] == [10**9, 2 * 10**9]
    assert result["verdict"] == "warning" and result["confidence"] == "medium"
    [exposure] = result["workload"]
    assert (exposure["queries"], exposure["blocked_queries"]) == (2, 2)
    assert exposure["statements_waiting"] == [150.0, 1500.0]


def test_a_measurement_replaces_the_assumption() -> None:
    evidence = _evidence(
        [_op(0, "index_build", lock="SHARE")], measured={0: 2000.0},
        experiment={"outcome": "faster", "size_delta": 5},
    )  # fmt: skip
    result = _assess(evidence)
    assert result["duration_s"] == [2.0, 6.0] and result["confidence"] == "high"
    assert result["workload"][0]["blocked_queries"] == 1  # SHARE lets reads through


@pytest.mark.parametrize(
    ("fields", "policy", "verdict"),
    [
        ({}, {}, "pass"),
        ({"workload": None}, {}, "inconclusive"),
        ({"contracts": None}, {}, "inconclusive"),
        ({}, {"required": ["experiment"]}, "inconclusive"),
        ({"contracts": {"verdict": "block"}}, {}, "block"),
        ({"contracts": {"verdict": "block"}, "workload": None}, {}, "block"),
        ({"experiment": {"outcome": "queries_broke", "size_delta": 0}}, {}, "block"),
        ({"compatibility": {"recommended": None, "issue_count": 2, "breaks": True}}, {}, "block"),
        ({"rehearsals": ["left_partial"]}, {}, "warning"),
    ],
)
def test_verdicts(fields: dict[str, Any], policy: dict[str, Any], verdict: str) -> None:
    result = _assess(_evidence([_op(0, "metadata")], **fields), **policy)
    assert result["verdict"] == verdict, result["reasons"]
    assert (result["strategy"] == "do not deploy") == (verdict == "block")


def test_blocking_limit_and_unknowns_never_pass() -> None:
    rewrite = _evidence([_op(0, "rewrite")])
    assert _assess(rewrite, max_blocking_s=5)["verdict"] == "block"
    assert _assess(rewrite, max_blocking_s=50)["verdict"] == "warning"
    unsized = _assess(_evidence([_op(0, "scan")], sizes={}))
    assert unsized["verdict"] == "inconclusive" and unsized["duration_s"] is None
    assert unsized["confidence"] == "low" and unsized["risk"] == "unknown"


async def test_assessment_uses_only_matching_evidence(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
) -> None:
    owner, project = demo["owner"], demo["project_url"]
    change = "CREATE INDEX orders_total_idx ON orders (total)"
    analysis = await owner.post(
        f"{project}/change-analyses", json={"connection_id": demo["pg"]["id"], "sql": change}
    )
    assert analysis.status_code == 201, analysis.text
    url = f"{project}/risk-assessments"
    resp = await owner.post(url, json={"analysis_id": analysis.json()["id"]})
    assert resp.status_code == 201, resp.text
    first = resp.json()
    assert first["verdict"] == "inconclusive", first
    assert {"workload", "compatibility", "contracts"} <= set(first["missing_evidence"])
    [op] = first["operations"]
    assert op["work"] == "index_build" and op["blocks_writes"] and op["duration_s"], op
    assert any("CONCURRENTLY" in r for r in first["recommendations"])

    # Evidence appears once it exists, but only for exactly this change.
    contract = {"name": "has id", "table": "orders", "severity": "high",
                "rule": {"type": "not_null", "columns": ["id"]}}  # fmt: skip
    await owner.post(f"{project}/contracts", json=contract)
    run = await owner.post(f"{project}/contract-runs", json={"connection_id": demo["pg"]["id"]})
    assert run.status_code == 202, run.text
    await _run_all(demo["app"], run.json())
    again = (await owner.post(url, json={"analysis_id": analysis.json()["id"],
                                         "required_evidence": []})).json()  # fmt: skip
    assert "contracts" not in again["missing_evidence"], again
    assert "contract_run" in {e["kind"] for e in again["evidence"]}
    listed = (await owner.get(url)).json()["items"]
    assert [a["id"] for a in listed] == [again["id"], first["id"]]
    report = await owner.get(f"{url}/{again['id']}/report")
    assert "# Deployment risk assessment" in report.text

    # A measurement counts for the same statements only, however they are laid out.
    async def measure(statement: str) -> None:
        async with owner_engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO experiments (id, org_id, project_id, connection_id, kind, label, "
                    "status, spec, result, sandbox_name, cleaned) SELECT gen_random_uuid(), "
                    "org_id, project_id, connection_id, 'experiment', '', 'completed', "
                    "CAST(:spec AS jsonb), CAST(:result AS jsonb), 'x', true "
                    "FROM change_analyses WHERE id = :id"
                ),
                {"id": analysis.json()["id"], "spec": json.dumps({"change": statement}),
                 "result": json.dumps({
                     "outcome": "faster", "size_before_bytes": 1, "size_after_bytes": 9,
                     "steps": [{"statement": statement, "duration_ms": 500, "error": None}],
                 })},
            )  # fmt: skip

    body = {"analysis_id": analysis.json()["id"]}
    await measure("CREATE INDEX orders_total_idx ON orders (status)")  # another column
    assert "experiment" in (await owner.post(url, json=body)).json()["missing_evidence"]
    await measure("create index orders_total_idx\n  ON orders (total);  -- same")
    measured = (await owner.post(url, json=body)).json()
    assert measured["operations"][0]["duration_s"] == [0.5, 1.5], measured
    assert measured["measured_size_change_bytes"] == 8
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (await conn.execute(text("SELECT count(*) FROM risk_assessments"))).scalar() == 0
