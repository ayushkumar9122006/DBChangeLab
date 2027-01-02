"""Data contracts against every real target that runs them: the statements must run on the
engine, read-only, as the least-privileged account."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import TypeAdapter

from dbchangelab_connectors.sdk.adapter import Session
from dbchangelab_connectors.sdk.capabilities import CapabilityLevel
from dbchangelab_connectors.sdk.contracts import Rule
from tests.conformance.targets import SEEDED_ROWS, Target, customers_table

pytestmark = pytest.mark.conformance

RULE: TypeAdapter[Any] = TypeAdapter(Rule)
RULES = [
    {"type": "not_null", "columns": ["id"]},
    {"type": "unique", "columns": ["id"]},
    {"type": "range", "column": "id", "minimum": 1},
    {"type": "allowed_values", "column": "id", "values": [1, 2]},
    {"type": "required_when", "when": {"column": "id", "op": "gt", "value": 0}, "columns": ["id"]},
    {"type": "reference", "columns": ["id"], "ref_table": "{table}", "ref_columns": ["id"]},
    {"type": "compare", "column": "id", "op": "eq", "other": "id"},
    {"type": "metric", "measure": "count_distinct", "column": "id"},
]


@pytest.mark.proves("contracts.execute")
def test_every_rule_type_runs(target: Target, ro_session: Session) -> None:
    check = getattr(ro_session, "check_contract", None)
    declared = ro_session.adapter.declared_capabilities
    if declared.level("contracts.execute") is CapabilityLevel.UNSUPPORTED:
        assert (
            target.adapter_id
            in {"firebird", "questdb", "druid", "pinot", "janusgraph", "h2"} | {"aerospike"}
            or check is None
        )
    if check is None or declared.level("contracts.execute") is CapabilityLevel.UNSUPPORTED:
        pytest.skip("this engine does not execute data contracts")
    table = customers_table(target)
    results = {}
    for spec in RULES:
        named = {k: table if v == "{table}" else v for k, v in spec.items()}
        if target.adapter_id == "mongodb":  # its documents are identified by _id
            named = json.loads(json.dumps(named).replace('"id"', '"_id"'))
        rule = RULE.validate_python(named)
        results[rule.type] = check(table, rule, identify=["id"])
    errors = {k: r.error for k, r in results.items() if r.outcome == "error"}
    assert not errors, errors
    assert results["not_null"].total == SEEDED_ROWS and results["unique"].violations == 0
    assert results["reference"].violations == 0
    assert results["allowed_values"].violations == SEEDED_ROWS - 2
    assert results["metric"].value == str(SEEDED_ROWS)
