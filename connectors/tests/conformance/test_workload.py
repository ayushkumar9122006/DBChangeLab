"""Workload statistics and plans from every real SQL target, as the least-privileged
account."""

from __future__ import annotations

from typing import Any

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter, Session
from dbchangelab_connectors.sdk.capabilities import CapabilityLevel
from tests.conformance.targets import Target

pytestmark = pytest.mark.conformance


def _sql(session: Session, name: str) -> Any:
    if not hasattr(session, name):
        pytest.skip("this engine has no SQL workload support")
    return getattr(session, name)


@pytest.mark.proves("plan.explain")
def test_explain_does_not_execute(target: Target, adapter: Adapter, ro_session: Session) -> None:
    if adapter.declared_capabilities.level("plan.explain") is CapabilityLevel.UNSUPPORTED:
        pytest.skip("this adapter does not explain queries")
    explain = _sql(ro_session, "explain")
    table = "app.customers" if target.adapter_id == "postgresql" else "customers"
    plan = explain(f"SELECT email FROM {table} WHERE id = 3")  # noqa: S608
    assert plan.nodes and plan.analyzed is False
    assert any(n.relation == "customers" for n in plan.nodes), plan


@pytest.mark.proves("workload.capture", "index.analysis")
def test_statistics_and_indexes(target: Target, adapter: Adapter, ro_session: Session) -> None:
    if adapter.declared_capabilities.level("workload.capture") is CapabilityLevel.UNSUPPORTED:
        pytest.skip("this adapter does not capture workload")
    collect = _sql(ro_session, "collect_workload")
    table = "app.customers" if target.adapter_id == "postgresql" else "customers"
    for i in range(3):
        ro_session.query(  # type: ignore[attr-defined]
            f"SELECT id FROM {table} WHERE email = 'wlmarker{i}@example.test'"  # noqa: S608
        )
    data = collect()
    # SQLite's integer primary key is the rowid: it has no index of its own.
    primary = target.adapter_id != "sqlite"
    assert any("customers" in i.table and (i.primary or not primary) for i in data.indexes), (
        data.indexes
    )
    assert any("customers" in t.table for t in data.tables)
    assert "wlmarker" not in data.model_dump_json()
    if target.adapter_id == "sqlite":
        assert not data.queries and data.limitations
        return
    found = [q for q in data.queries if "email" in q.text and q.kind == "select"]
    assert found and sum(q.calls for q in found) >= 3, (data.queries, data.limitations)
