"""ClickHouse adapter (the official ``clickhouse-connect`` driver, HTTP interface).

Every statement runs with ``readonly=1``, which the server enforces: no writes, no DDL, no
table functions that reach files or other servers, and no changing settings.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Any

from pydantic import Field

from dbchangelab_connectors.analytical.clickhouse_discovery import (
    CANONICALIZATION,
    discover_clickhouse,
)
from dbchangelab_connectors.relational.base import SqlSession
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, U, cap
from dbchangelab_connectors.sdk.common import Host, Pem, pem_field, port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    TlsError,
)
from dbchangelab_connectors.sdk.files import PrivateTempFiles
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


class ClickHouseTls(StrEnum):
    DISABLE = "disable"
    REQUIRE = "require"
    VERIFY_FULL = "verify-full"


class ClickHouseConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8443)
    database: str = Field(
        "default", min_length=1, max_length=64, title="Database",
        json_schema_extra=ui("Connection", 30),
    )  # fmt: skip
    username: str = Field(
        min_length=1, max_length=128, title="Username",
        json_schema_extra=ui("Authentication", 10),
    )  # fmt: skip
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    tls_mode: ClickHouseTls = Field(
        ClickHouseTls.VERIFY_FULL,
        title="TLS mode",
        description="verify-full is recommended. 'require' does not verify the server; "
        "'disable' uses plain HTTP and sends the password unencrypted.",
        json_schema_extra=ui("TLS", 10),
    )
    ca_certificate: Pem = pem_field()
    statement_timeout_s: int = Field(
        30, ge=1, le=600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "HTTP interface."),
    cap("connection.tls", S, "Client certificates (mTLS) are not configurable yet."),
    cap("connection.timeouts", S, "max_execution_time and the client read timeout."),
    cap("connection.read_only_session", S, "Every statement runs with readonly=1."),
    cap("connection.read_only_guard", S),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Direct grants are checked; privileges from roles are not."),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "metadata.discovery",
        P,
        "Databases, tables, views, materialized views, dictionaries, columns and "
        "data-skipping indexes that the account can see.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", U, "No general multi-statement transactions."),
    cap("engine.transactional_ddl", U),
)

_CODES: dict[str, type[AdapterError]] = {
    "516": AuthenticationFailed,
    "192": AuthenticationFailed,
    "193": AuthenticationFailed,
    "159": TimeoutExceeded,
    "164": ReadOnlyViolation,
    "497": PermissionDenied,
}


def _map_error(exc: Exception) -> AdapterError:
    text = str(exc)
    found = re.search(r"Code: (\d+)", text)
    code = found.group(1) if found else None
    kw: dict[str, Any] = {"native_class": type(exc).__name__, "native_code": code}
    message = re.sub(r"\s*\(for url [^)]*\)", "", text.splitlines()[0] if text else "")
    lower = text.lower()
    if code in _CODES:
        return _CODES[code](message, **kw)
    if code is None:
        if "certificate" in lower or "ssl" in lower:
            return TlsError("TLS handshake or certificate verification failed", **kw)
        if "timed out" in lower:
            return TimeoutExceeded("the server did not answer in time", **kw)
        return ConnectionFailed("could not reach the server", **kw)
    return QueryError(message, **kw)


class ClickHouseSession(SqlSession):
    dialect = "clickhouse"
    config: ClickHouseConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: ClickHouseConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import clickhouse_connect
        from clickhouse_connect.driver.exceptions import ClickHouseError
        from clickhouse_connect.driver.httputil import get_pool_manager

        context.host_policy.check(config.host, config.port)
        self._files = PrivateTempFiles()
        secure = config.tls_mode is not ClickHouseTls.DISABLE
        verify = config.tls_mode is ClickHouseTls.VERIFY_FULL
        ca = config.ca_certificate
        # An explicit pool keeps the driver from routing through proxies set in the
        # environment, which would bypass the host policy.
        pool = get_pool_manager(
            verify=verify, ca_cert=self._files.write("ca.pem", ca) if ca and verify else None
        )
        timeout = min(config.statement_timeout_s, context.max_operation_timeout_s)
        try:
            self._client = clickhouse_connect.get_client(
                host=config.host,
                port=config.port,
                username=config.username,
                password=config.password.get_secret_value() if config.password else "",
                database=config.database,
                interface="https" if secure else "http",
                pool_mgr=pool,
                connect_timeout=config.connect_timeout_s,
                send_receive_timeout=timeout + 5,
                client_name=context.application_name,
                autogenerate_session_id=False,
            )
            current = self._client.command("SELECT getSetting('readonly')")
        except (ClickHouseError, OSError) as exc:
            self._files.cleanup()
            raise _map_error(exc) from None
        # An account whose profile is already read-only may not send any setting.
        self._settings: dict[str, Any] = (
            {"readonly": 1, "max_execution_time": timeout} if str(current) == "0" else {}
        )
        self._profile_read_only = str(current) != "0"

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        from clickhouse_connect.driver.exceptions import ClickHouseError

        try:
            result = self._client.query(sql, parameters=params, settings=self._settings)
        except (ClickHouseError, OSError) as exc:
            raise _map_error(exc) from None
        rows = result.result_rows
        return QueryResult(
            columns=list(result.column_names),
            rows=[list(r) for r in rows[:max_rows]],
            truncated=len(rows) > max_rows,
        )

    def server_info(self) -> ServerInfo:
        version = str(self._run_read("SELECT version()", None, 1).rows[0][0])
        return ServerInfo(
            engine="clickhouse",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self.config.tls_mode is not ClickHouseTls.DISABLE},
        )

    def ping(self) -> None:
        self._run_read("SELECT 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        user = str(self._run_read("SELECT currentUser()", None, 1).rows[0][0])
        grants = [str(r[0]) for r in self._run_read("SHOW GRANTS", None, 1000).rows]
        direct = [g for g in grants if " ON " in g and g.startswith("GRANT ")]
        roles = [g for g in grants if " ON " not in g]
        writes = [
            g for g in direct
            if set(re.sub(r"\([^)]*\)", "", g[6:].split(" ON ")[0]).split(", "))
            - {"SELECT", "SHOW", "dictGet"}
        ]  # fmt: skip
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=bool(writes),
                detail=(
                    f"{len(writes)} direct grant(s) allow more than reading."
                    if writes
                    else "No direct grant beyond reading."
                ),
                remediation="Grant only SELECT and SHOW." if writes else None,
            ),
            PermissionCheck(
                name="read_only_profile",
                granted=self._profile_read_only,
                detail=(
                    "The account's settings profile is read-only."
                    if self._profile_read_only
                    else "The profile is not read-only; DBChangeLab sets readonly=1 itself."
                ),
            ),
        ]
        can_write: bool | None = False
        if not self._profile_read_only:
            can_write = True if writes else (None if roles else False)
        return PermissionReport(account=user, can_write=can_write, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if self.config.tls_mode is ClickHouseTls.DISABLE:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        if self._profile_read_only:
            profile = profile.with_override(
                cap(
                    "connection.timeouts",
                    P,
                    "The read-only profile forbids setting max_execution_time; only the client "
                    "read timeout applies.",
                )
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        def fetch(sql: str) -> list[dict[str, Any]]:
            result = self._run_read(sql, None, 1_000_000)
            return [dict(zip(result.columns, row, strict=True)) for row in result.rows]

        return discover_clickhouse(fetch, builder, monitor)

    def _close(self) -> None:
        try:
            self._client.close()
        finally:
            self._files.cleanup()


class ClickHouseAdapter(Adapter):
    info = AdapterInfo(
        id="clickhouse",
        display_name="ClickHouse",
        family=DatabaseFamily.ANALYTICAL,
        engine="clickhouse",
        driver=DriverInfo(package="clickhouse-connect", license="Apache-2.0"),
        query_languages=["sql"],
        description="ClickHouse 24.8 and 25.8 over HTTP(S) via clickhouse-connect.",
        documentation_url="https://clickhouse.com/docs",
    )
    config_model = ClickHouseConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> ClickHouseSession:
        assert isinstance(config, ClickHouseConfig)
        return ClickHouseSession(self, config, mode, context)
