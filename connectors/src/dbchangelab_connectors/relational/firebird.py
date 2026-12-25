"""Firebird adapter via the pure-Python driver ``firebirdsql``.

Every statement runs in a read-only transaction, which the server enforces, with one gap:
Firebird's sequences are outside transactions and advance even there. The adapter refuses
statements that would do so.
"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from typing import Any

from pydantic import Field, field_validator

from dbchangelab_connectors.relational.base import SqlSession, to_result
from dbchangelab_connectors.relational.firebird_discovery import CANONICALIZATION, discover_firebird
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
    TlsError,
    UnsupportedOperation,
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

_PATH = re.compile(r"^(?:[A-Za-z]:[\\/])?[^:\x00-\x1f]+$")


class FirebirdConfig(ConnectionConfig):
    host: Host
    port: int = port_field(3050)
    database: str = Field(
        max_length=1024,
        title="Database",
        description="Alias or path of the database on the server.",
        json_schema_extra=ui("Connection", 30),
    )
    username: str = Field(
        max_length=63, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField = Field(title="Password", json_schema_extra=ui("Authentication", 20))
    role: str | None = Field(
        None, max_length=63, title="Role", json_schema_extra=ui("Authentication", 30)
    )
    require_encryption: bool = Field(
        True,
        title="Require encryption",
        description="Refuse a connection that the server does not encrypt.",
        json_schema_extra=ui("Encryption", 10),
    )
    statement_timeout_s: int = Field(
        30, ge=1, le=600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )

    @field_validator("database")
    @classmethod
    def _local(cls, value: str) -> str:
        # "other-host:path" would make the server connect to another machine, past the
        # host policy.
        if not _PATH.match(value) or value.startswith(("//", "\\\\")):
            raise ValueError("give an alias or a local path of the server, without a host")
        return value


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S),
    cap(
        "connection.tls",
        U,
        "Firebird has no TLS. Its own wire encryption is required by default; the server is "
        "authenticated only by knowing the password (SRP).",
    ),
    cap("connection.timeouts", S, "The server's statement timeout and the client's."),
    cap(
        "connection.read_only_session",
        P,
        "Read-only transactions, enforced by the server for data and schema. A view or "
        "stored routine could still advance a sequence: transactions do not cover sequences.",
        conditions=[
            Condition(
                kind="privilege",
                value="no USAGE on sequences",
                description="Then the account cannot advance a sequence either.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Also refuses statements that advance a sequence."),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Privileges granted through roles are reported, not expanded."),
    cap("query.read", S, "Standard SQL; Firebird-only syntax such as FIRST is refused."),
    cap(
        "metadata.discovery",
        P,
        "Domains, tables, views, columns, indexes, constraints, triggers, procedures, functions, "
        "packages, sequences, exceptions and roles. Grants, collations and shadows are not read.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S, "Constraints without a name get one from the server."),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", S),
)

_CODES: dict[int, type[AdapterError]] = {
    335544472: AuthenticationFailed,
    335544361: ReadOnlyViolation,
    335544352: PermissionDenied,
    335545264: PermissionDenied,
    335545129: TimeoutExceeded,
    335544794: TimeoutExceeded,
    335544344: ConfigurationError,  # the database file cannot be opened
}
_SEQUENCE = re.compile(r"\bgen_id\b|\bnext\s+value\b", re.IGNORECASE)
_COMMENTS = re.compile(r"/\*.*?\*/|--[^\n]*", re.DOTALL)

_WRITES = """
select distinct trim(p.rdb$privilege) as privilege, trim(p.rdb$relation_name) as object
from rdb$user_privileges p
left join rdb$relations r on r.rdb$relation_name = p.rdb$relation_name and p.rdb$object_type = 0
where trim(p.rdb$user) in (trim(current_user), 'PUBLIC') and coalesce(r.rdb$system_flag, 0) = 0
  and p.rdb$privilege in ('I', 'U', 'D', 'C', 'L', 'O', 'M')"""
_OWNED = """
select count(*) from rdb$relations
where coalesce(rdb$system_flag, 0) = 0 and trim(rdb$owner_name) = trim(current_user)"""


def _map_error(exc: Exception) -> AdapterError:
    codes = getattr(exc, "gds_codes", None) or set()
    kw: dict[str, Any] = {
        "native_class": type(exc).__name__,
        "native_code": str(min(codes)) if codes else None,
    }
    message = " ".join(str(exc).split())
    if 335544472 in codes:
        return AuthenticationFailed("authentication failed", **kw)
    for code, kind in _CODES.items():
        if code in codes:
            return kind(message, **kw)
    if isinstance(exc, TimeoutError) or "timed out" in message:
        return TimeoutExceeded("the server did not answer in time", **kw)
    if isinstance(exc, OSError):
        return ConnectionFailed("could not reach the server", **kw)
    if "wire encryption" in message:
        return TlsError("The server does not encrypt connections.", **kw)
    return QueryError(message, **kw)


class FirebirdSession(SqlSession):
    dialect = ""  # sqlglot has no Firebird dialect: only standard SQL passes the guard
    config: FirebirdConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: FirebirdConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import firebirdsql

        context.host_policy.check(config.host, config.port)
        timeout = min(config.statement_timeout_s, context.max_operation_timeout_s)
        try:
            self._conn = firebirdsql.connect(
                host=config.host,
                port=config.port,
                database=config.database,
                user=config.username,
                password=config.password.get_secret_value(),
                role=config.role,
                charset="UTF8",
                timeout=config.connect_timeout_s,
                statement_timeout=float(timeout),
                readonly=True,
            )
        except (firebirdsql.Error, OSError) as exc:
            raise _map_error(exc) from None
        self._conn.timeout = float(timeout + 5)
        self._conn.sock._sock.settimeout(timeout + 5)  # type: ignore[union-attr]
        self._encrypted = self._context("WIRE_ENCRYPTED") == "TRUE"
        if config.require_encryption and not self._encrypted:
            self._close()
            raise TlsError("The server does not encrypt connections.")

    def _context(self, name: str) -> str:
        sql = f"select rdb$get_context('SYSTEM', '{name}') from rdb$database"  # noqa: S608
        return str(self._run_read(sql, None, 1).rows[0][0])

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        import firebirdsql

        try:
            cursor = self._conn.cursor()
            try:
                cursor.execute(sql, params)
                return to_result(cursor, max_rows)
            finally:
                self._conn.rollback()  # ends the transaction, so the next one sees new data
        except (firebirdsql.Error, OSError) as exc:
            raise _map_error(exc) from None

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        if _SEQUENCE.search(_COMMENTS.sub(" ", sql)):
            raise ReadOnlyViolation("reading a sequence would advance it")
        return super().query(sql, params, max_rows=max_rows)

    def check_contract(self, *args: Any, **kwargs: Any) -> Any:
        raise UnsupportedOperation("Data contracts are not implemented for Firebird yet.")

    def server_info(self) -> ServerInfo:
        version = self._context("ENGINE_VERSION")
        return ServerInfo(
            engine="firebird",
            version=version,
            version_tuple=parse_version(version),
            details={
                "wire_encryption": self._context("WIRE_CRYPT_PLUGIN") if self._encrypted else None
            },
        )

    def ping(self) -> None:
        self._run_read("select 1 from rdb$database", None, 1)

    def check_permissions(self) -> PermissionReport:
        user, role = self._run_read(
            "select trim(current_user), trim(current_role) from rdb$database", None, 1
        ).rows[0]
        grants = self._run_read(_WRITES, None, 10_000).rows
        roles = sorted({o for p, o in grants if p == "M"} | ({role} - {"NONE"}))
        writes = sorted({o for p, o in grants if p != "M"})
        owner = bool(self._run_read(_OWNED, None, 1).rows[0][0])
        admin = user == "SYSDBA" or role == "RDB$ADMIN"
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="administrator",
                granted=admin or owner,
                detail=(
                    "SYSDBA or RDB$ADMIN: may change everything."
                    if admin
                    else "Owns tables."
                    if owner
                    else "Neither an administrator nor an owner."
                ),
                remediation="Use an account that owns nothing." if admin or owner else None,
            ),
            PermissionCheck(
                name="write_privileges",
                granted=bool(writes),
                detail=(
                    f"May write or change: {', '.join(writes[:10])}."
                    if writes
                    else "No direct privileges beyond reading."
                ),
                remediation="Grant only SELECT." if writes else None,
            ),
            PermissionCheck(
                name="roles",
                granted=None if roles else False,
                detail=(
                    f"Roles that were not expanded: {', '.join(roles)}." if roles else "No roles."
                ),
            ),
        ]
        can_write = True if admin or owner or writes else (None if roles else False)
        return PermissionReport(account=user, can_write=can_write, checks=checks)

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        fetch: Callable[[str], list[dict[str, Any]]] = self._fetch
        return discover_firebird(fetch, builder, monitor, self.config.database)

    def _fetch(self, sql: str) -> list[dict[str, Any]]:
        result = self._run_read(sql, None, 1_000_000)
        names = [c.lower() for c in result.columns]
        return [dict(zip(names, row, strict=True)) for row in result.rows]

    def _close(self) -> None:
        with contextlib.suppress(Exception):  # a broken socket must not raise
            self._conn.close()


class FirebirdAdapter(Adapter):
    info = AdapterInfo(
        id="firebird",
        display_name="Firebird",
        family=DatabaseFamily.RELATIONAL,
        engine="firebird",
        driver=DriverInfo(package="firebirdsql", license="BSD-2-Clause"),
        query_languages=["sql"],
        description="Firebird 4.0 and 5.0 via firebirdsql.",
        documentation_url="https://firebirdsql.org/en/documentation/",
    )
    config_model = FirebirdConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> FirebirdSession:
        assert isinstance(config, FirebirdConfig)
        session = FirebirdSession(self, config, mode, context)
        try:
            session.ping()
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
