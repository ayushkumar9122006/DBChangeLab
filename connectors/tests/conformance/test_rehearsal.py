"""Failure rehearsal on PostgreSQL: a terminated session and a lock held by another one."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.rehearsal import RehearsalResult, RehearsalSpec
from tests.conformance.targets import Target

from .test_experiment import SOURCE

pytestmark = [pytest.mark.conformance, pytest.mark.proves("failure.injection")]

CHANGE = "ALTER TABLE orders ADD COLUMN note text; CREATE INDEX orders_note ON orders (note)"


def _rehearse(
    target: Target, adapter: Adapter, context: AdapterContext, **fields: Any
) -> RehearsalResult:
    if target.adapter_id != "postgresql":
        pytest.skip("the clone method is PostgreSQL only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    spec = RehearsalSpec.model_validate({"change": CHANGE, **fields})
    result, _ = adapter.run_rehearsal(
        config, context, spec, [], lambda stage, progress: None,
        sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", leftovers=[], max_bytes=10**9,
    )  # fmt: skip
    with adapter.open(config, context=context) as session:
        left = session.query(  # type: ignore[attr-defined]
            "SELECT (SELECT count(*) FROM information_schema.columns WHERE column_name = 'note' "
            "AND table_name = 'orders'), "
            "(SELECT count(*) FROM pg_database WHERE datname LIKE 'dbcl!_exp!_%' ESCAPE '!')"
        )
    assert result.cleaned and left.rows == [[0, 0]]  # source untouched, no clone left
    return result


@pytest.mark.parametrize("transactional", [True, False])
def test_interrupted_change(
    target: Target, adapter: Adapter, context: AdapterContext, transactional: bool
) -> None:
    result = _rehearse(
        target, adapter, context, failure="interruption", transactional=transactional
    )
    failure = result.phases[1]
    if transactional:
        assert failure.state == "unchanged" and result.outcome == "recovered", result
    else:
        assert failure.state == "partially_applied", result
        assert any("orders.note" in d for d in failure.differences)
        assert not any("values" in d for d in failure.differences)  # an empty column
        assert result.outcome == "recovery_failed"  # ADD COLUMN cannot run twice


def test_lock_timeout(target: Target, adapter: Adapter, context: AdapterContext) -> None:
    result = _rehearse(target, adapter, context, failure="lock_timeout", lock_table="public.orders")
    assert "lock timeout" in (result.phases[1].steps[0].error or ""), result
    assert result.outcome == "recovered"
