"""Memgraph adapter. It speaks Bolt and Cypher, so the Neo4j driver is used.

Memgraph accepts writes in a session opened for reading, and roles need an Enterprise licence.
What keeps queries read-only is the check below.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import Field

from dbchangelab_connectors.graph.neo4j import _NOT_CODE, Neo4jSession, assert_read_only_cypher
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
from dbchangelab_connectors.sdk.errors import ReadOnlyViolation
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


class MemgraphConfig(ConnectionConfig):
    host: Host
    port: int = port_field(7687)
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


# Only these begin a plain read; Memgraph has many administrative statements of its own.
_START = re.compile(r"\s*(MATCH|OPTIONAL\s+MATCH|UNWIND|WITH|RETURN)\b", re.I)
_COMMENTS = re.compile(r"\A(\s|/\*.*?\*/|//[^\n]*)*", re.S)
_PROCEDURE = re.compile(r"\bCALL\b\s*[A-Za-z_`]", re.I)


def assert_read_only_memgraph(query: str) -> None:
    assert_read_only_cypher(query)
    if not _START.match(_COMMENTS.sub("", query)):
        raise ReadOnlyViolation("a query must start with MATCH, UNWIND, WITH or RETURN")
    if _PROCEDURE.search(
        _NOT_CODE.sub(" x ", query)
    ):  # query modules can write; a CALL { } subquery cannot
        raise ReadOnlyViolation("procedures are not allowed in a read-only query")


class MemgraphSession(Neo4jSession):
    config: MemgraphConfig  # type: ignore[assignment]
    canonicalization_rules = (
        "Indexes, constraints and triggers are as the SHOW statements return them.",
        "Labels and relationship types count as structure while something uses them.",
        "Properties and relationship patterns are inferred from a sample.",
    )

    @property
    def _database(self) -> str | None:
        return None  # one database without an Enterprise licence

    def query(
        self, cypher: str, parameters: dict[str, Any] | None = None, *, max_rows: int = 1000
    ) -> QueryResult:
        assert_read_only_memgraph(cypher)
        columns, rows = self._run(cypher, parameters, max_rows + 1)
        return QueryResult(
            columns=columns,
            rows=[[to_json_value(v) for v in row] for row in rows[:max_rows]],
            truncated=len(rows) > max_rows,
        )

    def server_info(self) -> ServerInfo:
        _, rows = self._run("SHOW VERSION")
        version = str(rows[0][0])
        return ServerInfo(
            engine="memgraph",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self.config.tls_mode is not TlsMode.DISABLE},
        )

    def check_permissions(self) -> PermissionReport:
        account = self._run("SHOW CURRENT USER")[1]
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=True,
                detail="Without an Enterprise licence Memgraph has no roles: every account can "
                "write, and the server does not enforce read-only sessions.",
            ),
        ]
        name = account[0][0] if account else None
        return PermissionReport(account=str(name) if name else None, can_write=True, checks=checks)

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        from dbchangelab_connectors.graph.memgraph_discovery import discover_memgraph

        return discover_memgraph(self._run, builder, monitor)


class MemgraphAdapter(Adapter):
    info = AdapterInfo(
        id="memgraph",
        display_name="Memgraph",
        family=DatabaseFamily.GRAPH,
        engine="memgraph",
        driver=DriverInfo(package="neo4j", license="Apache-2.0"),
        query_languages=["cypher"],
        description="Memgraph Community 3 over the Bolt protocol.",
        documentation_url="https://memgraph.com/docs",
    )
    config_model = MemgraphConfig
    declared_capabilities = CapabilityProfile.build(
        cap("connection.basic", S, "One server is contacted."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap(
            "connection.read_only_session",
            U,
            "Memgraph accepts writes in a session opened for reading.",
        ),
        cap(
            "connection.read_only_guard",
            S,
            "Only queries that start with MATCH, UNWIND, WITH or RETURN; no procedures.",
        ),
        cap("server.version", S),
        cap("server.health", S),
        cap("permissions.probe", P, "Without a licence every account can write."),
        cap("query.read", S),
        cap(
            "metadata.discovery",
            P,
            "Labels, relationship types, indexes, constraints and triggers. Streams, query "
            "modules and users are not read.",
        ),
        cap("metadata.sampling", P, "Properties and relationship patterns, from a sample."),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", S),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> MemgraphSession:
        assert isinstance(config, MemgraphConfig)
        return MemgraphSession(self, config, mode, context)  # type: ignore[arg-type]
