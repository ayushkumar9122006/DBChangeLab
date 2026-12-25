"""DuckDB adapter (the official ``duckdb`` Python package).

DuckDB locks the file: while another process writes it, connecting fails, and while this
adapter holds it open nobody else can write it.

The database file must sit inside a directory allowed by the platform's
FilesystemPolicy. Read-only protection, in layers:
1. the file is opened with ``read_only=True``,
2. file and network access from SQL is switched off (no COPY, ATTACH, read_csv or
   extension loading) and the configuration is locked,
3. the sqlglot read-only guard.
"""

from __future__ import annotations

import os
import threading
from contextlib import suppress
from pathlib import Path
from typing import Any

import duckdb
from pydantic import Field

from dbchangelab_connectors.relational.base import SqlSession, to_result
from dbchangelab_connectors.relational.duckdb_discovery import CANONICALIZATION, discover_duckdb
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, S, U, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
)
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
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


class DuckDBConfig(ConnectionConfig):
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
    cap("connection.basic", S, "Writers and DBChangeLab cannot hold the file at the same time."),
    cap("connection.timeouts", S, "Statements are interrupted at the deadline."),
    cap("connection.read_only_session", S, "Read-only file, no file or network access from SQL."),
    cap("connection.read_only_guard", S),
    cap(
        "server.version",
        S,
        "Reports the DuckDB library version installed in DBChangeLab, which reads the file.",
    ),
    cap("server.health", S),
    cap("permissions.probe", S, "File-system permissions; DuckDB has no accounts."),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "metadata.discovery",
        S,
        "Schemas, enum types, tables, views, sequences, columns, indexes, constraints and "
        "macros of the file.",
    ),
    cap("schema.snapshot", S, "Read in one transaction."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", S),
    cap("connection.tls", U, "Not applicable: DuckDB is an embedded, file-based engine."),
)

# A file cannot be open twice in one process with different settings, so these are fixed.
_SETTINGS: dict[str, Any] = {
    "enable_external_access": False,
    "autoinstall_known_extensions": False,
    "autoload_known_extensions": False,
    "allow_community_extensions": False,
    "memory_limit": "512MB",
    "threads": 2,
    "lock_configuration": True,
}


def _map_error(exc: Exception) -> AdapterError:
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    lower = text.lower()
    if isinstance(exc, duckdb.InterruptException):
        return TimeoutExceeded("statement timeout exceeded", **kw)
    if isinstance(exc, duckdb.PermissionException):
        return ReadOnlyViolation("operation not allowed in a read-only session", **kw)
    if "read-only mode" in lower:
        return ReadOnlyViolation(text, **kw)
    if "lock on file" in lower:
        return ConnectionFailed("another process has the file open for writing", **kw)
    if "not a valid duckdb database" in lower:
        return ConnectionFailed("the file is not a DuckDB database", retryable=False, **kw)
    if isinstance(exc, duckdb.IOException):
        return ConnectionFailed("unable to open the database file", retryable=False, **kw)
    return QueryError(text, **kw)


class DuckDBSession(SqlSession):
    dialect = "duckdb"
    config: DuckDBConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: DuckDBConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        self._path: Path = context.filesystem_policy.resolve(config.path)
        if not self._path.is_file():
            raise ConnectionFailed("database file not found", retryable=False)
        if not os.access(self._path, os.R_OK):
            raise PermissionDenied("the DBChangeLab process cannot read the database file")
        self._timeout_s = min(config.statement_timeout_s, context.max_operation_timeout_s)
        try:
            self._conn = duckdb.connect(str(self._path), read_only=True, config=_SETTINGS)
        except duckdb.Error as exc:
            raise _map_error(exc) from None

    def _execute(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        timer = threading.Timer(self._timeout_s, self._conn.interrupt)
        timer.start()
        try:
            return to_result(self._conn.execute(sql, params), max_rows)
        except duckdb.Error as exc:
            raise _map_error(exc) from None
        finally:
            timer.cancel()

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        return self._execute(sql, params, max_rows)

    def server_info(self) -> ServerInfo:
        return ServerInfo(
            engine="duckdb",
            version=duckdb.__version__,
            version_tuple=parse_version(duckdb.__version__),
            details={"file_size_bytes": self._path.stat().st_size},
        )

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

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        def fetch(sql: str) -> list[dict[str, Any]]:
            result = self._execute(sql, None, 1_000_000)
            return [dict(zip(result.columns, row, strict=True)) for row in result.rows]

        self._conn.execute("BEGIN")
        try:
            return discover_duckdb(fetch, builder, monitor, database=self._path.stem)
        finally:
            with suppress(duckdb.Error):
                self._conn.execute("ROLLBACK")

    def _close(self) -> None:
        self._conn.close()


class DuckDBAdapter(Adapter):
    info = AdapterInfo(
        id="duckdb",
        display_name="DuckDB",
        family=DatabaseFamily.RELATIONAL,
        engine="duckdb",
        driver=DriverInfo(package="duckdb", license="MIT", version=duckdb.__version__),
        query_languages=["sql"],
        description="DuckDB database files in directories allowed by the administrator.",
        documentation_url="https://duckdb.org/docs/",
    )
    config_model = DuckDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> DuckDBSession:
        assert isinstance(config, DuckDBConfig)
        return DuckDBSession(self, config, mode, context)
