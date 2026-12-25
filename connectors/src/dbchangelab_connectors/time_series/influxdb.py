"""InfluxDB 2 adapter over its HTTP API, with the standard library's client.

Flux can write (``to``) and reach other hosts, so a query is first parsed by the server
(``/api/v2/query/ast`` executes nothing) and refused if its syntax tree holds more than reads
of this server.
"""

from __future__ import annotations

import csv
import io
from typing import Any
from urllib.parse import urlencode

from pydantic import Field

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
from dbchangelab_connectors.sdk.errors import ConfigurationError, ReadOnlyViolation
from dbchangelab_connectors.sdk.http import HttpSession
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
from dbchangelab_connectors.time_series.influxdb_discovery import (
    CANONICALIZATION,
    discover_influxdb,
)


class InfluxDBConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8086)
    organization: str = Field(
        pattern=r"^[^\x00-\x1f]+$",
        max_length=128,
        title="Organization",
        json_schema_extra=ui("Connection", 30),
    )
    bucket: str = Field(
        pattern=r"^[^\x00-\x1f]+$",
        max_length=256,
        title="Bucket",
        json_schema_extra=ui("Connection", 40),
    )
    token: SecretField = Field(
        title="API token",
        description="Create one that may only read this bucket.",
        json_schema_extra=ui("Authentication", 10),
    )
    lookback_days: int = Field(
        30,
        ge=1,
        le=3650,
        title="Days of data to inspect",
        description="Measurements, tags and fields without points in this period are not seen.",
        json_schema_extra=ui("Advanced", 20),
    )
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "One bucket of an InfluxDB 2 server."),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S, "Limits each wait for the server."),
    cap(
        "connection.read_only_session",
        P,
        "InfluxDB has no read-only session. Writes are prevented only when the token may only "
        "read, and by the adapter.",
        conditions=[
            Condition(
                kind="privilege",
                value="read token",
                description="The token must hold read permissions only.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Queries are checked on the server's own syntax tree."),
    cap("server.version", S),
    cap("server.health", S),
    cap(
        "permissions.probe",
        P,
        "InfluxDB tells a token its permissions only when it may read authorizations.",
    ),
    cap("query.read", S, "Flux with a list of allowed packages."),
    cap(
        "metadata.discovery",
        P,
        "The bucket with its retention, tasks and mappings the token may read. Measurements, tags "
        "and fields are inferred from recent data. Checks and dashboards are not read.",
    ),
    cap("metadata.sampling", S, "Names and field types only."),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", P, "Covers the bucket, tasks and mappings, not inferred objects."),
    cap("schema.diff", S),
    cap("engine.transactions", U),
    cap("engine.transactional_ddl", U),
)

_PACKAGES = {
    "influxdata/influxdb/schema", "strings", "math", "regexp", "date", "join", "timezone", "types",
}  # fmt: skip
_WRITERS = {"to", "wideTo"}
_REMOTE = {"host", "token", "org", "orgID"}


def assert_read_only_flux(node: Any) -> None:
    if isinstance(node, list):
        for inner in node:
            assert_read_only_flux(inner)
        return
    if not isinstance(node, dict):
        return
    kind = node.get("type")
    if kind == "ImportDeclaration" and node["path"]["value"] not in _PACKAGES:
        raise ReadOnlyViolation(f"the package {node['path']['value']} is not allowed")
    if kind == "OptionStatement":
        raise ReadOnlyViolation("option statements are not allowed")
    if kind == "Identifier" and node.get("name") in _WRITERS:
        raise ReadOnlyViolation(f"{node['name']}() writes data")
    if kind == "Property":
        key = node.get("key") or {}
        if (key.get("name") or key.get("value")) in _REMOTE:
            raise ReadOnlyViolation("other servers and organizations cannot be queried")
    for name, inner in node.items():
        if name != "location":
            assert_read_only_flux(inner)


def parse_tables(text: str) -> list[dict[str, tuple[str, str]]]:
    """Annotated CSV as rows of column -> (datatype, text)."""
    rows: list[dict[str, tuple[str, str]]] = []
    types: list[str] = []
    header: list[str] = []
    for line in csv.reader(io.StringIO(text)):
        if not line:
            continue
        if line[0] == "#datatype":
            types, header = line, []
        elif not header:
            header = line
        else:
            rows.append({c: (t, v) for c, t, v in zip(header, types, line, strict=True) if c})
    return rows


class InfluxDBSession(HttpSession):
    config: InfluxDBConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        token = self.config.token.get_secret_value()
        if not token.isascii() or not token.isprintable():
            raise ConfigurationError("The token contains characters a token cannot have.")
        return {"Authorization": f"Token {token}"}

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._send("GET", f"/api/v2{path}" + ("?" + urlencode(params) if params else ""))

    def _flux(self, query: str) -> list[dict[str, tuple[str, str]]]:
        """Unguarded; callers outside this package use ``flux``."""
        path = "/api/v2/query?" + urlencode({"org": self.config.organization})
        answer = self._send(
            "POST",
            path,
            {"query": query, "type": "flux", "dialect": {"annotations": ["datatype"]}},
            {"Accept": "application/csv"},
        )
        return parse_tables(answer or "")

    def flux(self, query: str, *, max_rows: int = 1000) -> QueryResult:
        assert_read_only_flux(self._send("POST", "/api/v2/query/ast", {"query": query}))
        max_rows = max(1, min(max_rows, 10_000))
        rows = self._flux(query)
        columns = sorted({c for r in rows for c in r} - {"result", "table"})
        return QueryResult(
            columns=columns,
            rows=[[r.get(c, ("", None))[1] for c in columns] for r in rows[:max_rows]],
            truncated=len(rows) > max_rows,
        )

    def server_info(self) -> ServerInfo:
        data = self._send("GET", "/health")
        if not isinstance(data, dict) or data.get("name") != "influxdb":
            raise ConfigurationError("This server is not InfluxDB 2.")
        version = str(data["version"]).removeprefix("v")
        return ServerInfo(
            engine="influxdb",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self._encrypted},
        )

    def _bucket(self) -> dict[str, Any]:
        name = self.config.bucket
        found = self._get("/buckets", {"name": name, "org": self.config.organization})["buckets"]
        if not found:
            raise ConfigurationError("The bucket does not exist, or the token may not read it.")
        bucket: dict[str, Any] = found[0]
        return bucket

    def ping(self) -> None:
        self._bucket()

    def check_permissions(self) -> PermissionReport:
        # A token that may read authorizations sees every one of them: only the entry of this
        # token is looked at, and nothing is kept.
        secret = self.config.token.get_secret_value()
        entries = self._get("/authorizations")["authorizations"]
        own = next((a for a in entries if a.get("token") == secret), None)
        writes = None if own is None else any(p["action"] == "write" for p in own["permissions"])
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_permissions",
                granted=writes,
                detail={
                    None: "InfluxDB does not tell this token its own permissions.",
                    True: "The token holds write permissions.",
                    False: "The token holds read permissions only.",
                }[writes],
                remediation="Use a token that may only read the bucket." if writes else None,
            ),
        ]
        account = str(own.get("description") or own["id"]) if own else "API token"
        return PermissionReport(account=account, can_write=writes, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_influxdb(
            self._get,
            self._flux,
            builder,
            monitor,
            organization=self.config.organization,
            bucket=self._bucket(),
            days=self.config.lookback_days,
        )


class InfluxDBAdapter(Adapter):
    info = AdapterInfo(
        id="influxdb",
        display_name="InfluxDB",
        family=DatabaseFamily.TIME_SERIES,
        engine="influxdb",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["flux"],
        description="InfluxDB 2.7 over its HTTP API.",
        documentation_url="https://docs.influxdata.com/influxdb/v2/",
    )
    config_model = InfluxDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> InfluxDBSession:
        assert isinstance(config, InfluxDBConfig)
        session = InfluxDBSession(self, config, mode, context)
        try:
            session.ping()
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
