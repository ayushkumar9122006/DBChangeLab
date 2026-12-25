"""ArangoDB adapter over its HTTP API, with the standard library's client.

There is no read-only session. AQL can write, so every query is first parsed by the server
(``/_api/query`` executes nothing) and refused if its syntax tree holds more than reads.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote, urlencode

from pydantic import Field

from dbchangelab_connectors.document.arangodb_discovery import CANONICALIZATION, discover_arangodb
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    Condition,
    P,
    S,
    U,
    cap,
)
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


class ArangoDBConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8529)
    database: str = Field(
        pattern=r"^[^/\x00-\x1f]+$",
        max_length=128,
        title="Database",
        json_schema_extra=ui("Connection", 30),
    )
    username: str = Field(
        max_length=128, title="Username", json_schema_extra=ui("Authentication", 10)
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
    cap("connection.basic", S, "One database on one server or coordinator."),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S, "maxRuntime of queries and the client read timeout."),
    cap(
        "connection.read_only_session",
        P,
        "ArangoDB has no read-only session. Writes are prevented only when the account's access "
        "level is read-only, and by the adapter.",
        conditions=[
            Condition(
                kind="privilege",
                value="ro",
                description="The account must have the access level 'ro'.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Queries are checked on the server's own syntax tree."),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S),
    cap("query.read", S, "AQL without user-defined functions."),
    cap(
        "metadata.discovery",
        P,
        "Collections with schema and computed values, indexes, views, named graphs, custom "
        "analyzers, AQL functions and Foxx services. Users and scheduled tasks are not read.",
    ),
    cap("metadata.sampling", S, "Field paths and JSON types from a few documents."),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", P, "Stream transactions over collections declared beforehand."),
    cap("engine.transactional_ddl", U),
)

# What a syntax tree may not contain: writes, code stored in the database, and the
# functions that call one by its name.
_FORBIDDEN_NODES = {"insert", "update", "replace", "remove", "upsert", "user function call"}
_FORBIDDEN_FUNCTIONS = {"CALL", "APPLY", "V8"}


def assert_read_only_ast(node: Any) -> None:
    if isinstance(node, list):
        for inner in node:
            assert_read_only_ast(inner)
    elif isinstance(node, dict):
        kind, name = str(node.get("type")), str(node.get("name")).upper()
        if kind in _FORBIDDEN_NODES:
            raise ReadOnlyViolation(f"the query contains a forbidden operation ({kind})")
        if kind == "function call" and name in _FORBIDDEN_FUNCTIONS:
            raise ReadOnlyViolation(f"the function {name} is not allowed")
        assert_read_only_ast(node.get("subNodes"))


class ArangoDBSession(HttpSession):
    config: ArangoDBConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self,
        adapter: Adapter,
        config: ArangoDBConfig,
        mode: AccessMode,
        context: AdapterContext,
    ) -> None:
        super().__init__(adapter, config, mode, context)
        self._db = "/_db/" + quote(config.database, safe="")

    def _auth_headers(self) -> dict[str, str]:
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        return str(data.get("errorMessage", "")) if isinstance(data, dict) else ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        if isinstance(data, dict) and data.get("errorNum") == 1500:  # killed by maxRuntime
            return TimeoutExceeded("the query exceeded its time limit", native_code="1500")
        if isinstance(data, dict) and data.get("errorNum") == 1228:
            return ConfigurationError("The database does not exist.", native_code="1228")
        return super()._status_error(status, data)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = "?" + urlencode(params) if params else ""
        return self._send("GET", f"{self._db}{path}{query}")

    def _aql(self, query: str, bind: dict[str, Any] | None, limit: int) -> list[Any]:
        """Unguarded. Reads one batch; the rest of the cursor is dropped."""
        answer = self._send(
            "POST",
            f"{self._db}/_api/cursor",
            {
                "query": query,
                "bindVars": bind or {},
                "batchSize": limit + 1,
                "options": {"maxRuntime": self._timeout, "stream": True},
            },
        )
        if answer.get("hasMore"):
            self._send("DELETE", f"{self._db}/_api/cursor/{quote(str(answer['id']), safe='')}")
        rows: list[Any] = answer["result"]
        return rows

    def aql(
        self, query: str, bind: dict[str, Any] | None = None, *, limit: int = 1000
    ) -> QueryResult:
        tree = self._send("POST", f"{self._db}/_api/query", {"query": query})
        assert_read_only_ast(tree["ast"])
        limit = max(1, min(limit, 10_000))
        rows = self._aql(query, bind, limit)
        return QueryResult(
            columns=["result"], rows=[[r] for r in rows[:limit]], truncated=len(rows) > limit
        )

    def server_info(self) -> ServerInfo:
        data = self._get("/_api/version")
        if not isinstance(data, dict) or data.get("server") != "arango":
            raise ConfigurationError("This server is not ArangoDB.")
        version = str(data["version"])
        return ServerInfo(
            engine="arangodb",
            version=version,
            version_tuple=parse_version(version),
            details={"license": data.get("license"), "ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._get("/_api/database/current")

    def check_permissions(self) -> PermissionReport:
        user, database = self.config.username, self.config.database
        rights = self._get(f"/_api/user/{quote(user, safe='')}/database", {"full": "true"})
        own = rights["result"].get(database) or rights["result"].get("*") or {}
        writable = sorted(c for c, level in own.get("collections", {}).items() if level == "rw")
        administer = own.get("permission") == "rw"
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="database_access_level",
                granted=administer,
                detail=(
                    "May create and drop collections."
                    if administer
                    else "May not change the database's structure."
                ),
                remediation="Set the database access level to 'ro'." if administer else None,
            ),
            PermissionCheck(
                name="collection_access_level",
                granted=bool(writable),
                detail=(
                    f"May write: {', '.join(writable[:10])}."
                    if writable
                    else "May not write any collection."
                ),
                remediation="Set the collection access level to 'ro'." if writable else None,
            ),
        ]
        return PermissionReport(account=user, can_write=administer or bool(writable), checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_arangodb(self._get, self._aql, builder, monitor, self.config.database)


class ArangoDBAdapter(Adapter):
    info = AdapterInfo(
        id="arangodb",
        display_name="ArangoDB",
        family=DatabaseFamily.DOCUMENT,
        engine="arangodb",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["aql"],
        description="ArangoDB 3.11 over its HTTP API.",
        documentation_url="https://docs.arangodb.com/3.11/",
    )
    config_model = ArangoDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> ArangoDBSession:
        assert isinstance(config, ArangoDBConfig)
        session = ArangoDBSession(self, config, mode, context)
        try:
            session.ping()
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
