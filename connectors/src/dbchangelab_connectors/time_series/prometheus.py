"""Prometheus adapter over its HTTP API, with the standard library's client.

PromQL cannot write. What can (remote write, OTLP, the admin and lifecycle APIs) are separate
endpoints that are off unless the server was started with them, and that have no accounts of
their own; the adapter calls only the endpoints it lists.
"""

from __future__ import annotations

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
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConfigurationError,
    PermissionDenied,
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
from dbchangelab_connectors.time_series.prometheus_discovery import (
    CANONICALIZATION,
    discover_prometheus,
)


class PrometheusConfig(ConnectionConfig):
    host: Host
    port: int = port_field(9090)
    username: str | None = Field(
        None,
        pattern=r"^[^\x00-\x1f:]+$",
        max_length=128,
        title="Username",
        description="Leave empty if the server has no authentication.",
        json_schema_extra=ui("Authentication", 10),
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    lookback_hours: int = Field(
        24,
        ge=1,
        le=8760,
        title="Hours of data to inspect",
        description="Metrics and labels without samples in this period are not seen.",
        json_schema_extra=ui("Advanced", 20),
    )
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap(
        "connection.basic",
        S,
        "Basic authentication or none; no bearer tokens, and no path before /api.",
    ),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S),
    cap(
        "connection.read_only_session",
        P,
        "Prometheus has no read-only session and no rights per account. Writes are prevented "
        "only when the server runs without its write endpoints, and by the adapter.",
        conditions=[
            Condition(
                kind="configuration",
                value="write endpoints off",
                description="The server must run without --web.enable-admin-api, "
                "--web.enable-lifecycle and the remote write and OTLP receivers.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Only a fixed list of read endpoints is called."),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S, "Whether the server runs with its write endpoints enabled."),
    cap("query.read", S, "PromQL instant queries."),
    cap(
        "metadata.discovery",
        P,
        "Recording and alerting rules, scrape jobs, and retention. Metrics and labels are "
        "inferred from recent data. Alertmanager, remote storage and discovered targets are "
        "only counted.",
    ),
    cap("metadata.sampling", S, "Metric and label names and metric types only."),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", P, "Covers rules, jobs and retention, not inferred objects."),
    cap("schema.diff", S),
    cap("engine.transactions", U),
    cap("engine.transactional_ddl", U),
)

_WRITE_FLAGS = (
    "web.enable-admin-api",
    "web.enable-lifecycle",
    "web.enable-remote-write-receiver",
    "web.enable-otlp-receiver",
)
_READ_PATHS = {
    "/query", "/labels", "/metadata", "/rules", "/status/buildinfo", "/status/config",
    "/status/flags", "/label/__name__/values",
}  # fmt: skip


class PrometheusSession(HttpSession):
    config: PrometheusConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        if self.config.password is not None and not self.config.username:
            raise ConfigurationError("a password needs a username")
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        return str(data.get("error", "")) if isinstance(data, dict) else ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        kind = data.get("errorType") if isinstance(data, dict) else None
        if kind in ("timeout", "canceled"):
            return TimeoutExceeded("the query timed out", native_code=kind)
        if kind == "unavailable":  # the endpoint is switched off
            return PermissionDenied(self._error_message(data), native_code=kind)
        return super()._status_error(status, data)

    def _read(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if path not in _READ_PATHS:
            raise ReadOnlyViolation(f"{path} is not one of the endpoints the adapter may call")
        # A form, as queries can exceed the length of a URL; the other endpoints take GET.
        if path == "/query":
            form = {"Content-Type": "application/x-www-form-urlencoded"}
            data = self._send("POST", f"/api/v1{path}", urlencode(params or {}), form)
        else:
            data = self._send("GET", f"/api/v1{path}" + ("?" + urlencode(params) if params else ""))
        if not isinstance(data, dict) or "data" not in data:
            raise ConfigurationError("This server does not answer like Prometheus.")
        return data["data"]

    def promql(self, query: str, *, max_rows: int = 1000) -> QueryResult:
        """An instant query: one row per series, with its labels and its value."""
        max_rows = max(1, min(max_rows, 10_000))
        answer = self._read("/query", {"query": query, "timeout": f"{self._timeout}s"})
        kind, result = answer["resultType"], answer["result"]
        if kind in ("scalar", "string"):
            return QueryResult(columns=["value"], rows=[[result[1]]], truncated=False)
        if kind != "vector":
            raise QueryError("the query returns ranges: wrap it in a function such as rate()")
        labels = sorted({label for series in result for label in series["metric"]})
        rows = [
            [*(s["metric"].get(c) for c in labels), s["value"][1] if "value" in s else None]
            for s in result[:max_rows]
        ]
        return QueryResult(columns=[*labels, "value"], rows=rows, truncated=len(result) > max_rows)

    def server_info(self) -> ServerInfo:
        data = self._read("/status/buildinfo")
        if not data.get("version") or not data.get("revision"):
            raise ConfigurationError("This server is not Prometheus.")
        version = str(data["version"])
        return ServerInfo(
            engine="prometheus",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._read("/status/buildinfo")

    def check_permissions(self) -> PermissionReport:
        flags = self._read("/status/flags")
        known = [f for f in _WRITE_FLAGS if f in flags]
        enabled = [f"--{f}" for f in known if flags[f] == "true"]
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_endpoints",
                granted=bool(enabled),
                detail=(
                    f"Everyone who reaches this server can change it: it runs with "
                    f"{', '.join(enabled)}."
                    if enabled
                    else "The server runs without its write endpoints."
                ),
                remediation=(
                    "Start the server without these options, or let a proxy in front of it "
                    "pass only reads."
                    if enabled
                    else None
                ),
            ),
        ]
        return PermissionReport(
            account=self.config.username or "anonymous",
            can_write=bool(enabled) if known else None,
            checks=checks,
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_prometheus(self._read, builder, monitor, self.config.lookback_hours)


class PrometheusAdapter(Adapter):
    info = AdapterInfo(
        id="prometheus",
        display_name="Prometheus",
        family=DatabaseFamily.TIME_SERIES,
        engine="prometheus",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["promql"],
        description="Prometheus 3 over its HTTP API.",
        documentation_url="https://prometheus.io/docs/",
    )
    config_model = PrometheusConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> PrometheusSession:
        assert isinstance(config, PrometheusConfig)
        session = PrometheusSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
