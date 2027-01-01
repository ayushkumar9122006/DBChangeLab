"""H2 adapter over the PostgreSQL protocol of its server (``Server -pg``).

H2 has no read-only session: the account's rights decide. Functions that read or write files or
link other databases need an administrator, and the guard refuses them by name all the same.
H2's PostgreSQL server does not encrypt.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any, NoReturn

import sqlglot
from pydantic import Field

from dbchangelab_connectors.relational.base import SqlSession
from dbchangelab_connectors.relational.h2_discovery import CANONICALIZATION, discover_h2
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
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


class H2Config(ConnectionConfig):
    host: Host
    port: int = port_field(5435)
    database: str = Field(
        pattern=r"^[^\x00]+$",
        max_length=256,
        title="Database",
        description="As the server knows it: a name under its base directory.",
    )
    username: str = Field(
        pattern=r"^[^\x00]+$",
        max_length=128,
        title="Username",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField = Field(title="Password", json_schema_extra=ui("Authentication", 20))
    statement_timeout_s: int = Field(
        30, ge=1, le=3600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "PostgreSQL protocol with user name and password."),
    cap(
        "connection.tls",
        U,
        "H2's PostgreSQL server does not encrypt: the password crosses the network unencrypted. "
        "Connect through a private network or a tunnel.",
    ),
    cap("connection.timeouts", S),
    cap(
        "connection.read_only_session",
        P,
        "H2 has no read-only session. The account's rights and the adapter prevent writes.",
    ),
    cap(
        "connection.read_only_guard",
        S,
        "Also refuses functions that read or write files, link databases or change a sequence.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Only whether the account is an administrator is shown."),
    cap("query.read", P, "SQL that the guard can parse as PostgreSQL."),
    cap(
        "metadata.discovery",
        P,
        "Tables, views, columns, constraints, indexes and sequences. Triggers, user-defined "
        "functions and rights are not read.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S, "Comparable between servers of the same version."),
    cap("schema.diff", S),
    cap("contracts.execute", U, "Not verified on H2."),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", U, "H2 commits when it runs DDL."),
)

_FORBIDDEN_FUNCTIONS = re.compile(
    r"^(file_|csv|link_schema|runscript|cancel_session|abort_session|database_|nextval|setval)"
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
    state = getattr(exc, "sqlstate", None)
    kw: dict[str, Any] = {"native_class": type(exc).__name__, "sqlstate": state}
    error: AdapterError
    if state == "90096" or "not enough rights" in lower or "admin rights" in lower:
        error = PermissionDenied(text, **kw)
    elif state == "57014":
        error = TimeoutExceeded("statement timeout exceeded", **kw)
    elif isinstance(exc, psycopg.OperationalError):
        if "timeout expired" in lower:
            error = TimeoutExceeded("connect timeout exceeded", **kw)
        elif "closed the connection unexpectedly" in lower:
            # H2 answers a wrong password by hanging up.
            error = AuthenticationFailed(
                "the server hung up: check the database, user name and password", **kw
            )
        else:
            error = ConnectionFailed(text, **kw)
    else:
        error = QueryError(text, **kw)
    raise error from None


class H2Session(SqlSession):
    dialect = "postgres"
    config: H2Config
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: H2Config, mode: AccessMode, context: AdapterContext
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
                dbname=self.config.database,
                user=self.config.username,
                password=self.config.password.get_secret_value(),
                sslmode="disable",
                connect_timeout=self.config.connect_timeout_s,
                autocommit=True,
            )
            self._conn.execute(f"set query_timeout {int(self._timeout_ms)}".encode())
        except psycopg.Error as exc:
            _raise(exc)

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        refuse_server_functions(sql)
        return super().query(sql, params, max_rows=max_rows)

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        import psycopg

        try:
            with self._conn.cursor() as cursor:
                cursor.execute(sql, params)
                rows = [list(row) for row in cursor.fetchmany(max_rows + 1)]
                columns = [d[0] for d in cursor.description or []]
        except psycopg.Error as exc:
            _raise(exc)
        return QueryResult(columns=columns, rows=rows[:max_rows], truncated=len(rows) > max_rows)

    def _fetch(self, sql: str) -> list[dict[str, Any]]:
        import psycopg
        from psycopg.rows import dict_row

        try:
            with self._conn.cursor(row_factory=dict_row) as cursor:
                return cursor.execute(sql).fetchall()
        except psycopg.Error as exc:
            _raise(exc)

    def server_info(self) -> ServerInfo:
        try:
            version = str(self._run_read("select h2version()", None, 1).rows[0][0])
        except QueryError as exc:
            raise ConfigurationError("This server is not H2.") from exc
        return ServerInfo(
            engine="h2",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": False},
        )

    def ping(self) -> None:
        self._run_read("select 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        admin = self._fetch(
            "select is_admin as a from information_schema.users where user_name = current_user"
        )
        writes = True if admin and admin[0]["a"] else None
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
                detail="This is an administrator: it can change everything."
                if writes
                else "Not an administrator. H2 does not show an account its rights.",
                remediation="Use an account that is only granted SELECT.",
            ),
        ]
        return PermissionReport(account=self.config.username, can_write=writes, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        return self.adapter.declared_capabilities

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        discover_h2(self._fetch, builder, monitor)
        return {"database": self.config.database}

    def _close(self) -> None:
        self._conn.close()


class H2Adapter(Adapter):
    info = AdapterInfo(
        id="h2",
        display_name="H2",
        family=DatabaseFamily.RELATIONAL,
        engine="h2",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="H2 2.3 over the PostgreSQL protocol of its server.",
        documentation_url="https://h2database.com/",
    )
    config_model = H2Config
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> H2Session:
        assert isinstance(config, H2Config)
        session = H2Session(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
