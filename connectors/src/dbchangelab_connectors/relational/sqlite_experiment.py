"""SQLite experiments on a temporary copy of the database file."""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Any

from ..sdk.experiment import (
    MAX_ROWS_FETCHED,
    ExperimentRefused,
    ExperimentResult,
    ExperimentSpec,
    Monitor,
    conduct,
    finish,
    validate,
)
from ..sdk.policy import AdapterContext
from ..sdk.workload import PlanReport, sqlite_plan


def _deny_attach(action: int, *_: Any) -> int:
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class _Sandbox:
    isolation = "temporary copy of the database file"
    engine = "sqlite"
    dialect = "sqlite"
    version = sqlite3.sqlite_version

    def __init__(self, directory: Path, source: Path, timeout_s: float) -> None:
        self._directory, self._timeout_s = directory, timeout_s
        self._path = directory / "copy.db"
        uri = f"file:{urllib.parse.quote(str(source))}?mode=ro"
        original = sqlite3.connect(uri, uri=True)
        try:
            self._conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
            original.backup(self._conn)
        finally:
            original.close()
        self._conn.set_authorizer(_deny_attach)

    def _run(self, sql: str) -> list[Any]:
        from .sqlite import _map_error

        deadline = time.monotonic() + self._timeout_s
        self._conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        try:
            return self._conn.execute(sql).fetchmany(MAX_ROWS_FETCHED)
        except sqlite3.Error as exc:
            raise _map_error(exc) from None
        finally:
            self._conn.set_progress_handler(None, 0)

    def execute(self, statement: str) -> None:
        self._run(statement)

    def run_query(self, sql: str) -> int:
        self._run("PRAGMA query_only = ON")
        try:
            return len(self._run(sql))
        finally:
            self._run("PRAGMA query_only = OFF")

    def explain(self, sql: str) -> PlanReport:
        return sqlite_plan([list(r) for r in self._run(f"EXPLAIN QUERY PLAN {sql}")])

    def size_bytes(self) -> int:
        return self._path.stat().st_size

    def analyze(self) -> None:
        self._run("ANALYZE")

    def destroy(self) -> bool:
        self._conn.close()
        shutil.rmtree(self._directory, ignore_errors=True)
        return not self._directory.exists()


def run(
    config: Any, context: AdapterContext, spec: ExperimentSpec, monitor: Monitor,
    *, max_bytes: int,
) -> ExperimentResult:  # fmt: skip
    statements, queries = validate(spec, "sqlite")
    source = context.filesystem_policy.resolve(config.path)
    if not source.is_file():
        raise ExperimentRefused("database file not found")
    if source.stat().st_size > max_bytes:
        raise ExperimentRefused(f"the database is above the {max_bytes // 2**20} MiB limit")
    monitor("Copying the database", 0.1)
    directory = Path(tempfile.mkdtemp(prefix="dbcl-experiment-"))
    try:
        sandbox = _Sandbox(directory, source, config.statement_timeout_s)
    except sqlite3.Error as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise ExperimentRefused(f"the database could not be copied: {exc}") from None
    return finish(sandbox, lambda: conduct(sandbox, statements, queries, spec.iterations, monitor))
