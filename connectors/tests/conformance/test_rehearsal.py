"""Failure rehearsal on PostgreSQL and MySQL: a lost session and a lock held by another."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.rehearsal import RehearsalContract, RehearsalResult, RehearsalSpec
from tests.conformance.targets import Target

from .test_experiment import LEFT, SOURCE

pytestmark = [pytest.mark.conformance, pytest.mark.proves("failure.injection")]

CHANGE = "ALTER TABLE orders ADD COLUMN note text; CREATE INDEX orders_note ON orders (note)"


def _rehearse(
    target: Target,
    adapter: Adapter,
    context: AdapterContext,
    contracts: list[RehearsalContract] | None = None,
    **fields: Any,
) -> RehearsalResult:
    if target.adapter_id not in LEFT:
        pytest.skip("experiments copy PostgreSQL, MySQL and MariaDB databases only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    change = CHANGE.replace("text", "varchar(50)")  # MySQL needs a length to index it
    spec = RehearsalSpec.model_validate({"change": change, **fields})
    result, _ = adapter.run_rehearsal(
        config, context, spec, contracts or [], lambda stage, progress: None,
        sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", leftovers=[], max_bytes=10**9,
    )  # fmt: skip
    with adapter.open(config, context=context) as session:
        left = session.query(LEFT[target.adapter_id])  # type: ignore[attr-defined]
        columns = session.query(  # type: ignore[attr-defined]
            "SELECT count(*) FROM information_schema.columns WHERE column_name = 'note' "
            "AND table_name = 'orders'"
        )
    assert (
        result.cleaned and left.rows == [[1, 0]] and columns.rows == [[0]]
    )  # source untouched, no clone left
    return result


@pytest.mark.parametrize("transactional", [True, False])
def test_interrupted_change(
    target: Target, adapter: Adapter, context: AdapterContext, transactional: bool
) -> None:
    result = _rehearse(
        target, adapter, context, failure="interruption", transactional=transactional
    )
    failure = result.phases[1]
    if transactional and target.adapter_id == "postgresql":
        assert failure.state == "unchanged" and result.outcome == "recovered", result
    else:
        assert failure.state == "partially_applied", result
        assert any("note" in d for d in failure.differences)
        assert not any("values" in d for d in failure.differences)  # an empty column
        assert result.outcome == "recovery_failed"  # ADD COLUMN cannot run twice


def test_lock_timeout(target: Target, adapter: Adapter, context: AdapterContext) -> None:
    result = _rehearse(target, adapter, context, failure="lock_timeout", lock_table="orders")
    assert "timeout" in (result.phases[1].steps[0].error or "").lower(), result
    assert result.outcome == "recovered"


def test_contracts_read_the_copy(target: Target, adapter: Adapter, context: AdapterContext) -> None:
    schema = "public" if target.adapter_id == "postgresql" else "experiments"
    contract = RehearsalContract(
        name="has a customer", severity="error", table=f"{schema}.orders",
        rule={"type": "not_null", "columns": ["customer_id"]},
    )  # fmt: skip
    change = "ALTER TABLE orders DROP COLUMN customer_id"
    result = _rehearse(
        target, adapter, context, [contract], failure="interruption", change=change,
        transactional=False, recovery="none",
    )  # fmt: skip
    assert result.outcome == "completed_despite_failure", result
    # The column is gone from the copy only, so the check cannot have read the source.
    assert result.phases[1].contracts[0].outcome != "passed", result
