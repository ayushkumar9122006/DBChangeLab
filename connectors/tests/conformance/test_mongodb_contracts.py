"""Data contracts against a real MongoDB."""

from __future__ import annotations

from typing import Any

import pymongo
import pytest
from pydantic import TypeAdapter

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.contracts import CheckResult, Rule
from dbchangelab_connectors.sdk.policy import AdapterContext
from tests.conformance.targets import Target

pytestmark = pytest.mark.conformance

RULE: TypeAdapter[Any] = TypeAdapter(Rule)
ORDERS = "dbcl_contract_orders"
PEOPLE = "dbcl_contract_people"


@pytest.fixture
def check(target: Target, adapter: Adapter, context: AdapterContext) -> Any:
    if target.adapter_id != "mongodb":
        pytest.skip("MongoDB only")
    public, secrets = target.admin
    writer = pymongo.MongoClient(
        public["host"], public["port"], username=public["username"],
        password=secrets["password"], authSource=public.get("auth_source", "admin"),
        tls=False, directConnection=True,
    )  # fmt: skip
    data = writer[public["database"]]
    for name in (ORDERS, PEOPLE):
        data.drop_collection(name)
    data[PEOPLE].insert_many([{"ref": 1}, {"ref": 2}])
    data[ORDERS].insert_many([
        {"_id": 1, "who": 1, "total": 10, "paid": 10, "state": "new", "email": "a@x.test"},
        {"_id": 2, "who": 2, "total": 20, "paid": 25, "state": "paid", "email": "a@x.test"},
        {"_id": 3, "who": 9, "total": "30", "paid": 1, "state": "odd"},
        {"_id": 4, "total": None, "paid": 0, "state": "paid", "note": {"by": "x"}},
    ])  # fmt: skip
    config = adapter.parse_config(public, secrets)
    with adapter.open(config, context=context) as session:

        def run(rule: dict[str, Any], table: str = ORDERS) -> CheckResult:
            result: CheckResult = session.check_contract(  # type: ignore[attr-defined]
                table, RULE.validate_python(rule), identify=["_id"]
            )
            return result

        yield run
    for name in (ORDERS, PEOPLE):
        data.drop_collection(name)
    writer.close()


def _found(result: CheckResult) -> tuple[str, int | None]:
    assert result.error is None, result
    return result.outcome, result.violations


@pytest.mark.proves("contracts.execute")
def test_rules(check: Any) -> None:
    assert _found(check({"type": "not_null", "columns": ["who", "total"]})) == ("violated", 1)
    assert _found(check({"type": "not_null", "columns": ["state"]})) == ("passed", 0)
    # A string is not inside a number range; a missing value is left to not_null.
    assert _found(check({"type": "range", "column": "total", "minimum": 0})) == ("violated", 1)
    allowed = {"type": "allowed_values", "column": "state", "values": ["new", "paid"]}
    assert _found(check(allowed)) == ("violated", 1)
    repeated = check({"type": "unique", "columns": ["email"]})
    assert _found(repeated) == ("violated", 2) and repeated.samples[0]["n"] == 2
    assert "a@x.test" not in str(repeated.samples)
    reference = check(
        {"type": "reference", "columns": ["who"], "ref_table": PEOPLE, "ref_columns": ["ref"]}
    )
    assert _found(reference) == ("violated", 1) and reference.samples[0]["_id"] == 3
    needed = {"type": "required_when", "columns": ["email"],
              "when": {"column": "state", "op": "eq", "value": "paid"}}  # fmt: skip
    assert _found(check(needed)) == ("violated", 1)
    compare = {"type": "compare", "column": "total", "op": "ge", "other": "paid"}
    assert _found(check(compare)) == ("violated", 1)
    nested = {"type": "not_null", "columns": ["note.by"]}
    assert _found(check(nested)) == ("violated", 3)
    scoped = {"type": "range", "column": "paid", "maximum": 5,
              "where": [{"column": "state", "op": "in", "value": ["new", "odd"]}]}  # fmt: skip
    assert check(scoped).total == 2 and _found(check(scoped)) == ("violated", 1)


@pytest.mark.proves("contracts.execute")
def test_metrics_and_mistakes(check: Any) -> None:
    measured = {
        measure: check({"type": "metric", "measure": measure, "column": "paid"}).value
        for measure in ("count", "count_distinct", "sum", "min", "max")
    }
    assert measured == {"count": "4", "count_distinct": "4", "sum": "36", "min": "0", "max": "25"}
    assert check({"type": "metric", "measure": "count"}).value == "4"
    for rule, table, message in (
        ({"type": "range", "column": "totl", "minimum": 0}, ORDERS, "no document has"),
        ({"type": "unique", "columns": ["$where"]}, ORDERS, "not a field name"),
        ({"type": "not_null", "columns": ["who"]}, "nowhere", "no such collection"),
    ):
        result = check(rule, table)
        assert result.outcome == "error" and message in (result.error or ""), result
