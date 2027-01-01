"""Trino adapter over its HTTP statement protocol, with the standard library's client.

Trino queries other systems through catalogs; one connection inspects one catalog. Every
statement runs in its own ``READ ONLY`` transaction, in which Trino itself refuses writes.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from pydantic import Field
from sqlglot import exp, parse_one

from dbchangelab_connectors.analytical.trino_discovery import CANONICALIZATION, discover_trino
from dbchangelab_connectors.relational.base import SqlSession
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.common import (
    Host,
    Pem,
    TlsMode,
    pem_field,
    port_field,
    tls_mode_field,
)
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConfigurationError,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
)
from dbchangelab_connectors.sdk.http import HttpSession, basic_auth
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

# A header value: no spaces, separators or control characters.
_NAME = r"^[A-Za-z0-9_$.-]+$"
PROBED_TABLES = 20


class TrinoConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8443)
    catalog: str = Field(
        pattern=_NAME, max_length=128, title="Catalog", json_schema_extra=ui("Connection", 30)
    )
    default_schema: str | None = Field(
        None,
        pattern=_NAME,
        max_length=128,
        title="Default schema",
        description="Used for table names without a schema. Discovery reads every schema.",
        json_schema_extra=ui("Connection", 40),
    )
    username: str = Field(
        pattern=r"^[\x21-\x7e]+$",
        max_length=128,
        title="Username",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "One catalog. Password authentication or none; no OAuth or JWT."),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S, "query_max_run_time and the client read timeout."),
    cap("connection.read_only_session", S, "Each statement runs in a READ ONLY transaction."),
    cap("connection.read_only_guard", S, "Also refuses functions that pass text to a source."),
    cap("server.version", S),
    cap("server.health", S),
    cap(
        "permissions.probe",
        P,
        "Trino does not list the rights of an account. Whether it may create a table and write "
        f"to the first {PROBED_TABLES} tables is asked with EXPLAIN (TYPE VALIDATE), which "
        "executes nothing.",
    ),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "metadata.discovery",
        P,
        "Schemas, tables, views, materialized views, columns, comments and, for table "
        "owners, table properties, as the catalog's connector reports them. "
        "Trino knows no keys or indexes.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S, "Comparable between servers of the same version."),
    cap("schema.diff", S),
    cap("engine.transactions", U, "Depends on each catalog; not used."),
    cap("engine.transactional_ddl", U),
)

_ERRORS: dict[str, type[AdapterError]] = {
    "READ_ONLY_VIOLATION": ReadOnlyViolation,
    "PERMISSION_DENIED": PermissionDenied,
    "EXCEEDED_TIME_LIMIT": TimeoutExceeded,
    "CATALOG_NOT_FOUND": ConfigurationError,
}


class TrinoSession(HttpSession, SqlSession):
    dialect = "trino"
    product = "Trino"
    header = "X-Trino"
    # system.metadata.table_comments and materialized_views exist
    extended_metadata = True
    config: TrinoConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        config = self.config
        if config.password is not None and config.tls_mode is TlsMode.DISABLE:
            raise ConfigurationError(f"{self.product} accepts passwords over TLS only.")
        headers = {
            f"{self.header}-User": config.username,
            f"{self.header}-Source": self.context.application_name,
            f"{self.header}-Catalog": config.catalog,
            f"{self.header}-Session": f"query_max_run_time={self._timeout}s",
            f"{self.header}-Transaction-Id": "NONE",
        }
        if config.default_schema:
            headers[f"{self.header}-Schema"] = config.default_schema
        if config.password is not None:
            headers |= basic_auth(config.username, config.password)
        return headers

    def _error_message(self, data: Any) -> str:
        return data[:500] if isinstance(data, str) else ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        if status == 400 and not data and self._encrypted:  # Jetty's host name check
            return ConfigurationError(
                f"{self.product} refused the request (HTTP 400). It does that for a host name "
                "that its certificate does not contain: connect by a name in the certificate.",
                native_code="400",
            )
        return super()._status_error(status, data)

    def _statement(
        self, sql: str, max_rows: int, transaction: str = "NONE"
    ) -> tuple[QueryResult, str | None]:
        headers = {f"{self.header}-Transaction-Id": transaction, "Content-Type": "text/plain"}
        started: str | None = None
        columns: list[str] = []
        rows: list[list[Any]] = []
        answer = self._send("POST", "/v1/statement", sql, headers)
        while True:
            started = self._answer_headers.get(f"{self.header}-Started-Transaction-Id") or started
            if error := answer.get("error"):
                name = str(error.get("errorName"))
                raise _ERRORS.get(name, QueryError)(
                    str(error.get("message")), native_code=name, native_class=f"{self.product}Error"
                )
            columns = columns or [c["name"] for c in answer.get("columns") or []]
            rows += answer.get("data") or []
            if not (following := answer.get("nextUri")):
                break
            # Only path and query are used: the server cannot send the session to another host.
            parts = urlsplit(following)
            path = parts.path + (f"?{parts.query}" if parts.query else "")  # Presto's token
            if len(rows) > max_rows:
                self._send("DELETE", path, None, headers)
                break
            answer = self._send("GET", path, None, headers)
        result = QueryResult(columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows)
        return result, started

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        if params:
            raise QueryError(f"Parameters are not supported for {self.product}.")
        transaction = self._statement("START TRANSACTION READ ONLY", 0)[1]
        if transaction is None:
            raise QueryError(f"{self.product} did not start a read-only transaction.")
        try:
            return self._statement(sql, max_rows, transaction)[0]
        finally:
            if self._http.sock is not None:  # after a broken connection Trino ends it itself
                self._statement("ROLLBACK", 0, transaction)

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        refuse_table_functions(sql, self.dialect)
        return super().query(sql, params, max_rows=max_rows)

    def _fetch(self, sql: str) -> list[dict[str, Any]]:
        result = self._run_read(sql, None, 200_000)
        if result.truncated:
            raise QueryError("the catalog has more objects than the adapter reads")
        return [dict(zip(result.columns, row, strict=True)) for row in result.rows]

    def server_info(self) -> ServerInfo:
        data = self._send("GET", "/v1/info")
        if not isinstance(data, dict) or "nodeVersion" not in data:
            raise ConfigurationError(f"This server is not {self.product}.")
        version = str(data["nodeVersion"]["version"])
        return ServerInfo(
            engine=self.product.lower(),
            version=version,
            version_tuple=parse_version(version),
            details={"environment": data.get("environment"), "ssl": self._encrypted},
        )

    def ping(self) -> None:
        catalog = self.config.catalog.replace("'", "''")
        found = self._run_read(
            f"SELECT 1 FROM system.metadata.catalogs WHERE catalog_name = '{catalog}'",  # noqa: S608
            None,
            1,
        )
        if not found.rows:
            raise ConfigurationError("The catalog does not exist, or the account may not see it.")

    def _may(self, statement: str) -> bool:
        """Whether the statement passes Trino's access checks. It is analysed, never run."""
        try:
            self._statement(f"EXPLAIN (TYPE VALIDATE) {statement}", 1)
        except PermissionDenied:
            return False
        except QueryError:
            return True  # refused later, by the catalog's connector: the rights are there
        return True

    def check_permissions(self) -> PermissionReport:
        account = str(self._run_read("SELECT current_user", None, 1).rows[0][0])
        catalog = _quoted(self.config.catalog)
        rows = self._run_read(
            f"SELECT table_schema, table_name FROM {catalog}.information_schema.tables "  # noqa: S608
            "WHERE table_type = 'BASE TABLE' AND table_schema <> 'information_schema' "
            f"ORDER BY 1, 2 LIMIT {PROBED_TABLES + 1}",
            None,
            PROBED_TABLES,
        )
        tables = [f"{catalog}.{_quoted(s)}.{_quoted(t)}" for s, t in rows.rows]
        writes = [
            t
            for t in tables
            if self._may(f"INSERT INTO {t} SELECT * FROM {t} WHERE false")  # noqa: S608
            or self._may(f"DELETE FROM {t} WHERE false")  # noqa: S608
        ]
        schemas = {s for s, _ in rows.rows} | (
            {self.config.default_schema} if self.config.default_schema else set()
        )
        creates = [
            s
            for s in sorted(schemas)
            if self._may(f"CREATE TABLE {catalog}.{_quoted(s)}.dbchangelab_probe AS SELECT 1 AS a")
        ]
        complete = bool(tables) and not rows.truncated
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="table_write_privileges",
                granted=bool(writes),
                detail=f"Can write {len(writes)} of the {len(tables)} table(s) asked about.",
                remediation="Allow this account only SELECT." if writes else None,
            ),
            PermissionCheck(
                name="create_table",
                granted=bool(creates),
                detail=(
                    f"Can create tables in: {', '.join(creates)}."
                    if creates
                    else "Cannot create tables in the schemas asked about."
                ),
                remediation="Give this account read-only catalog access." if creates else None,
            ),
        ]
        can_write = True if writes or creates else (False if complete else None)
        return PermissionReport(account=account, can_write=can_write, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_trino(
            self._fetch,
            builder,
            monitor,
            self.config.catalog,
            product=self.product,
            extended=self.extended_metadata,
        )


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def refuse_table_functions(sql: str, dialect: str = "trino") -> None:
    """``TABLE(catalog.system.query(...))`` hands its text to the source system, where the
    guard cannot see what it does."""
    try:
        tree = parse_one(sql, read=dialect)
    except Exception as exc:
        raise ReadOnlyViolation("statement could not be parsed; refusing to run it") from exc
    for table in tree.find_all(exp.Table):
        if isinstance(table.this, exp.Func):
            raise ReadOnlyViolation("table functions are not allowed")


class TrinoAdapter(Adapter):
    info = AdapterInfo(
        id="trino",
        display_name="Trino",
        family=DatabaseFamily.ANALYTICAL,
        engine="trino",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["sql"],
        description="Trino 476 over its HTTP API.",
        documentation_url="https://trino.io/docs/current/",
    )
    config_model = TrinoConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> TrinoSession:
        assert isinstance(config, TrinoConfig)
        session = TrinoSession(self, config, mode, context)
        try:
            session.ping()
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
