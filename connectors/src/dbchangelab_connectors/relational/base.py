"""Shared plumbing for DB-API based SQL adapters."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Sequence
from typing import Any

from dbchangelab_connectors.sdk.adapter import QueryResult, Session
from dbchangelab_connectors.sdk.contracts import CheckResult, evaluate_rule
from dbchangelab_connectors.sdk.errors import UnsupportedOperation
from dbchangelab_connectors.sdk.sql_guard import assert_read_only_sql
from dbchangelab_connectors.sdk.workload import PlanReport, WorkloadData

DEFAULT_MAX_ROWS = 1000
HARD_MAX_ROWS = 10000


class SqlSession(Session):
    """A SQL session. ``query`` is the only way to run caller-supplied SQL: it is checked
    by the read-only guard and executed inside a server-enforced read-only transaction."""

    dialect: str

    def query(
        self,
        sql: str,
        params: dict[str, Any] | tuple[Any, ...] | None = None,
        *,
        max_rows: int = DEFAULT_MAX_ROWS,
    ) -> QueryResult:
        assert_read_only_sql(sql, self.dialect)
        max_rows = max(1, min(max_rows, HARD_MAX_ROWS))
        return self._run_read(sql, params, max_rows)

    def check_contract(
        self,
        table: str,
        rule: Any,
        *,
        sample_limit: int = 5,
        identify: Sequence[str] = (),
    ) -> CheckResult:
        return evaluate_rule(self, table, rule, sample_limit=sample_limit, identify=identify)

    def collect_workload(self) -> WorkloadData:
        """Statistics the engine already keeps; reads only."""
        raise UnsupportedOperation("This engine does not provide workload statistics.")

    def explain(self, sql: str) -> PlanReport:
        """The plan of one SELECT, without executing it."""
        raise UnsupportedOperation("This engine does not explain queries.")

    @abstractmethod
    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        """Execute inside the engine's read-only transaction. Bypasses the guard; only for
        adapter-internal SQL and conformance tests of the server-side protection."""


def to_result(cursor: Any, max_rows: int) -> QueryResult:
    columns = [d[0] for d in (cursor.description or [])]
    rows = cursor.fetchmany(max_rows + 1) if cursor.description else []
    truncated = len(rows) > max_rows
    return QueryResult(
        columns=columns, rows=[list(r) for r in rows[:max_rows]], truncated=truncated
    )
