"""Change passports from real stored evidence, and their exports."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.passports import document, render
from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)


def test_exports_show_everything_and_escape_content() -> None:
    hostile = "<script>alert(1)</script> | `x`"
    doc = {"change": {"statements": [hostile]}, "rows": [{"name": hostile, "ok": True}],
           "nested": [{"deep": {"queries": ["SELECT '</pre><b>'"]}}], "empty": []}  # fmt: skip
    md, page = render.markdown(doc, "abc"), render.to_html(doc, "abc")
    assert "<script" not in page and "<b>'" not in page and "&lt;script&gt;" in page
    assert "<script" not in md.split("```")[0] and "\\|" in md
    for output in (md, page):
        assert "SELECT" in output and "Empty" in output and "Deep" in output
    redacted = document.redact({"a": [{"b": "using hunter22 here"}]}, ["hunter22"])
    assert redacted == {"a": [{"b": "using [REDACTED] here"}]}


def test_field_names_shared_with_sql_can_hold_records() -> None:
    doc = {"change": {"source": "sql"}, "runs": [{"queries": {"compared": [{"calls": 8}]}}],
           "queries": [{"text": "SELECT ?"}]}  # fmt: skip
    for output in (render.markdown(doc, "abc"), render.to_html(doc, "abc")):
        assert "{'" not in output and "{&#x27;" not in output  # no raw Python structures
        assert "SELECT ?" in output and "Compared" in output and "```sql" not in output


async def test_passport_seals_the_evidence_of_one_change(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    owner, project, pg = demo["owner"], demo["project_url"], demo["pg"]["id"]
    contract = {"name": "status present", "table": "orders", "severity": "high",
                "rule": {"type": "not_null", "columns": ["status"]}}  # fmt: skip
    await owner.post(f"{project}/contracts", json=contract)
    run = await owner.post(f"{project}/contract-runs", json={"connection_id": pg})
    await _run_all(demo["app"], run.json())
    change = "CREATE INDEX orders_total_idx ON orders (total)"
    analysis = (await owner.post(f"{project}/change-analyses",
                                 json={"connection_id": pg, "sql": change})).json()  # fmt: skip
    url = f"{project}/passports"

    # With only an analysis, everything else says it is not available.
    bare = await owner.post(url, json={"analysis_id": analysis["id"]})
    assert bare.status_code == 201, bare.text
    assert {"risk_estimate", "data_contracts", "approval", "benchmarks"} <= set(
        bare.json()["unavailable"]
    )

    await owner.post(f"{project}/risk-assessments", json={"analysis_id": analysis["id"]})
    full = (await owner.post(url, json={"analysis_id": analysis["id"]})).json()
    doc = full["document"]
    assert doc["schema"]["fingerprint"] and doc["database"]["engine"] == "postgresql"
    assert doc["capability_profile"]["declared"]
    assert doc["data_contracts"]["results"][0]["name"] == "status present"
    assert "samples" not in json.dumps(doc["data_contracts"])
    assert full["verdict"] == doc["risk_estimate"]["verdict"] == "inconclusive"
    assert "workload" in full["unavailable"] and full["outcome"] is None

    exported = await owner.get(f"{url}/{full['id']}/export/json")
    assert "attachment" in exported.headers["content-disposition"]
    body = exported.json()
    assert hashlib.sha256(document.canonical(body["document"])).hexdigest() == body["sha256"]
    for secret in ("password", "postgresql+asyncpg://"):
        assert secret not in exported.text.lower()
    assert "# Change passport" in (await owner.get(f"{url}/{full['id']}/export/md")).text
    page = await owner.get(f"{url}/{full['id']}/export/html")
    assert page.text.startswith("<!doctype html>") and full["sha256"] in page.text
    assert page.text.index("<h2>Change</h2>") < page.text.index("<h2>Risk estimate</h2>")
    assert (await owner.get(f"{url}/{full['id']}/export/pdf")).status_code == 422

    approval = {"assessment_id": doc["risk_estimate"]["assessment_id"], "approved": True,
                "override_block": True}  # fmt: skip
    approved = (await owner.post(f"{project}/verifications", json=approval)).json()
    deployed = datetime.now(UTC).isoformat()
    job = await owner.post(f"{project}/connections/{pg}/snapshots", json={})
    await _run_all(demo["app"], job.json())
    runs = f"{project}/verifications/{approved['id']}/runs"
    checked = await owner.post(runs, json={"deployed_at": deployed})
    assert checked.status_code == 200, checked.text
    later = (await owner.post(url, json={"analysis_id": analysis["id"]})).json()
    assert later["outcome"] == "fail"  # the index was never created
    filled = {"approval", "deployment", "post_deployment_verification"}
    assert not filled & set(later["unavailable"])
    assert later["document"]["approval"][0]["approved_by"]
    again = (await owner.get(f"{url}/{full['id']}")).json()
    assert again["sha256"] == full["sha256"] and again["outcome"] is None  # sealed

    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(f"{url}/{full['id']}")).status_code == 200
    assert (await viewer.post(url, json={"analysis_id": analysis["id"]})).status_code == 403
    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (await conn.execute(text("SELECT count(*) FROM change_passports"))).scalar() == 0
        can_update = text("SELECT has_table_privilege('change_passports', 'UPDATE')")
        assert (await conn.execute(can_update)).scalar() is False
