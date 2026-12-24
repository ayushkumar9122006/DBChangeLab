"""Contract rules against a real SQLite database through the SQLite adapter."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from dbchangelab_connectors.relational.sqlite import SQLiteAdapter
from dbchangelab_connectors.sdk.contracts import CheckResult, Rule
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy

RULE: TypeAdapter[Any] = TypeAdapter(Rule)
SETUP = """
CREATE TABLE customers (id integer primary key, email text);
CREATE TABLE orders (id integer primary key, customer_id integer, status text,
                     amount real, completed_at text, created_at text, updated_at text);
INSERT INTO customers VALUES (1, 'a@example.com'), (2, 'a@example.com'), (3, NULL), (4, NULL);
INSERT INTO orders VALUES
 (1, 1, 'completed', 10, '2026-01-02', '2026-01-01', '2026-01-02'),
 (2, 1, 'completed', -5, NULL, '2026-01-03', '2026-01-01'),
 (3, 9, 'pending', 7, NULL, '2026-01-01', '2026-01-01'),
 (4, NULL, NULL, NULL, NULL, NULL, NULL);
"""


@pytest.fixture
def session(tmp_path: Path) -> Iterator[Any]:
    path = tmp_path / "shop.db"
    db = sqlite3.connect(path)
    db.executescript(SETUP)
    db.close()
    context = AdapterContext(
        host_policy=HostPolicy(), filesystem_policy=FilesystemPolicy((str(tmp_path),))
    )
    adapter = SQLiteAdapter()
    with adapter.open(adapter.parse_config({"path": str(path)}, {}), context=context) as s:
        yield s


def check(session: Any, table: str, **rule: Any) -> CheckResult:
    result: CheckResult = session.check_contract(table, RULE.validate_python(rule), identify=["id"])
    return result


@pytest.mark.parametrize(
    ("table", "rule", "violations"),
    [
        ("customers", {"type": "unique", "columns": ["email"]}, 2),
        ("customers", {"type": "not_null", "columns": ["email"]}, 2),
        ("orders", {"type": "range", "column": "amount", "minimum": 0}, 1),
        ("orders", {"type": "allowed_values", "column": "status", "values": ["pending"]}, 2),
        ("orders", {"type": "required_when", "columns": ["completed_at"],
                    "when": {"column": "status", "op": "eq", "value": "completed"}}, 1),
        ("orders", {"type": "reference", "columns": ["customer_id"], "ref_table": "customers",
                    "ref_columns": ["id"]}, 1),
        ("orders", {"type": "compare", "column": "updated_at", "op": "ge",
                    "other": "created_at"}, 1),
        ("orders", {"type": "not_null", "columns": ["amount"],
                    "where": [{"column": "status", "op": "in", "value": ["completed"]}]}, 0),
    ],
)  # fmt: skip
def test_rules_count_violations(
    session: Any, table: str, rule: dict[str, Any], violations: int
) -> None:
    result = check(session, table, **rule)
    assert result.violations == violations, result
    assert result.outcome == ("violated" if violations else "passed")


def test_samples_identify_rows_without_disclosing_text(session: Any) -> None:
    result = check(session, "customers", type="unique", columns=["email"])
    assert result.samples == [{"email": "[redacted]", "n": 2}]
    result = check(session, "orders", type="range", column="amount", minimum=0)
    assert result.samples == [{"id": 2, "amount": -5.0}]
    result = check(session, "orders", type="allowed_values", column="status", values=["x"])
    assert "completed" not in str(result.samples)


def test_metrics_measure_without_judging(session: Any) -> None:
    total = check(session, "orders", type="metric", measure="sum", column="amount")
    assert (total.outcome, total.value, total.total) == ("measured", "12.0", 4)


def test_unknown_names_are_errors_never_passes(session: Any) -> None:
    for table, rule in (
        ("orders", {"type": "not_null", "columns": ["nope"]}),
        ("missing", {"type": "not_null", "columns": ["id"]}),
        ("orders", {"type": "reference", "columns": ["customer_id"], "ref_table": "customers",
                    "ref_columns": ["nope"]}),
    ):  # fmt: skip
        result = check(session, table, **rule)
        assert result.outcome == "error" and result.violations is None, result


def test_values_cannot_change_the_statement(session: Any) -> None:
    result = check(
        session, "orders", type="allowed_values", column="status",
        values=["x') OR 1=1 --"],
    )  # fmt: skip
    assert result.violations == 3
    odd = check(session, 'orders" WHERE 1=0 --', type="not_null", columns=["id"])
    assert odd.outcome == "error"
    with pytest.raises(ValidationError):
        RULE.validate_python({"type": "allowed_values", "column": "s", "values": ["a\\"]})
