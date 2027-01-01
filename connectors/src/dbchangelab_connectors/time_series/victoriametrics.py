"""VictoriaMetrics (single node) over its Prometheus-compatible API.

It differs from Prometheus where the adapter looks: it reports a fixed Prometheus version, keeps
its configuration and options at other addresses, and always accepts writes.
"""

from __future__ import annotations

import re
from typing import Any

from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, cap
from dbchangelab_connectors.sdk.common import port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import ConfigurationError, PermissionDenied, QueryError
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
from dbchangelab_connectors.time_series.prometheus import (
    PrometheusAdapter,
    PrometheusConfig,
    PrometheusSession,
)

_OPTION = re.compile(r'^-([\w.]+)="(.*)"$', re.MULTILINE)
_VERSION = re.compile(r'^vm_app_version\{[^}]*short_version="v([^"]+)"', re.MULTILINE)


class VictoriaMetricsConfig(PrometheusConfig):
    port: int = port_field(8428)


_CAPS = CapabilityProfile(
    capabilities={
        **PrometheusAdapter.declared_capabilities.capabilities,
        **{
            c.key: c
            for c in (
                cap("connection.basic", S, "Basic authentication or none."),
                cap(
                    "connection.read_only_session",
                    P,
                    "VictoriaMetrics has no read-only session and always accepts writes. Only "
                    "the adapter, or a proxy such as vmauth, keeps a connection read-only.",
                ),
                cap(
                    "permissions.probe",
                    P,
                    "One account, which can write. Nothing is known behind a proxy that hides "
                    "the server's options.",
                ),
                cap("query.read", S, "PromQL and MetricsQL instant queries."),
                cap(
                    "metadata.discovery",
                    P,
                    "Scrape jobs and retention. Metrics and labels are inferred from recent "
                    "data. Rules are seen only through a configured vmalert proxy.",
                ),
            )
        },
    }
)


class VictoriaMetricsSession(PrometheusSession):
    def _text(self, path: str) -> str:
        data = self._send("GET", path)
        return data if isinstance(data, str) else ""

    def _options(self) -> dict[str, str]:
        return dict(_OPTION.findall(self._text("/flags")))

    def _read(self, path: str, params: dict[str, Any] | None = None) -> Any:
        if path == "/status/config":
            return {"yaml": self._text("/config")}
        if path == "/status/flags":
            return {"storage.tsdb.retention.time": self._options().get("retentionPeriod")}
        return super()._read(path, params)

    def server_info(self) -> ServerInfo:
        found = _VERSION.search(self._text("/metrics"))
        if found is None:
            raise ConfigurationError("This server is not VictoriaMetrics.")
        return ServerInfo(
            engine="victoriametrics",
            version=found[1],
            version_tuple=parse_version(found[1]),
            details={"ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._read("/status/buildinfo")

    def check_permissions(self) -> PermissionReport:
        try:
            writes: bool | None = bool(self._options())
        except (PermissionDenied, QueryError):
            writes = None
        writes = writes or None
        return PermissionReport(
            account=self.config.username or "anonymous",
            can_write=writes,
            checks=[
                PermissionCheck(
                    name="connect",
                    granted=True,
                    detail="Connected.",
                    required_for=["connection.basic"],
                ),
                PermissionCheck(
                    name="write_endpoints",
                    granted=bool(writes),
                    detail=(
                        "Everyone who reaches this server can write to it and delete from it."
                        if writes
                        else "The server does not show its options."
                    ),
                    remediation=(
                        "Connect through a proxy such as vmauth that passes only reads."
                        if writes
                        else None
                    ),
                ),
            ],
        )


class VictoriaMetricsAdapter(PrometheusAdapter):
    info = AdapterInfo(
        id="victoriametrics",
        display_name="VictoriaMetrics",
        family=DatabaseFamily.TIME_SERIES,
        engine="victoriametrics",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["promql"],
        description="Single-node VictoriaMetrics over its Prometheus-compatible API.",
        documentation_url="https://docs.victoriametrics.com/",
    )
    config_model = VictoriaMetricsConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> VictoriaMetricsSession:
        assert isinstance(config, VictoriaMetricsConfig)
        session = VictoriaMetricsSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
