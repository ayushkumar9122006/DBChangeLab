"""SQLite adapter (Python standard library ``sqlite3``).

The database file must sit inside a directory allowed by the platform's
FilesystemPolicy. Read-only protection, in layers:
1. the file is opened with ``mode=ro`` (the engine refuses writes),
2. ``PRAGMA query_only = ON``,
3. an authorizer callback that denies everything except reads (including ATTACH,
   which could otherwise open files outside the allowed directories),
4. the sqlglot read-only guard.
"""

from __future__ import annotations

import os
import sqlite3
import time
import urllib.parse
from pathlib import Path
from typing import Any

from pydantic import Field

from dbchangelab_connectors.relational import sqlite_experiment, sqlite_workload
from dbchangelab_connectors.relational.base import SqlSession, to_result
from dbchangelab_connectors.relational.sqlite_discovery import CANONICALIZATION, discover_sqlite
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    UnsupportedOperation,
)
from dbchangelab_connectors.sdk.experiment import ExperimentResult, ExperimentSpec, Monitor
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.rehearsal import (
    RehearsalContract,
    RehearsalResult,
    RehearsalSpec,
)
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    parse_version,
)
from dbchangelab_connectors.sdk.workload import (
    PlanReport,
    WorkloadData,
    check_explainable,
    sqlite_plan,
)


class SQLiteConfig(ConnectionConfig):
    ui_groups = ["Connection", "Advanced"]

    path: str = Field(
        min_length=1,
        max_length=4096,
        title="Database file path",
        description="Absolute path on the DBChangeLab server, inside an allowed directory.",
        json_schema_extra=ui("Connection", 10),
    )
    statement_timeout_s: int = Field(
        30, ge=1, le=600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("contracts.execute", S),
    cap("experiment.isolation", P, "Runs on a temporary copy of the file."),
    cap("failure.injection", P, "Interrupted change and lock timeout, on a copy."),
    cap("plan.explain", S, "SELECT only."),
    cap("index.analysis", P, "Redundant indexes only: SQLite records no usage."),
    cap(
        "change.parse",
        P,
        "Common DDL forms are read statically; other statements are reported as not analysed.",
    ),
    cap("connection.basic", S),
    cap(
        "connection.timeouts",
        S,
        "Busy timeout for locks; statements are interrupted via a "
        "progress handler at the deadline.",
    ),
    cap("connection.read_only_session", S),
    cap("connection.read_only_guard", S),
    cap(
        "server.version",
        S,
        "Reports the SQLite library version linked into DBChangeLab, which is what reads the file.",
    ),
    cap("server.health", S),
    cap(
        "permissions.probe",
        S,
        "Reports file-system permissions of the DBChangeLab process; SQLite has no accounts.",
    ),
    cap("query.read", S),
    cap(
        "metadata.discovery",
        S,
        "Tables (including WITHOUT ROWID, STRICT and virtual tables), views, columns "
        "(including generated columns), indexes, foreign keys and triggers of the main "
        "database. CHECK constraints are captured through the stored CREATE statement. "
        "Needs SQLite 3.37+.",
    ),
    cap("schema.snapshot", S, "Read in one read transaction (consistent)."),
    cap(
        "schema.fingerprint",
        S,
        "CREATE statements are compared as stored (whitespace-normalised), so a "
        "reformatted but equivalent statement changes the fingerprint.",
    ),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", S),
    cap("connection.tls", U, "Not applicable: SQLite is an embedded, file-based engine."),
)

_ALLOWED_ACTIONS = {
    sqlite3.SQLITE_SELECT,
    sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION,
    getattr(sqlite3, "SQLITE_RECURSIVE", 33),
}
# Introspection pragmas whose argument names an object (never changes a setting).
_PRAGMAS_WITH_ARG = {
    "table_info",
    "table_xinfo",
    "index_list",
    "index_info",
    "index_xinfo",
    "foreign_key_list",
}
# Pragmas that only read a value when called without an argument.
_PRAGMAS_READ = {
    "journal_mode",
    "page_size",
    "page_count",
    "freelist_count",
    "user_version",
    "schema_version",
    "encoding",
    "table_list",
    "database_list",
    "collation_list",
    "function_list",
    "compile_options",
    "foreign_keys",
    "application_id",
    "auto_vacuum",
    "query_only",
}
# Functions that must never run, even inside SELECT.
_DENIED_FUNCTIONS = {"load_extension", "readfile", "writefile", "edit", "fts3_tokenizer"}


def _authorizer(
    action: int, arg1: str | None, arg2: str | None, _db: str | None, _trigger: str | None
) -> int:
    if action == sqlite3.SQLITE_PRAGMA:
        name = (arg1 or "").lower()
        if name in _PRAGMAS_WITH_ARG or (name in _PRAGMAS_READ and arg2 is None):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    if action not in _ALLOWED_ACTIONS:
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION and (arg2 or "").lower() in _DENIED_FUNCTIONS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _map_error(exc: Exception) -> AdapterError:
    msg = str(exc)
    kw: dict[str, Any] = {
        "native_class": type(exc).__name__,
        "native_code": getattr(exc, "sqlite_errorname", None),
    }
    lower = msg.lower()
    if "interrupted" in lower:
        return TimeoutExceeded("statement timeout exceeded", **kw)
    if "readonly" in lower or "read-only" in lower or "query_only" in lower:
        return ReadOnlyViolation(msg, **kw)
    if "not authorized" in lower:
        return ReadOnlyViolation("operation not allowed in a read-only session", **kw)
    if "unable to open" in lower:
        return ConnectionFailed("unable to open the database file", retryable=False, **kw)
    if "file is not a database" in lower:
        return ConnectionFailed("the file is not a SQLite database", retryable=False, **kw)
    return QueryError(msg, **kw)


class SQLiteSession(SqlSession):
    dialect = "sqlite"
    config: SQLiteConfig

    def __init__(
        self, adapter: Adapter, config: SQLiteConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        self._path: Path = context.filesystem_policy.resolve(config.path)
        if not self._path.is_file():
            raise ConnectionFailed("database file not found", retryable=False)
        if not os.access(self._path, os.R_OK):
            raise PermissionDenied("the DBChangeLab process cannot read the database file")
        self._timeout_s = min(config.statement_timeout_s, context.max_operation_timeout_s)
        uri = f"file:{urllib.parse.quote(str(self._path))}?mode=ro"
        try:
            self._conn = sqlite3.connect(
                uri,
                uri=True,
                timeout=config.connect_timeout_s,
                isolation_level=None,
                check_same_thread=False,
            )
            self._conn.execute("PRAGMA query_only = ON")
            self._conn.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            self._conn.set_authorizer(_authorizer)
        except sqlite3.Error as exc:
            raise _map_error(exc) from None

    def collect_workload(self) -> WorkloadData:
        return sqlite_workload.collect(self)

    def explain(self, sql: str) -> PlanReport:
        statement = check_explainable(sql, "sqlite")
        result = self._run_read(f"EXPLAIN QUERY PLAN {statement}", None, 2000)
        return sqlite_plan(result.rows)

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        deadline = time.monotonic() + self._timeout_s
        self._conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
        try:
            cur = self._conn.execute(sql, params or ())
            return to_result(cur, max_rows)
        except sqlite3.Error as exc:
            raise _map_error(exc) from None
        finally:
            self._conn.set_progress_handler(None, 0)

    def server_info(self) -> ServerInfo:
        size = self._path.stat().st_size
        journal = self._pragma("journal_mode")
        return ServerInfo(
            engine="sqlite",
            version=sqlite3.sqlite_version,
            version_tuple=parse_version(sqlite3.sqlite_version),
            details={
                "file_size_bytes": size,
                "journal_mode": journal,
                "page_size": self._pragma("page_size"),
            },
        )

    def _pragma(self, name: str) -> Any:
        # PRAGMA is denied by the authorizer; read pragmas through their table-valued form.
        # ``name`` is always a literal from this module, never user input.
        return self._run_read(f"SELECT * FROM pragma_{name}", None, 1).rows[0][0]  # noqa: S608

    def ping(self) -> None:
        self._run_read("SELECT 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        writable = os.access(self._path, os.W_OK)
        checks = [
            PermissionCheck(
                name="file_readable",
                granted=True,
                detail="The DBChangeLab process can read the file.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="file_writable",
                granted=writable,
                detail=(
                    "The DBChangeLab process could write to the file (it is opened "
                    "read-only regardless)."
                    if writable
                    else "The file is not writable by the DBChangeLab process."
                ),
                remediation="Make the file read-only for the DBChangeLab process."
                if writable
                else None,
            ),
        ]
        return PermissionReport(account=None, can_write=writable, checks=checks)

    canonicalization_rules = CANONICALIZATION

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        if sqlite3.sqlite_version_info < (3, 37, 0):
            raise UnsupportedOperation("metadata discovery needs SQLite 3.37 or newer")

        def fetch(sql: str, params: tuple[Any, ...] | None) -> list[dict[str, Any]]:
            deadline = time.monotonic() + self._timeout_s
            self._conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 10000)
            try:
                cur = self._conn.execute(sql, params or ())
                names = [d[0] for d in cur.description or []]
                return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]
            except sqlite3.Error as exc:
                raise _map_error(exc) from None
            finally:
                self._conn.set_progress_handler(None, 0)

        # One read transaction for a consistent view. BEGIN/COMMIT are refused by the
        # authorizer for callers; the connection stays mode=ro and query_only.
        self._conn.set_authorizer(None)
        self._conn.execute("BEGIN")
        self._conn.set_authorizer(_authorizer)
        try:
            return discover_sqlite(fetch, builder, monitor, file_size=self._path.stat().st_size)
        finally:
            self._conn.set_authorizer(None)
            self._conn.execute("COMMIT")
            self._conn.set_authorizer(_authorizer)

    def _close(self) -> None:
        self._conn.close()


class SQLiteAdapter(Adapter):
    info = AdapterInfo(
        id="sqlite",
        display_name="SQLite",
        family=DatabaseFamily.RELATIONAL,
        engine="sqlite",
        driver=DriverInfo(
            package="sqlite3 (Python standard library)",
            license="PSF-2.0",
            version=sqlite3.sqlite_version,
        ),
        query_languages=["sql"],
        description="SQLite database files in directories allowed by the administrator.",
        documentation_url="https://www.sqlite.org/docs.html",
    )
    config_model = SQLiteConfig
    declared_capabilities = _CAPS

    def run_rehearsal(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: RehearsalSpec,
        contracts: list[RehearsalContract],
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[RehearsalResult, list[str]]:
        result = sqlite_experiment.rehearse(
            config, context, spec, contracts, monitor, max_bytes=max_bytes
        )
        return result, []

    def run_experiment(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: ExperimentSpec,
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[ExperimentResult, list[str]]:
        # A temporary directory is removed with the copy, so there are no leftovers to drop.
        result = sqlite_experiment.run(config, context, spec, monitor, max_bytes=max_bytes)
        return result, []

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> SQLiteSession:
        assert isinstance(config, SQLiteConfig)
        return SQLiteSession(self, config, mode, context)
