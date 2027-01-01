"""JanusGraph adapter over the HTTP channel of its Gremlin Server.

Gremlin Server runs whatever Groovy it is sent, so no query of a person's is ever passed on:
the adapter sends only its own scripts, which read the schema.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import Field

from dbchangelab_connectors.graph.janusgraph_discovery import CANONICALIZATION, discover_janusgraph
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

_NO_QUERIES = (
    "JanusGraph's server runs any code it is sent, so DBChangeLab sends none but its own: "
    "free queries are not offered."
)


class JanusGraphConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8182)
    username: str | None = Field(
        None,
        pattern=r"^[^\x00-\x1f:]+$",
        max_length=128,
        title="Username",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    graph: str = Field(
        "graph",
        pattern=r"^[A-Za-z_]\w{0,63}$",  # it becomes part of the scripts
        title="Graph name",
        description="The name the server's configuration gives the graph.",
    )
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


def _plain(data: Any) -> Any:
    """Without the type wrappers of the server's default serializer."""
    return data["@value"] if isinstance(data, dict) and "@value" in data else data


class JanusGraphSession(HttpSession):
    config: JanusGraphConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        if self.config.password is not None and not self.config.username:
            raise ConfigurationError("a password needs a username")
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        if isinstance(data, dict):
            return str(data.get("message") or "")[:500]
        return ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        message = self._error_message(data)
        if "timeout" in message.lower() or "exceeded" in message.lower():
            return TimeoutExceeded("the script exceeded its time limit", native_code=str(status))
        return super()._status_error(status, data)

    def _script(self, script: str) -> Any:
        """Runs one of the adapter's own scripts. Never pass on anything a person wrote."""
        body = {"gremlin": script, "evaluationTimeout": self._timeout * 1000}
        answer = self._send("POST", "/", body)
        try:
            return _plain(answer["result"]["data"])
        except (TypeError, KeyError):
            raise ConfigurationError("This server does not answer like Gremlin Server.") from None

    def _report(self, script: str) -> Any:
        """A script that returns one JSON string, whatever serializer the server uses."""
        data = self._script(script)
        try:
            return json.loads(data[0])
        except (IndexError, TypeError, ValueError):
            raise QueryError("The server's answer could not be read.") from None

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        raise ReadOnlyViolation(_NO_QUERIES)

    def server_info(self) -> ServerInfo:
        found = self._report(
            "groovy.json.JsonOutput.toJson([version: org.janusgraph.core.JanusGraph.version(), "
            f"graph: {self.config.graph}.getClass().getName()])"
        )
        if "janusgraph" not in str(found.get("graph", "")).lower():
            raise ConfigurationError("This graph is not a JanusGraph graph.")
        version = str(found["version"])
        return ServerInfo(
            engine="janusgraph",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._script("1")

    def check_permissions(self) -> PermissionReport:
        return PermissionReport(
            account=self.config.username or "anonymous",
            can_write=True,
            checks=[
                PermissionCheck(
                    name="connect",
                    granted=True,
                    detail="Connected.",
                    required_for=["connection.basic"],
                ),
                PermissionCheck(
                    name="write_privileges",
                    granted=True,
                    detail="Gremlin Server has no read-only accounts: whoever can send a "
                    "script can change the data and run code on the server.",
                    remediation="Keep this account and the network path to the server to "
                    "what DBChangeLab needs.",
                ),
            ],
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_janusgraph(self._report, self.config.graph, builder, monitor)


class JanusGraphAdapter(Adapter):
    info = AdapterInfo(
        id="janusgraph",
        display_name="JanusGraph",
        family=DatabaseFamily.GRAPH,
        engine="janusgraph",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=[],
        description="JanusGraph 1.1 through Gremlin Server's HTTP channel.",
        documentation_url="https://docs.janusgraph.org/",
    )
    config_model = JanusGraphConfig
    declared_capabilities = CapabilityProfile.build(
        cap(
            "connection.basic",
            S,
            "Basic authentication or none. The server must use the HTTP channel.",
        ),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap("connection.read_only_session", U, "Gremlin Server has no read-only sessions."),
        cap("connection.read_only_guard", S, "Only the adapter's own scripts are sent."),
        cap("server.version", S),
        cap("server.health", S),
        cap("permissions.probe", P, "Every account can do everything; that is reported."),
        cap("query.read", U, _NO_QUERIES),
        cap(
            "metadata.discovery",
            P,
            "Vertex labels, edge labels, property keys and graph indexes of one graph.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", P, "How isolated they are depends on the storage backend."),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> JanusGraphSession:
        assert isinstance(config, JanusGraphConfig)
        session = JanusGraphSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
