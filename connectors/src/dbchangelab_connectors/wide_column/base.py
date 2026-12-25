"""What the Apache Cassandra and ScyllaDB adapters share (the ``cassandra-driver``).

CQL has no read-only session, so protection is the role's permissions plus this adapter,
which sends only SELECT. A SELECT cannot change data in CQL.
"""

from __future__ import annotations

import re
import ssl
from abc import abstractmethod
from typing import Any

from pydantic import Field

from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult, Session
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, Condition, P, S, U, cap
from dbchangelab_connectors.sdk.common import (
    Host,
    Pem,
    TlsMode,
    pem_field,
    port_field,
    tls_context,
    tls_mode_field,
)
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
)
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder, to_json_value
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    parse_version,
)

_READ_PERMISSIONS = {"SELECT", "DESCRIBE", "SELECT_MASKED", "UNMASK"}


class CqlConfig(ConnectionConfig):
    host: Host
    port: int = port_field(9042)
    username: str | None = Field(
        None, max_length=128, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


def cql_capabilities(*discovery_limits: str) -> CapabilityProfile:
    return CapabilityProfile.build(
        cap("connection.basic", S, "One node is contacted; other nodes are ignored."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S, "Enforced by the driver; the server has its own limits."),
        cap(
            "connection.read_only_session",
            P,
            "CQL has no read-only session. Writes are prevented only when the role may not "
            "write, and by the adapter.",
            conditions=[
                Condition(
                    kind="privilege",
                    value="read-only role",
                    description="The role must hold SELECT only.",
                )
            ],
        ),
        cap("connection.read_only_guard", S, "Only a single SELECT is accepted."),
        cap("server.version", S),
        cap("server.health", S),
        cap("permissions.probe", S, "Permissions of the role and the roles it inherits."),
        cap("query.read", S),
        cap(
            "metadata.discovery",
            P,
            "Keyspaces, tables, columns, indexes, materialized views, types, functions, "
            "aggregates and triggers. Roles are not read.",
            *discovery_limits,
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", U, "Only batches and single-partition conditional writes."),
        cap("engine.transactional_ddl", U),
    )


_COMMENT_OR_TEXT = re.compile(
    r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|\$\$.*?\$\$|/\*.*?\*/|--[^\n]*|//[^\n]*", re.S
)


def assert_select(query: str) -> None:
    code = _COMMENT_OR_TEXT.sub(" ", query).strip().removesuffix(";")
    if not re.match(r"SELECT\b", code, re.I) or ";" in code:
        raise ReadOnlyViolation("only a single SELECT statement is allowed")


def _map_error(exc: Exception) -> AdapterError:
    import cassandra
    from cassandra.cluster import NoHostAvailable

    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    causes: list[Any] = [exc]
    if isinstance(exc, NoHostAvailable) and isinstance(exc.errors, dict):
        causes += exc.errors.values()
    text = " ".join(str(c) for c in causes).lower()
    if any(isinstance(c, cassandra.AuthenticationFailed) for c in causes):
        return AuthenticationFailed("authentication failed", **kw)
    if isinstance(exc, cassandra.Unauthorized):
        return PermissionDenied("the role may not do this", **kw)
    if any(isinstance(c, ssl.SSLError) for c in causes) or "certificate" in text or "ssl" in text:
        return TlsError("TLS handshake or certificate verification failed", **kw)
    if isinstance(exc, NoHostAvailable):
        return ConnectionFailed("could not reach the server", **kw)
    if isinstance(exc, cassandra.OperationTimedOut | cassandra.Timeout):
        return TimeoutExceeded("the server did not answer in time", **kw)
    if isinstance(exc, cassandra.DriverException):
        return QueryError(str(getattr(exc, "message", None) or exc), **kw)
    return ConnectionFailed("the connection failed", **kw)


class CqlSession(Session):
    config: CqlConfig
    engine: str
    canonicalization_rules = (
        "Table options are as the server stores them; compare servers of one version.",
        "Table identifiers, comments and token ranges are not structure.",
    )

    def __init__(
        self, adapter: Adapter, config: CqlConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        from cassandra.auth import PlainTextAuthProvider
        from cassandra.cluster import EXEC_PROFILE_DEFAULT, Cluster, ExecutionProfile
        from cassandra.policies import FallthroughRetryPolicy, WhiteListRoundRobinPolicy

        context.host_policy.check(config.host, config.port)
        if config.password is not None and not config.username:
            raise ConfigurationError("a password needs a username")
        self._timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)
        tls = tls_context(config.tls_mode, config.ca_certificate)
        auth = None
        if config.username:
            password = config.password.get_secret_value() if config.password else ""
            auth = PlainTextAuthProvider(config.username, password)
        connect_timeout = config.connect_timeout_s
        try:
            profile = ExecutionProfile(
                # Never connect to the addresses the server advertises for other nodes.
                load_balancing_policy=WhiteListRoundRobinPolicy([config.host]),
                retry_policy=FallthroughRetryPolicy(),
                request_timeout=self._timeout,
            )
            self._cluster = Cluster(
                [config.host],
                port=config.port,
                auth_provider=auth,
                ssl_context=tls,
                ssl_options={"server_hostname": config.host} if tls else None,
                connect_timeout=connect_timeout,
                control_connection_timeout=connect_timeout,
                execution_profiles={EXEC_PROFILE_DEFAULT: profile},
                schema_metadata_enabled=False,
                token_metadata_enabled=False,
                application_name=context.application_name,
                executor_threads=2,
            )
        except Exception as exc:
            raise _map_error(exc) from None
        try:
            self._session = self._cluster.connect()
            self.server_info()
        except AdapterError:
            self._cluster.shutdown()
            raise
        except Exception as exc:
            self._cluster.shutdown()
            raise _map_error(exc) from None

    def _execute(
        self, query: str, parameters: tuple[Any, ...] | None = None, limit: int | None = None
    ) -> tuple[list[str], list[tuple[Any, ...]]]:
        from cassandra.query import SimpleStatement

        statement = SimpleStatement(query, fetch_size=limit or 5000)
        try:
            result = self._session.execute(statement, parameters)
            rows = result.current_rows if limit is not None else list(result)
        except Exception as exc:
            raise _map_error(exc) from None
        return list(result.column_names or []), [tuple(r) for r in rows or []]

    def query(
        self, cql: str, parameters: tuple[Any, ...] | None = None, *, max_rows: int = 1000
    ) -> QueryResult:
        assert_select(cql)
        columns, rows = self._execute(cql, parameters, max_rows + 1)
        return QueryResult(
            columns=columns,
            rows=[[to_json_value(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
        )

    def _is_scylla(self) -> bool:
        return bool(
            self._execute(
                "SELECT table_name FROM system_schema.tables "
                "WHERE keyspace_name = 'system' AND table_name = 'versions'"
            )[1]
        )

    @abstractmethod
    def _version(self, release_version: str) -> str: ...

    def server_info(self) -> ServerInfo:
        actual = "scylladb" if self._is_scylla() else "cassandra"
        if actual != self.engine:
            other = "ScyllaDB" if actual == "scylladb" else "Cassandra"
            raise ConfigurationError(f"This server is {other}: use the {other} connector.")
        _, rows = self._execute(
            "SELECT release_version, cluster_name, partitioner, data_center FROM system.local"
        )
        release, cluster, partitioner, data_center = rows[0]
        version = self._version(release)
        return ServerInfo(
            engine=self.engine,
            version=version,
            version_tuple=parse_version(version),
            details={
                "cluster_name": cluster,
                "partitioner": partitioner.rsplit(".", 1)[-1],
                "data_center": data_center,
                "ssl": self.config.tls_mode is not TlsMode.DISABLE,
            },
        )

    def ping(self) -> None:
        self._execute("SELECT key FROM system.local")

    def _write_permissions(self) -> tuple[bool, str]:
        if not self.config.username:
            return True, "The server does not ask for a login, so anyone may write."
        role = '"' + self.config.username.replace('"', '""') + '"'
        columns, rows = self._execute(f"LIST ROLES OF {role}")
        if any(row[columns.index("super")] for row in rows):
            return True, "The role is a superuser."
        try:
            columns, rows = self._execute(f"LIST ALL PERMISSIONS OF {role}")
        except QueryError as exc:
            if "AllowAllAuthorizer" not in str(exc):
                raise
            return True, "The server does not check permissions, so every role may write."
        at = columns.index("permission")
        writes = sorted({str(row[at]).upper() for row in rows} - _READ_PERMISSIONS)
        if writes:
            return True, f"Holds permissions beyond reading: {', '.join(writes)}."
        return False, "Only read permissions."

    def check_permissions(self) -> PermissionReport:
        can_write, detail = self._write_permissions()
        return PermissionReport(
            account=self.config.username,
            can_write=can_write,
            checks=[
                PermissionCheck(
                    name="connect",
                    granted=True,
                    detail="Connected and authenticated.",
                    required_for=["connection.basic"],
                ),
                PermissionCheck(
                    name="write_privileges",
                    granted=can_write,
                    detail=detail,
                    remediation="Use a role that holds SELECT only." if can_write else None,
                ),
            ],
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if self.config.tls_mode is TlsMode.DISABLE:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        from dbchangelab_connectors.wide_column.cql_discovery import discover_cql

        return discover_cql(self._execute, builder, monitor)

    def _close(self) -> None:
        self._cluster.shutdown()
