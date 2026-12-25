"""Experiments on a disposable clone of a real PostgreSQL database."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.experiment import ExperimentRefused, ExperimentSpec
from dbchangelab_connectors.sdk.policy import AdapterContext
from tests.conformance.targets import Target

pytestmark = pytest.mark.conformance

SOURCE = {"database": "experiments", "username": "dbcl_exp"}


def _run(adapter: Adapter, config: Any, context: AdapterContext, change: str, query: str) -> Any:
    spec = ExperimentSpec(change=change, queries=[query], iterations=5)
    return adapter.run_experiment(
        config, context, spec, lambda stage, fraction: None,
        sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", leftovers=[], max_bytes=10**9,
    )[0]  # fmt: skip


@pytest.mark.proves("experiment.isolation")
def test_clone_change_measure_and_drop(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id != "postgresql":
        pytest.skip("the clone method is PostgreSQL only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    query = "SELECT id FROM orders WHERE customer_id = 7"
    result = _run(adapter, config, context, "DROP INDEX orders_customer", query)
    assert result.cleaned and result.outcome == "slower", result.model_dump()
    # The source keeps its index, and no clone is left behind.
    with adapter.open(config, context=context) as session:
        left = session.query(  # type: ignore[attr-defined]
            "SELECT (SELECT count(*) FROM pg_indexes WHERE indexname = 'orders_customer'), "
            "(SELECT count(*) FROM pg_database WHERE datname LIKE 'dbcl!_exp!_%' ESCAPE '!')"
        )
    assert left.rows == [[1, 0]]
    failed = _run(adapter, config, context, "DROP INDEX missing_index", query)
    assert failed.outcome == "change_failed" and failed.cleaned


def test_powerful_or_unrelated_accounts_are_refused(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id != "postgresql":
        pytest.skip("the clone method is PostgreSQL only")
    for public, secrets in (target.admin, target.ro):
        config = adapter.parse_config(public, secrets)
        with pytest.raises(ExperimentRefused):
            _run(adapter, config, context, "DROP TABLE t", "SELECT 1")
