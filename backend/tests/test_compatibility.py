"""Compatibility reports end to end: real scans of the demo application and a real
PostgreSQL snapshot."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from tests.test_connections import _member
from tests.test_graph import _run_all, demo, demo_databases_ready  # noqa: F401  (fixtures)
from tests.test_source import fake, src  # noqa: F401  (pytest fixtures)

DROP = "ALTER TABLE orders DROP COLUMN status;"


def _url(d: dict[str, Any]) -> str:
    return f"{d['project_url']}/compatibility-reports"


async def _report(d: dict[str, Any], **body: Any) -> dict[str, Any]:
    body.setdefault("connection_id", d["pg"]["id"])
    resp = await d["owner"].post(_url(d), json=body)
    assert resp.status_code == 201, resp.text
    result: dict[str, Any] = resp.json()
    return result


def _cells(report: dict[str, Any], version: str) -> dict[str, str]:
    row = next(r for r in report["matrix"] if r["app_version"] == version)
    return {k: v["status"] for k, v in row["cells"].items()}


async def test_report_compares_scans_with_schema_versions(demo: dict[str, Any]) -> None:  # noqa: F811
    first = await _report(demo, sql=DROP)
    assert first["applications"][0]["new"] is None
    assert _cells(first, "old")["new"] == "breaks"
    assert _cells(first, "new")["new"] == "not_evaluated" and first["recommended"] is None
    issue = next(i for i in first["issues"] if i["code"] == "missing_column")
    assert issue["column"] == "status" and "/acme/shop/blob/" in issue["url"]
    assert first["sequence"] == ["contract: drop column orders.status"]

    # A second scan stands for the new application version.
    resp = await demo["owner"].post(f"{demo['repos']}/{demo['repo']['id']}/scans", json=None)
    await _run_all(demo["app"], resp.json())
    scans = (await demo["owner"].get(f"{demo['repos']}/{demo['repo']['id']}/scans")).json()["items"]
    assert len(scans) == 2
    second = await _report(
        demo, sql="ALTER TABLE orders ADD COLUMN note text;",
        applications=[{"repository_id": demo["repo"]["id"], "old_scan_id": scans[1]["id"],
                       "new_scan_id": scans[0]["id"]}],
    )  # fmt: skip
    assert _cells(second, "new") == {
        "old": "no_issue_found", "transitional": "no_issue_found", "new": "no_issue_found",
    }, second["issues"]  # fmt: skip
    assert second["recommended"] == "migration_first"
    listed = (await demo["owner"].get(_url(demo))).json()["items"]
    assert [r["id"] for r in listed] == [second["id"], first["id"]]
    again = await demo["owner"].get(f"{_url(demo)}/{first['id']}")
    assert again.json()["matrix"] == first["matrix"]


async def test_permissions_isolation_and_deletion_with_inputs(
    demo: dict[str, Any],  # noqa: F811
    owner_engine: AsyncEngine,
    make_user: Any,
) -> None:
    report = await _report(demo, sql=DROP)
    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(_url(demo))).status_code == 200
    body = {"connection_id": demo["pg"]["id"], "sql": DROP}
    assert (await viewer.post(_url(demo), json=body)).status_code == 403
    redis = {**body, "connection_id": demo["redis"]["id"]}
    wrong = await demo["owner"].post(_url(demo), json=redis)
    assert wrong.status_code == 422 and "not available for redis" in wrong.text
    unknown = {"repository_id": demo["repo"]["id"], "old_scan_id": report["id"]}
    missing = await demo["owner"].post(_url(demo), json={**body, "applications": [unknown]})
    assert missing.status_code == 404

    async with owner_engine.connect() as conn:
        await conn.execute(text("SET ROLE dbchangelab_app"))
        assert (
            await conn.execute(text("SELECT count(*) FROM compatibility_reports"))
        ).scalar() == 0

    # Removing the repository removes its scans, and with them every report built from them.
    removed = await demo["owner"].delete(f"{demo['repos']}/{demo['repo']['id']}")
    assert removed.status_code == 204, removed.text
    assert (await demo["owner"].get(f"{_url(demo)}/{report['id']}")).status_code == 404
