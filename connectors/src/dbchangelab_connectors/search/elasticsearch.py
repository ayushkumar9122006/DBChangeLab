"""Elasticsearch adapter (the official ``elasticsearch`` client)."""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import S, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConfigurationError,
    ConnectionFailed,
    TimeoutExceeded,
    TlsError,
)
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.types import (
    AccessMode,
    AdapterInfo,
    DatabaseFamily,
    DriverInfo,
    PermissionCheck,
    PermissionReport,
)
from dbchangelab_connectors.search.base import (
    SearchConfig,
    SearchSession,
    SearchTls,
    search_capabilities,
    status_error,
    tls_options,
)

# Anything outside these lets the account change something.
_READ_CLUSTER = {"monitor", "read_pipeline", "read_ilm", "read_slm", "read_ccr"}
_READ_INDEX = {"read", "view_index_metadata", "monitor", "read_cross_cluster"}


def _map_error(exc: Exception) -> AdapterError:
    import elasticsearch

    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    if isinstance(exc, elasticsearch.ApiError):
        return status_error(exc.meta.status, str(exc.message), type(exc).__name__)
    if isinstance(exc, elasticsearch.UnsupportedProductError):
        return ConfigurationError("This server is not Elasticsearch.", **kw)
    text = f"{exc} {getattr(exc, 'errors', '')}".lower()
    if isinstance(exc, elasticsearch.ConnectionTimeout):
        return TimeoutExceeded("the server did not answer in time", **kw)
    if "certificate" in text or "ssl" in text or "tls" in text:
        return TlsError("TLS handshake or certificate verification failed", **kw)
    return ConnectionFailed("could not reach the server", **kw)


class ElasticsearchSession(SearchSession):
    engine = "elasticsearch"

    def __init__(
        self, adapter: Adapter, config: SearchConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        from elasticsearch import Elasticsearch

        options = tls_options(config)
        if config.username:
            password = config.password.get_secret_value() if config.password else ""
            options["basic_auth"] = (config.username, password)
        scheme = "http" if config.tls_mode is SearchTls.DISABLE else "https"
        self._client = Elasticsearch(
            f"{scheme}://{config.host}:{config.port}",
            request_timeout=self._timeout,
            max_retries=0,
            retry_on_timeout=False,
            **options,
        )
        try:
            self.server_info()
        except Exception:
            self._client.close()
            raise

    def _send(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        from elasticsearch import ApiError, TransportError

        headers = {"accept": "application/json"}
        if body is not None:
            headers["content-type"] = "application/json"
        try:
            return self._client.perform_request(
                method, path, params=params, headers=headers, body=body
            ).body
        except (ApiError, TransportError) as exc:
            raise _map_error(exc) from None
        except Exception as exc:  # UnsupportedProductError is neither
            if type(exc).__name__ != "UnsupportedProductError":
                raise
            raise _map_error(exc) from None

    def check_permissions(self) -> PermissionReport:
        user = self._read("/_security/_authenticate")["username"]
        held = self._read("/_security/user/_privileges")
        writes = sorted(
            {p for p in held.get("cluster", []) if p not in _READ_CLUSTER}
            | {
                p
                for entry in held.get("indices", [])
                for p in entry.get("privileges", [])
                if p not in _READ_INDEX
            }
            | {"run_as" for _ in held.get("run_as", [])}
            | {"application privileges" for _ in held.get("applications", [])}
            | {"conditional privileges" for _ in held.get("global", [])}
        )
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
                    f"Holds privileges beyond reading: {', '.join(writes)}."
                    if writes
                    else "Only read privileges."
                ),
                remediation="Use a role with only read and view_index_metadata."
                if writes
                else None,
            ),
        ]
        return PermissionReport(account=str(user), can_write=bool(writes), checks=checks)

    def _close(self) -> None:
        self._client.close()


class ElasticsearchAdapter(Adapter):
    info = AdapterInfo(
        id="elasticsearch",
        display_name="Elasticsearch",
        family=DatabaseFamily.SEARCH,
        engine="elasticsearch",
        driver=DriverInfo(package="elasticsearch", license="Apache-2.0"),
        query_languages=["query-dsl"],
        description="Elasticsearch 8.17 and 9.1 via the official client.",
        documentation_url="https://www.elastic.co/docs",
    )
    config_model = SearchConfig
    declared_capabilities = search_capabilities(
        cap("permissions.probe", S, "All of the account's cluster and index privileges.")
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> ElasticsearchSession:
        assert isinstance(config, SearchConfig)
        return ElasticsearchSession(self, config, mode, context)
