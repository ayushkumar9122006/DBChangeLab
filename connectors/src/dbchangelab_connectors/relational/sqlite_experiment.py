"""SQLite experiments on a temporary copy of the database file."""

from __future__ import annotations

import re
import shutil
import sqlite3
import tempfile
import time
import urllib.parse
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Any

from ..sdk import rehearsal
from ..sdk.adapter import QueryResult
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
from ..sdk.generate import Column, quote
from ..sdk.policy import AdapterContext
from ..sdk.rehearsal import RehearsalContract, RehearsalResult, RehearsalSpec, State
from ..sdk.workload import PlanReport, sqlite_plan
from .base import to_result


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
        copy = sqlite3.connect(self._path)
        try:
            original.backup(copy)
        finally:
            copy.close()
            original.close()
        self._open()

    def _open(self) -> None:
        self._conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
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

    def query(self, sql: str, *, max_rows: int = MAX_ROWS_FETCHED) -> QueryResult:
        self._run("PRAGMA query_only = ON")
        try:
            from .sqlite import _map_error

            try:
                cur = self._conn.execute(sql)
                return to_result(cur, max_rows)
            except sqlite3.Error as exc:
                raise _map_error(exc) from None
        finally:
            self._run("PRAGMA query_only = OFF")

    def scalar(self, sql: str) -> Any:
        return self._run(sql)[0][0]

    def columns(self, table: str) -> tuple[str, list[Column]]:
        schema, _, leaf = table.rpartition(".")
        if schema not in ("", "main"):
            return "", []
        name = quote(leaf, "sqlite")
        found = self._run(f"PRAGMA table_xinfo({name})")
        keys: set[str] = set()
        for _, index, unique, *_ in self._run(f"PRAGMA index_list({name})"):
            if unique:
                listed = self._run(f"PRAGMA index_info({quote(str(index), 'sqlite')})")
                keys |= {str(r[2]) for r in listed}
        keys |= {str(r[1]) for r in found if r[5]}
        foreign = self._run(f"PRAGMA foreign_key_list({name})")
        points = {
            str(r[3]): (quote(str(r[2]), "sqlite"), quote(str(r[4] or "rowid"), "sqlite"))
            for r in foreign
            if sum(1 for other in foreign if other[0] == r[0]) == 1
        }
        rowid = [str(r[1]) for r in found if r[5]]
        columns = []
        for _, column, declared, notnull, default, key, hidden in found:
            kind = str(declared).lower()
            length = re.search(r"char\w*\s*\((\d+)\)", kind)
            alone = rowid == [column] and kind == "integer"  # numbered by SQLite itself
            columns.append(
                Column(
                    name=str(column), type=kind, nullable=not notnull and not key,
                    automatic=default is not None or bool(hidden) or alone,
                    unique=column in keys, max_length=int(length[1]) if length else None,
                    references=points.get(column),
                )
            )  # fmt: skip
        return name, columns

    def begin(self) -> None:
        self._run("BEGIN")

    def commit(self) -> None:
        self._run("COMMIT")

    def rollback(self) -> None:
        self._run("ROLLBACK")

    def set_lock_timeout(self, milliseconds: int) -> None:
        self._run(f"PRAGMA busy_timeout = {int(milliseconds)}")

    def interrupt(self) -> None:
        # Closing without commit is what a crashed process leaves behind.
        self._conn.close()
        self._open()

    def block(self, table: str | None) -> Callable[[], None]:
        other = sqlite3.connect(self._path, isolation_level=None)
        other.execute("BEGIN IMMEDIATE")  # SQLite locks the whole database
        release: Callable[[], None] = other.close
        return release

    def state(self) -> State:
        lines: list[str] = []
        data: dict[str, tuple[int, str]] = {}
        objects = self._run(
            "SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite!_%' ESCAPE '!'"
        )
        for kind, name, sql in objects:
            if kind != "table":
                lines.append(f"{kind} {name}: {sql}")
                continue
            quoted = '"' + str(name).replace('"', '""') + '"'
            lines.append(f"table {name}")
            for _, column, type_, notnull, default, key in self._run(
                f"PRAGMA table_info({quoted})"
            ):
                lines.append(
                    f"column {name}.{column} {type_} notnull={notnull} default={default} pk={key}"
                )
            cursor = self._conn.execute(f"SELECT * FROM {quoted}")  # noqa: S608
            names = [d[0] for d in cursor.description]
            rows = total = 0
            for row in cursor:
                # Nulls are left out, so that adding an empty column changes no row.
                values = zip(names, row, strict=True)
                text = repr(sorted((k, v) for k, v in values if v is not None))
                total = (total + int.from_bytes(sha256(text.encode()).digest()[:8])) % 2**64
                rows += 1
            data[str(name)] = (rows, str(total))
        return State(schema_lines=sorted(lines), data=data)

    def destroy(self) -> bool:
        self._conn.close()
        shutil.rmtree(self._directory, ignore_errors=True)
        return not self._directory.exists()


def _check_source(config: Any, context: AdapterContext, max_bytes: int) -> Path:
    source = context.filesystem_policy.resolve(config.path)
    if not source.is_file():
        raise ExperimentRefused("database file not found")
    if source.stat().st_size > max_bytes:
        raise ExperimentRefused(f"the database is above the {max_bytes // 2**20} MiB limit")
    return source


def _copy(source: Path, timeout_s: float) -> _Sandbox:
    directory = Path(tempfile.mkdtemp(prefix="dbcl-experiment-"))
    try:
        return _Sandbox(directory, source, timeout_s)
    except sqlite3.Error as exc:
        shutil.rmtree(directory, ignore_errors=True)
        raise ExperimentRefused(f"the database could not be copied: {exc}") from None


def run(
    config: Any, context: AdapterContext, spec: ExperimentSpec, monitor: Monitor,
    *, max_bytes: int,
) -> ExperimentResult:  # fmt: skip
    statements, queries = validate(spec, "sqlite")
    source = _check_source(config, context, max_bytes)
    monitor("Copying the database", 0.1)
    sandbox = _copy(source, config.statement_timeout_s)
    return finish(
        sandbox,
        lambda: conduct(sandbox, statements, queries, spec.iterations, monitor, spec.generate),
    )


def rehearse(
    config: Any, context: AdapterContext, spec: RehearsalSpec,
    contracts: list[RehearsalContract], monitor: Monitor, *, max_bytes: int,
) -> RehearsalResult:  # fmt: skip
    statements, recovery = rehearsal.validate(spec, "sqlite")
    source = _check_source(config, context, max_bytes)
    return rehearsal.conduct(
        lambda: _copy(source, config.statement_timeout_s), spec, statements, recovery,
        contracts, monitor,
    )  # fmt: skip
