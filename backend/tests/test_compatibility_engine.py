"""Compatibility engine rules on a small, hand-written schema and usages."""

from __future__ import annotations

from typing import Any

import pytest
from dbchangelab_analysis.migrations import parse_sql_script

from app.changes.schema import Schema
from app.compatibility.engine import AppVersion, Usage, evaluate, plan
from app.graph.resolver import SnapshotObject

pytestmark = pytest.mark.unit


def obj(kind: str, name: str, table: str | None = None, **definition: Any) -> SnapshotObject:
    key = f"{kind}:{table or ''}:{name}"
    parent = f"table::{table}" if table else None
    path = ("db", "public", name) if table is None else ("db", "public", table, name)
    return SnapshotObject("s", "c", "postgresql", key, kind, name, path, parent, "catalog",
                          definition)  # fmt: skip


OBJECTS = [
    obj("table", "orders"),
    obj("column", "id", "orders", data_type="bigint", nullable=False),
    obj("column", "status", "orders", data_type="text", nullable=False),
    obj("column", "total", "orders", data_type="numeric(10,2)", nullable=True),
]


def use(*fields: str, op: str = "read", table: str = "orders", kind: str | None = "endpoint",
        line: int = 1, certainty: str = "exact") -> Usage:  # fmt: skip
    return Usage(table, fields, op, certainty, kind, "handler", "app.py", line)


def run(sql: str, old: list[Usage], new: list[Usage] | None = None, **app: Any) -> dict[str, Any]:
    apps = [AppVersion("api", "old", old, **app)]
    if new is not None:
        apps.append(AppVersion("api", "new", new, **app))
    built = plan(parse_sql_script(sql).operations, lambda: Schema("postgresql", OBJECTS, {}), (16,))
    return evaluate(built, apps)


def cell(result: dict[str, Any], version: str, schema: str) -> str:
    row = next(r for r in result["matrix"] if r["app_version"] == version)
    return str(row["cells"][schema]["status"])


def verdicts(result: dict[str, Any]) -> dict[str, str]:
    return {s["code"]: s["verdict"] for s in result["scenarios"]}


def test_dropping_a_column_needs_the_application_first() -> None:
    result = run("ALTER TABLE orders DROP COLUMN status", [use("status")], [use("id")])
    assert cell(result, "old", "old") == "no_issue_found"
    assert cell(result, "old", "new") == "breaks"
    assert cell(result, "new", "new") == "no_issue_found"
    assert verdicts(result)["migration_first"] == "breaks"
    assert verdicts(result)["application_first"] == "no_issue_found"
    assert result["recommended"] == "application_first"


def test_adding_a_column_needs_the_migration_first() -> None:
    result = run("ALTER TABLE orders ADD COLUMN note text", [use("id")], [use("id", "note")])
    assert cell(result, "new", "old") == "breaks"
    assert result["recommended"] == "migration_first"


def test_a_rename_is_only_safe_with_expand_and_contract() -> None:
    result = run(
        "ALTER TABLE orders RENAME COLUMN status TO state", [use("status")], [use("state")]
    )
    assert verdicts(result) == {
        "migration_first": "breaks",
        "application_first": "breaks",
        "expand_contract": "no_issue_found",
    }
    assert any("renamed to state" in i["message"] for i in result["issues"])
    assert result["sequence"][0].startswith("expand: add orders.state beside status")
    assert result["sequence"][-1] == "contract: drop orders.status"


def test_a_required_column_puts_old_writers_at_risk() -> None:
    result = run(
        "ALTER TABLE orders ADD COLUMN region text NOT NULL",
        [use("status", op="write", kind="job")],
        [use("status", "region", op="write", kind="job")],
    )
    assert cell(result, "old", "new") == "risk"
    assert cell(result, "old", "transitional") == "no_issue_found"
    migration_first = result["scenarios"][0]
    assert migration_first["background_jobs_at_risk"] == ["handler"]
    assert result["recommended"] == "expand_contract"


def test_narrowing_and_uncertain_usage_are_risks_not_breaks() -> None:
    narrowed = run("ALTER TABLE orders ALTER COLUMN total TYPE integer", [use("total")])
    assert cell(narrowed, "old", "new") == "risk"
    unsure = run("ALTER TABLE orders DROP COLUMN status", [use("status", certainty="uncertain")])
    assert cell(unsure, "old", "new") == "risk"
    unnamed = run("ALTER TABLE orders DROP COLUMN status", [use()])
    assert cell(unnamed, "old", "new") == "risk"


def test_missing_versions_and_unread_statements_are_never_safe() -> None:
    no_new = run("ALTER TABLE orders ADD COLUMN note text", [use("id")])
    assert cell(no_new, "new", "new") == "not_evaluated"
    assert no_new["recommended"] is None
    opaque = run("VACUUM FULL orders", [use("id")], [use("id")])
    assert opaque["problems"]
    assert set(verdicts(opaque).values()) == {"unknown"}
    partial = run("ALTER TABLE orders ADD COLUMN n int", [use("id")], [use("id")], complete=False)
    assert partial["recommended"] is None


def test_existing_mismatches_are_not_blamed_on_the_migration() -> None:
    old = [use("legacy"), use("id", table="elsewhere")]
    result = run("ALTER TABLE orders ADD COLUMN note text", old, list(old))
    assert result["issues"] == []
    assert len(result["existing_mismatches"]) == 2


def test_a_qualified_name_from_another_schema_is_not_ambiguous() -> None:
    old = [use("id", table="other.orders")]
    result = run("ALTER TABLE orders DROP COLUMN status", old, list(old))
    assert result["issues"] == []
    assert result["existing_mismatches"] == [
        "api: other.orders is used by the code but not in the snapshot"
    ]
