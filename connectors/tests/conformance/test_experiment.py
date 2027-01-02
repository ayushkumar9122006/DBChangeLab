"""Experiments on a disposable clone of a real PostgreSQL, MySQL or MariaDB database."""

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
DROP = {
    "postgresql": "DROP INDEX orders_customer",
    "mysql": "ALTER TABLE orders DROP INDEX orders_customer",
    "mariadb": "ALTER TABLE orders DROP INDEX orders_customer",
}
# The source's index, and the copies that still exist.
LEFT = {
    "postgresql": "SELECT (SELECT count(*) FROM pg_indexes WHERE indexname = 'orders_customer'), "
    "(SELECT count(*) FROM pg_database WHERE datname LIKE 'dbcl!_exp!_%' ESCAPE '!')",
    "mysql": "SELECT (SELECT count(*) FROM information_schema.statistics WHERE "
    "index_name = 'orders_customer' AND table_schema = 'experiments'), (SELECT count(*) "
    "FROM information_schema.schemata WHERE schema_name LIKE 'dbcl!_exp!_%' ESCAPE '!')",
}
LEFT["mariadb"] = LEFT["mysql"]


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
    if target.adapter_id not in LEFT:
        pytest.skip("experiments copy PostgreSQL, MySQL and MariaDB databases only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    query = "SELECT id FROM orders WHERE customer_id = 7"
    result = _run(adapter, config, context, DROP[target.adapter_id], query)
    assert result.cleaned and result.outcome == "slower", result.model_dump()
    # The source keeps its index, and no clone is left behind.
    with adapter.open(config, context=context) as session:
        left = session.query(LEFT[target.adapter_id])  # type: ignore[attr-defined]
    assert left.rows == [[1, 0]]
    failed = _run(
        adapter, config, context, DROP[target.adapter_id].replace("orders_c", "no_c"), query
    )
    assert failed.outcome == "change_failed" and failed.cleaned


def test_powerful_or_unrelated_accounts_are_refused(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id not in LEFT:
        pytest.skip("experiments copy PostgreSQL, MySQL and MariaDB databases only")
    for public, secrets in (target.admin, target.ro):
        config = adapter.parse_config(public, secrets)
        with pytest.raises(ExperimentRefused):
            _run(adapter, config, context, "DROP TABLE t", "SELECT 1")


def test_mysql_copy_is_complete_and_isolated(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id not in ("mysql", "mariadb"):
        pytest.skip("MySQL and MariaDB only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    change = "DELETE FROM orders WHERE id > 10; DELETE FROM notes"
    spec = ExperimentSpec(
        change=change,
        queries=["SELECT id, tax, extra FROM orders", "SELECT id FROM a_big LIMIT 5"],
        iterations=5,
    )
    result, _ = adapter.run_experiment(
        config, context, spec, lambda stage, fraction: None,
        sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", leftovers=[], max_bytes=10**9,
    )  # fmt: skip
    assert [q.before.error for q in result.queries] == [None, None]
    assert [(q.before.rows, q.after.rows if q.after else None) for q in result.queries] == [
        (10000, 10), (5, 0),
    ]  # fmt: skip
    with adapter.open(config, context=context) as session:
        count = session.query("SELECT count(*) FROM orders")  # type: ignore[attr-defined]
    assert count.rows == [[60000]]
    for bad in (
        "DELETE FROM experiments.orders",
        "DELETE FROM orders /*! WHERE 1 */",
        "DELETE FROM orders /*M! WHERE 1 */",
    ):
        with pytest.raises(ExperimentRefused):
            _run(adapter, config, context, bad, "SELECT 1")


def test_made_up_rows_fill_the_copy(
    target: Target, adapter: Adapter, context: AdapterContext
) -> None:
    if target.adapter_id not in LEFT:
        pytest.skip("experiments copy PostgreSQL, MySQL and MariaDB databases only")
    public, _ = target.ro
    config = adapter.parse_config({**public, **SOURCE}, {"password": "exp-test-password"})
    query = "SELECT id FROM orders"

    def grow(table: str, rows: int) -> Any:
        spec = ExperimentSpec(
            change=DROP[target.adapter_id], queries=[query], iterations=5,
            generate=[{"table": table, "rows": rows}],  # type: ignore[list-item]
        )  # fmt: skip
        return adapter.run_experiment(
            config, context, spec, lambda stage, fraction: None,
            sandbox_name=f"dbcl_exp_{uuid.uuid4().hex}", leftovers=[], max_bytes=10**9,
        )[0]  # fmt: skip

    query = "SELECT id FROM orders WHERE customer_id = 7"  # few enough that all are fetched
    plain = _run(adapter, config, context, DROP[target.adapter_id], query)
    grown = grow("orders", 2000)
    assert grown.queries[0].before.rows > plain.queries[0].before.rows, grown
    assert grown.cleaned
    again = _run(adapter, config, context, DROP[target.adapter_id], query)
    assert again.queries[0].before.rows == plain.queries[0].before.rows  # the source did not grow
    with pytest.raises(ExperimentRefused, match="no such table"):
        grow("nowhere", 5)
