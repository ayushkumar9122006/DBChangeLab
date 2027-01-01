"""QuestDB adapter over its PostgreSQL wire protocol.

QuestDB has no read-only session: the account decides. Some of its functions act on the server
(``simulate_crash``) or read its files (``read_parquet``) and are open to every account, so the
guard refuses them by name.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any, NoReturn

import sqlglot
from pydantic import Field

from dbchangelab_connectors.relational.base import SqlSession
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    Condition,
    P,
    S,
    U,
    cap,
)
from dbchangelab_connectors.sdk.common import Host, port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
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
from dbchangelab_connectors.time_series.questdb_discovery import CANONICALIZATION, discover_questdb


class QuestDBConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8812)
    username: str = Field(
        pattern=r"^[^\x00]+$",
        max_length=128,
        title="Username",
        description="Use the read-only user (pg.readonly.user in QuestDB's settings).",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField = Field(title="Password", json_schema_extra=ui("Authentication", 20))
    statement_timeout_s: int = Field(
        30, ge=1, le=3600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "PostgreSQL wire protocol with user name and password."),
    cap(
        "connection.tls",
        U,
        "QuestDB's open-source edition does not encrypt this protocol: the password crosses the "
        "network unencrypted. Connect through a private network or a tunnel.",
    ),
    cap("connection.timeouts", S),
    cap(
        "connection.read_only_session",
        P,
        "QuestDB has no read-only session. Writes are prevented only when the account is "
        "QuestDB's read-only user, and by the adapter.",
        conditions=[
            Condition(
                kind="privilege",
                value="read-only user",
                description="Connect as the user named by pg.readonly.user.",
            )
        ],
    ),
    cap(
        "connection.read_only_guard",
        S,
        "Also refuses functions that act on the server or read its files.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S, "From the server's own settings for the read-only user."),
    cap(
        "query.read",
        P,
        "Standard SQL. QuestDB's own clauses (SAMPLE BY, LATEST ON, ASOF JOIN) are refused, "
        "because the guard cannot parse them.",
    ),
    cap("contracts.execute", U, "QuestDB lacks HAVING and correlated subqueries."),
    cap(
        "metadata.discovery",
        P,
        "Tables with partitioning, retention and deduplication, columns, symbol indexes, views "
        "and materialized views. Live views and permissions of the Enterprise edition are not "
        "read.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S, "Comparable between servers of the same version."),
    cap("schema.diff", S),
    cap("engine.transactions", U, "A table written through its WAL has no rollback across tables."),
    cap("engine.transactional_ddl", U),
)

# Callable by every account, the read-only user included.
_FORBIDDEN_FUNCTIONS = re.compile(
    r"^(simulate|cancel|reload|flush|dump|export|import|touch|sleep)(_|$)"
    r"|parquet|(^|_)files?$|^copy"
)


def refuse_server_functions(sql: str) -> None:
    try:
        tokens = sqlglot.tokenize(sql, read="postgres")
    except sqlglot.errors.TokenError as exc:
        raise ReadOnlyViolation("statement could not be parsed; refusing to run it") from exc
    for token, following in pairwise(tokens):
        name = token.text.lower()
        if following.text == "(" and _FORBIDDEN_FUNCTIONS.search(name):
            raise ReadOnlyViolation(f"the function {name}() is not allowed")


def _raise(exc: Exception) -> NoReturn:
    import psycopg

    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    lower = text.lower()
    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    error: AdapterError
    if "write permission denied" in lower or "access denied" in lower:
        error = PermissionDenied(text, **kw)
    elif "query aborted" in lower:
        error = TimeoutExceeded("statement timeout exceeded", **kw)
    elif "invalid username/password" in lower:
        error = AuthenticationFailed("authentication failed", **kw)
    elif isinstance(exc, psycopg.DataError) and exc.sqlstate is None:
        # The driver's own message quotes the value.
        error = QueryError("a value is outside the range the driver can represent", **kw)
    elif isinstance(exc, psycopg.OperationalError):
        if "timeout expired" in lower:
            error = TimeoutExceeded("connect timeout exceeded", **kw)
        else:
            error = ConnectionFailed(text, **kw)
    else:
        error = QueryError(text, **kw)
    raise error from None


class QuestDBSession(SqlSession):
    dialect = "postgres"
    config: QuestDBConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: QuestDBConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        context.host_policy.check(config.host, config.port)
        self._timeout_ms = min(config.statement_timeout_s, context.max_operation_timeout_s) * 1000
        self._connect()

    def _connect(self) -> None:
        import psycopg

        try:
            self._conn = psycopg.connect(
                host=self.config.host,
                port=self.config.port,
                dbname="qdb",
                user=self.config.username,
                password=self.config.password.get_secret_value(),
                sslmode="disable",
                connect_timeout=self.config.connect_timeout_s,
                options=f"-c statement_timeout={self._timeout_ms}",
                autocommit=True,
            )
        except psycopg.Error as exc:
            _raise(exc)

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        refuse_server_functions(sql)
        return super().query(sql, params, max_rows=max_rows)

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        import psycopg

        rows: list[list[Any]] = []
        try:
            with self._conn.cursor() as cursor:
                for row in cursor.stream(sql, params):
                    if len(rows) == max_rows:
                        # QuestDB 9.4 sends the whole answer even if asked to stop: a new
                        # connection costs less than reading it.
                        columns = [d[0] for d in cursor.description or []]
                        self._conn.close()
                        self._connect()
                        return QueryResult(columns=columns, rows=rows, truncated=True)
                    rows.append(list(row))
                columns = [d[0] for d in cursor.description or []]
        except psycopg.Error as exc:
            _raise(exc)
        return QueryResult(columns=columns, rows=rows, truncated=False)

    def _fetch(self, sql: str) -> list[dict[str, Any]]:
        import psycopg
        from psycopg.rows import dict_row

        try:
            with self._conn.cursor(row_factory=dict_row) as cursor:
                return cursor.execute(sql).fetchall()
        except psycopg.Error as exc:
            _raise(exc)

    def server_info(self) -> ServerInfo:
        build = str(self._run_read("select build()", None, 1).rows[0][0])
        found = re.search(r"QuestDB(?: \w+)? (\d[\w.-]*)", build)
        if not found:
            raise ConfigurationError("This server is not QuestDB.")
        return ServerInfo(
            engine="questdb",
            version=found[1],
            version_tuple=parse_version(found[1]),
            details={"ssl": False},
        )

    def ping(self) -> None:
        self._run_read("select 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        account = self.config.username  # current_user() of 9.4 names the administrator instead
        settings = {
            r["property_path"]: r["value"]
            for r in self._fetch(
                "select property_path, value from (show parameters) where property_path in "
                "('pg.readonly.user', 'pg.readonly.user.enabled', 'pg.security.readonly')"
            )
        }
        writes: bool | None = None
        if "pg.security.readonly" in settings:
            writes = not (
                settings["pg.security.readonly"] == "true"
                or (
                    settings.get("pg.readonly.user.enabled") == "true"
                    and settings.get("pg.readonly.user") == account
                )
            )
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=writes,
                detail={
                    None: "The server does not show its settings for the read-only user.",
                    True: "This is not the server's read-only user: it can change everything.",
                    False: "This is the server's read-only user.",
                }[writes],
                remediation=(
                    "Enable pg.readonly.user.enabled in QuestDB and connect as that user."
                    if writes
                    else None
                ),
            ),
        ]
        return PermissionReport(account=account, can_write=writes, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        return self.adapter.declared_capabilities

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_questdb(self._fetch, builder, monitor)

    def _close(self) -> None:
        self._conn.close()


class QuestDBAdapter(Adapter):
    info = AdapterInfo(
        id="questdb",
        display_name="QuestDB",
        family=DatabaseFamily.TIME_SERIES,
        engine="questdb",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="QuestDB 9.4 and 10.4 over its PostgreSQL wire protocol.",
        documentation_url="https://questdb.com/docs/",
    )
    config_model = QuestDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> QuestDBSession:
        assert isinstance(config, QuestDBConfig)
        session = QuestDBSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
