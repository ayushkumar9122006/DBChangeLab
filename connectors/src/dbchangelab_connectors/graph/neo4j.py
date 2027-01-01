"""Neo4j adapter (the official ``neo4j`` driver over Bolt).

The session uses the READ access mode, which the server enforces for every account. Reading
can still reach out of the database (LOAD CSV, procedures), so the adapter refuses those.
"""

from __future__ import annotations

import re
import ssl
from typing import Any

from pydantic import Field

from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult, Session
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, cap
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
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    PermissionCheck,
    PermissionReport,
    ServerInfo,
    parse_version,
)


class Neo4jConfig(ConnectionConfig):
    host: Host
    port: int = port_field(7687)
    database: str = Field(
        "neo4j",
        min_length=1,
        max_length=63,
        title="Database",
        json_schema_extra=ui("Connection", 30),
    )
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


# Quoted text and comments, in one pass so that a quote inside a comment is not a string.
_NOT_CODE = re.compile(
    r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:``|[^`])*`|/\*.*?\*/|//[^\n]*", re.S
)
_REFUSED = re.compile(
    r"\b(CREATE|MERGE|DELETE|DETACH|SET|REMOVE|DROP|FOREACH|LOAD|INSERT|ALTER|GRANT|DENY|REVOKE|"
    r"RENAME|START|STOP|ENABLE|DEALLOCATE|REALLOCATE|TERMINATE|USE)\b",
    re.I,
)
_CALL = re.compile(r"\bCALL\b\s*([\w.]*)", re.I)
_SAFE_PROCEDURES = {"db.labels", "db.relationshiptypes", "db.propertykeys", "dbms.components"}


def assert_read_only_cypher(query: str) -> None:
    r"""Refuse everything that is not a plain read. A name that looks like a keyword needs
    backticks. ``\u`` escapes are refused because Cypher decodes them before it parses."""
    if re.search(r"\\u", query, re.I):
        raise ReadOnlyViolation("unicode escapes are not allowed in a read-only query")
    code = _NOT_CODE.sub(" ", query)
    if any(c in code for c in "'\"`") or "/*" in code:
        raise ReadOnlyViolation("the query has an unterminated quote or comment")
    if ";" in code.rstrip().rstrip(";"):
        raise ReadOnlyViolation("only one statement is allowed")
    if found := _REFUSED.search(code):
        raise ReadOnlyViolation(f"{found[1].upper()} is not allowed in a read-only query")
    for call in _CALL.finditer(code):
        if call[1] and call[1].lower() not in _SAFE_PROCEDURES:
            raise ReadOnlyViolation(f"procedure {call[1]} is not allowed in a read-only query")


# A host name with several addresses (localhost is often ::1 and 127.0.0.1): the driver chains only
# the first address's error and names the class of every other one in its message.
_TLS_IN_MESSAGE = re.compile(r"\[(?:SSL\w*|CertificateError)\]")


def _causes(exc: BaseException | None) -> list[BaseException]:
    chain: list[BaseException] = []
    while exc is not None and exc not in chain:
        chain.append(exc)
        exc = exc.__cause__ or exc.__context__
    return chain


def _map_error(exc: Exception) -> AdapterError:
    from neo4j import exceptions as ne

    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    if isinstance(exc, ne.Neo4jError):
        code = exc.code or ""
        kw["native_code"] = code
        if (
            "TransactionTimedOut" in code
            or "Terminated" in code
            or (
                "transaction timeout" in (exc.message or "")  # Memgraph
            )
        ):
            return TimeoutExceeded("the query exceeded its time limit", **kw)
        if code.endswith("Statement.AccessMode"):
            return ReadOnlyViolation("the server refused a write in a read-only session", **kw)
        if "Database.DatabaseNotFound" in code:
            return ConfigurationError("this database does not exist", **kw)
        if code.endswith("Security.Forbidden"):
            return PermissionDenied(exc.message or "not allowed", **kw)
        if ".Security." in code:
            return AuthenticationFailed("authentication failed", **kw)
        return QueryError(exc.message or "query failed", **kw)
    if any(isinstance(c, ssl.SSLError) for c in _causes(exc)) or _TLS_IN_MESSAGE.search(str(exc)):
        return TlsError("TLS handshake or certificate verification failed", **kw)
    if any(isinstance(c, TimeoutError) for c in _causes(exc)):
        return TimeoutExceeded("the server did not answer in time", **kw)
    if isinstance(exc, ne.ConfigurationError):
        return ConfigurationError("the driver refused this configuration", **kw)
    return ConnectionFailed("could not reach the server", **kw)


class Neo4jSession(Session):
    config: Neo4jConfig
    canonicalization_rules = (
        "Indexes and constraints are as SHOW INDEXES and SHOW CONSTRAINTS return them.",
        "Labels and relationship types count as structure while something uses them.",
        "Properties and relationship patterns are inferred from a sample.",
    )

    @property
    def _database(self) -> str | None:
        return self.config.database

    def __init__(
        self, adapter: Adapter, config: Neo4jConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import neo4j

        context.host_policy.check(config.host, config.port)
        if config.password is not None and not config.username:
            raise ConfigurationError("a password needs a username")
        self._timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)
        host = f"[{config.host}]" if ":" in config.host else config.host
        password = config.password.get_secret_value() if config.password else ""
        options: dict[str, Any] = {}
        if tls := tls_context(config.tls_mode, config.ca_certificate):
            options["ssl_context"] = tls
        # "bolt" talks to this one server; "neo4j" would follow the addresses it advertises.
        self._driver = neo4j.GraphDatabase.driver(
            f"bolt://{host}:{config.port}",
            auth=(config.username, password) if config.username else None,
            encrypted=config.tls_mode is not TlsMode.DISABLE,
            connection_timeout=config.connect_timeout_s,
            connection_acquisition_timeout=config.connect_timeout_s + 5,
            max_connection_pool_size=1,
            user_agent=context.application_name,
            telemetry_disabled=True,
            notifications_min_severity="OFF",
            **options,
        )
        try:
            self.ping()
        except Exception:
            self._driver.close()
            raise

    def _run(
        self, query: str, parameters: dict[str, Any] | None = None, limit: int | None = None
    ) -> tuple[list[str], list[list[Any]]]:
        import neo4j

        try:
            with self._driver.session(
                database=self._database, default_access_mode=neo4j.READ_ACCESS
            ) as session:
                result = session.run(neo4j.Query(query, timeout=self._timeout), parameters or {})
                columns = list(result.keys())
                records = result.fetch(limit) if limit is not None else list(result)
                return columns, [list(r.values()) for r in records]
        except (neo4j.exceptions.Neo4jError, neo4j.exceptions.DriverError, OSError) as exc:
            raise _map_error(exc) from None

    def query(
        self, cypher: str, parameters: dict[str, Any] | None = None, *, max_rows: int = 1000
    ) -> QueryResult:
        assert_read_only_cypher(cypher)
        columns, rows = self._run(cypher, parameters, max_rows + 1)
        return QueryResult(
            columns=columns,
            rows=[[to_json_value(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
        )

    def server_info(self) -> ServerInfo:
        _, rows = self._run("CALL dbms.components() YIELD name, versions, edition RETURN *")
        columns = {name: (versions, edition) for edition, name, versions in rows}
        versions, edition = columns["Neo4j Kernel"]
        return ServerInfo(
            engine="neo4j",
            version=versions[0],
            version_tuple=parse_version(versions[0]),
            details={
                "edition": edition,
                "database": self.config.database,
                "ssl": self.config.tls_mode is not TlsMode.DISABLE,
            },
        )

    def ping(self) -> None:
        self._run("RETURN 1")

    def check_permissions(self) -> PermissionReport:
        edition = self.server_info().details["edition"]
        account = self._run("SHOW CURRENT USER YIELD user RETURN user")[1]
        community = edition == "community"
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=True if community else None,
                detail="Neo4j Community has no roles: every account can write. The server still "
                "refuses writes in the read-only session DBChangeLab uses."
                if community
                else "Role privileges of the Enterprise edition are not evaluated.",
            ),
        ]
        return PermissionReport(
            account=account[0][0] if account else None,
            can_write=True if community else None,
            checks=checks,
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if self.config.tls_mode is TlsMode.DISABLE:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        from dbchangelab_connectors.graph.neo4j_discovery import discover_neo4j

        return discover_neo4j(self._run, self.config.database, builder, monitor)

    def _close(self) -> None:
        self._driver.close()


class Neo4jAdapter(Adapter):
    info = AdapterInfo(
        id="neo4j",
        display_name="Neo4j",
        family=DatabaseFamily.GRAPH,
        engine="neo4j",
        driver=DriverInfo(package="neo4j", license="Apache-2.0"),
        query_languages=["cypher"],
        description="Neo4j Community 5.26 and 2025.10 via the official Bolt driver.",
        documentation_url="https://neo4j.com/docs/",
    )
    config_model = Neo4jConfig
    declared_capabilities = CapabilityProfile.build(
        cap("connection.basic", S, "One server is contacted; no cluster routing."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap("connection.read_only_session", S, "Uses the READ access mode."),
        cap(
            "connection.read_only_guard",
            S,
            "Also refuses LOAD CSV and procedures, which can reach outside the database.",
        ),
        cap("server.version", S),
        cap("server.health", S),
        cap(
            "permissions.probe",
            P,
            "Community accounts can always write. Enterprise role privileges are not evaluated.",
        ),
        cap("query.read", S),
        cap(
            "metadata.discovery",
            P,
            "Labels, relationship types, indexes and constraints of one database. Procedures, "
            "functions, users and roles are not read.",
        ),
        cap("metadata.sampling", P, "Properties and relationship patterns, from a sample."),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", S),
        cap(
            "engine.transactional_ddl",
            S,
            "A transaction cannot change both the schema and data.",
        ),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> Neo4jSession:
        assert isinstance(config, Neo4jConfig)
        return Neo4jSession(self, config, mode, context)
