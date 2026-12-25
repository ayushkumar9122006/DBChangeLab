"""OpenSearch adapter (the official ``opensearch-py`` client)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlencode

from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import P, cap
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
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


def _map_error(exc: Exception) -> AdapterError:
    from opensearchpy import exceptions as e

    kw: dict[str, Any] = {"native_class": type(exc).__name__}
    text = str(exc).lower()
    if isinstance(exc, e.ConnectionTimeout):
        return TimeoutExceeded("the server did not answer in time", **kw)
    if isinstance(exc, e.SSLError) or "certificate" in text or "ssl" in text:
        return TlsError("TLS handshake or certificate verification failed", **kw)
    if isinstance(exc, e.ConnectionError):
        return ConnectionFailed("could not reach the server", **kw)
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        return status_error(status, str(getattr(exc, "error", status)), type(exc).__name__)
    return QueryError("the request failed", **kw)


class OpenSearchSession(SearchSession):
    engine = "opensearch"

    def __init__(
        self, adapter: Adapter, config: SearchConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        from opensearchpy import OpenSearch, Urllib3HttpConnection

        options = tls_options(config)
        if config.tls_mode is not SearchTls.DISABLE:
            options["use_ssl"] = True
        if config.username:
            password = config.password.get_secret_value() if config.password else ""
            options["http_auth"] = (config.username, password)
        self._client = OpenSearch(
            hosts=[{"host": config.host, "port": config.port}],
            connection_class=Urllib3HttpConnection,
            timeout=self._timeout,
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
        from opensearchpy import exceptions as e

        # The client takes a "timeout" parameter as its own socket timeout, so the query
        # string is built here.
        if params:
            path = f"{path}?{urlencode(params)}"
        try:
            return self._client.transport.perform_request(method, path, body=body)
        except e.OpenSearchException as exc:
            raise _map_error(exc) from None

    def check_permissions(self) -> PermissionReport:
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            )
        ]
        account = self.config.username
        can_write: bool | None = None
        try:
            data = self._read("/_plugins/_security/api/account")
        except (PermissionDenied, QueryError):
            checks.append(
                PermissionCheck(
                    name="roles",
                    granted=False,
                    detail="The security plugin did not report this account's roles.",
                )
            )
        else:
            account = data.get("user_name", account)
            roles = sorted(data.get("roles", []))
            admin = "all_access" in roles
            can_write = True if admin else None
            checks.append(
                PermissionCheck(
                    name="write_privileges",
                    granted=admin,
                    detail=f"Mapped roles: {', '.join(roles) or 'none'}. Role permissions are "
                    "not expanded.",
                    remediation="Use a role that only reads." if admin else None,
                )
            )
        return PermissionReport(account=account, can_write=can_write, checks=checks)

    def _close(self) -> None:
        self._client.close()


class OpenSearchAdapter(Adapter):
    info = AdapterInfo(
        id="opensearch",
        display_name="OpenSearch",
        family=DatabaseFamily.SEARCH,
        engine="opensearch",
        driver=DriverInfo(package="opensearch-py", license="Apache-2.0"),
        query_languages=["query-dsl"],
        description="OpenSearch 2.19 and 3.0 via the official client.",
        documentation_url="https://docs.opensearch.org/",
    )
    config_model = SearchConfig
    declared_capabilities = search_capabilities(
        cap("permissions.probe", P, "Role names only; their permissions are not expanded.")
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> OpenSearchSession:
        assert isinstance(config, SearchConfig)
        return OpenSearchSession(self, config, mode, context)
