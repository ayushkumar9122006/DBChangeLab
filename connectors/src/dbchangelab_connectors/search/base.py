"""What the Elasticsearch and OpenSearch adapters share.

Neither engine has a read-only session, so protection is the account's privileges plus this
adapter: it exposes only ``search`` and ``count``, sends only GET requests (and POST to the
search and count endpoints), and refuses server-side scripts.
"""

from __future__ import annotations

import re
import ssl
from abc import abstractmethod
from enum import StrEnum
from typing import Any
from urllib.parse import quote

from pydantic import Field

from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult, Session
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    CapabilityStatus,
    Condition,
    P,
    S,
    U,
    cap,
)
from dbchangelab_connectors.sdk.common import Host, Pem, pem_field, port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
)
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import AccessMode, ServerInfo, parse_version


class SearchTls(StrEnum):
    DISABLE = "disable"
    REQUIRE = "require"
    VERIFY_FULL = "verify-full"


class SearchConfig(ConnectionConfig):
    host: Host
    port: int = port_field(9200)
    username: str | None = Field(
        None, max_length=128, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    tls_mode: SearchTls = Field(
        SearchTls.VERIFY_FULL,
        title="TLS mode",
        description="verify-full is recommended. 'require' does not verify the server; "
        "'disable' uses plain HTTP and sends the password unencrypted.",
        json_schema_extra=ui("TLS", 10),
    )
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


def tls_options(config: SearchConfig) -> dict[str, Any]:
    """Client arguments for the TLS mode. Both clients override the verification settings of
    an SSL context they are handed, so 'require' is expressed with their own flags."""
    if config.tls_mode is SearchTls.DISABLE:
        return {}
    if config.tls_mode is SearchTls.REQUIRE:
        return {"verify_certs": False, "ssl_show_warn": False}
    return {"ssl_context": ssl.create_default_context(cadata=config.ca_certificate or None)}


def search_capabilities(permissions: CapabilityStatus) -> CapabilityProfile:
    return CapabilityProfile.build(
        cap("connection.basic", S, "One node is contacted; no node sniffing."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap(
            "connection.read_only_session",
            P,
            "The engine has no read-only session mode. Writes are prevented only when the "
            "account's privileges are read-only, and by the adapter.",
            conditions=[
                Condition(
                    kind="privilege",
                    value="read-only role",
                    description="The account must not hold write privileges.",
                )
            ],
        ),
        cap(
            "connection.read_only_guard",
            S,
            "Only search and count are exposed; server-side scripts are refused.",
        ),
        cap("server.version", S),
        cap("server.health", S),
        permissions,
        cap("query.read", S),
        cap(
            "metadata.discovery",
            P,
            "Indices (settings and mappings), aliases, data streams, index templates and "
            "ingest pipelines that the account may read. Hidden and system indices are skipped.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", U, "Only single-document operations are atomic."),
        cap("engine.transactional_ddl", U),
    )


_FORBIDDEN_KEYS = {
    "script", "script_fields", "script_score", "scripted_metric", "runtime_mappings", "pit",
}  # fmt: skip
_INDEX = re.compile(r"^[a-z0-9*][a-z0-9*._+-]{0,254}$")


def assert_read_only_body(value: Any) -> None:
    if isinstance(value, dict):
        for key, inner in value.items():
            if key in _FORBIDDEN_KEYS:
                raise ReadOnlyViolation(f"'{key}' is not allowed in a read-only search")
            assert_read_only_body(inner)
    elif isinstance(value, list):
        for inner in value:
            assert_read_only_body(inner)


def _index_path(index: str) -> str:
    if not _INDEX.match(index) or ".." in index:
        raise QueryError("not a valid index name")
    return quote(index, safe="*")


def status_error(status: int, message: str, native_class: str) -> AdapterError:
    kw: dict[str, Any] = {"native_class": native_class, "native_code": str(status)}
    if status == 401:
        return AuthenticationFailed("authentication failed", **kw)
    if status == 403:
        return PermissionDenied(message, **kw)
    if status in (408, 504):
        return TimeoutExceeded("the server did not answer in time", **kw)
    return QueryError(message, **kw)


class SearchSession(Session):
    config: SearchConfig
    engine: str
    canonicalization_rules = (
        "Mappings and settings are as the server returns them; compare servers of one version.",
        "Creation dates, UUIDs, versions, document counts and shard placement are not structure.",
    )

    def __init__(
        self, adapter: Adapter, config: SearchConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        context.host_policy.check(config.host, config.port)
        if config.password is not None and not config.username:
            raise ConfigurationError("a password needs a username")
        self._timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)

    @abstractmethod
    def _send(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        """One request through the official client. Callers outside tests use ``_read``."""

    def _read(
        self, path: str, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None
    ) -> Any:
        if body is not None and not path.endswith(("/_search", "/_count")):
            raise ReadOnlyViolation("only search and count requests may carry a body")
        return self._send("GET" if body is None else "POST", path, params, body)

    def search(self, index: str, body: dict[str, Any] | None = None, *, size: int = 10) -> Any:
        body = body or {}
        assert_read_only_body(body)
        limit = max(0, min(size, 1000))
        data = self._read(
            f"/{_index_path(index)}/_search",
            {"timeout": f"{self._timeout}s", "allow_partial_search_results": "false"},
            {**body, "size": limit},
        )
        if data.get("timed_out"):
            raise TimeoutExceeded("the search timed out")
        hits = data["hits"]["hits"]
        total = data["hits"].get("total", {}).get("value", len(hits))
        return QueryResult(
            columns=["_id", "_source"],
            rows=[[h["_id"], h.get("_source")] for h in hits],
            truncated=total > len(hits),
        )

    def count(self, index: str, body: dict[str, Any] | None = None) -> int:
        body = body or {}
        assert_read_only_body(body)
        return int(self._read(f"/{_index_path(index)}/_count", None, body)["count"])

    def server_info(self) -> ServerInfo:
        data = self._read("/")
        version = data["version"]
        flavour = version.get("distribution", "elasticsearch")
        if flavour != self.engine:
            other = "OpenSearch" if flavour == "opensearch" else "Elasticsearch"
            raise ConfigurationError(f"This server is {other}: use the {other} connector.")
        number = str(version["number"])
        return ServerInfo(
            engine=self.engine,
            version=number,
            version_tuple=parse_version(number),
            details={
                "cluster_name": data.get("cluster_name"),
                "ssl": self.config.tls_mode is not SearchTls.DISABLE,
            },
        )

    def ping(self) -> None:
        self._read("/_cluster/health", {"timeout": f"{self._timeout}s"})

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if self.config.tls_mode is SearchTls.DISABLE:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        from dbchangelab_connectors.search.discovery import discover_search

        return discover_search(self._read, builder, monitor)
