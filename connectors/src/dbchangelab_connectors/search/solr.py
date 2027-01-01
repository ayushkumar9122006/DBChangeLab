"""Apache Solr adapter over its HTTP API, with the standard library's client.

Solr has no read-only session. Its query endpoint can be told to load other content or to call
other handlers through parameters, so only parameters known to read are passed on.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote, urlencode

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
from dbchangelab_connectors.search.solr_discovery import CANONICALIZATION, discover_solr


class SolrConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8983)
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
    tls_mode: TlsMode = tls_mode_field()
    ca_certificate: Pem = pem_field()
    operation_timeout_s: int = Field(
        30, ge=1, le=600, title="Operation timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap(
        "connection.basic",
        S,
        "One node, standalone or SolrCloud. Basic authentication or none.",
    ),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S, "timeAllowed and the client read timeout."),
    cap(
        "connection.read_only_session",
        P,
        "Solr has no read-only session. Writes are prevented only when the account's role may "
        "only read, and by the adapter.",
        conditions=[
            Condition(
                kind="privilege",
                value="read-only role",
                description="The role must not hold update or edit permissions.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Only the query endpoint, with a list of parameters."),
    cap("server.version", S),
    cap("server.health", S),
    cap(
        "permissions.probe",
        P,
        "The permissions Solr reports for the account, and whether the update, schema and "
        "configuration endpoints of one collection let it in (asked with empty requests).",
    ),
    cap("query.read", S),
    cap(
        "metadata.discovery",
        P,
        "Collections or cores with shards and aliases, fields, dynamic fields, copy fields, "
        "field types, request handlers and update chains. Files of a config set, such as "
        "synonyms and stop words, are not read.",
    ),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S, "Comparable between servers of the same version."),
    cap("schema.diff", S),
    cap("engine.transactions", U, "A commit covers the updates of every client."),
    cap("engine.transactional_ddl", U),
)

_PARAMETERS = {
    "q", "q.op", "fq", "fl", "df", "sort", "start", "defType", "qf", "pf", "mm", "tie", "bq",
    "boost", "facet", "facet.field", "facet.query", "facet.limit", "facet.mincount",
    "facet.prefix", "facet.range", "facet.range.start", "facet.range.end", "facet.range.gap",
    "group", "group.field", "group.limit", "stats", "stats.field", "cursorMark",
}  # fmt: skip
_NAME = re.compile(r"^(?!-)[\w.-]{1,255}$", re.ASCII)
_WRITES = {
    "all", "update", "schema-edit", "config-edit", "core-admin-edit", "collection-admin-edit",
    "security-edit",
}  # fmt: skip


def assert_read_only_parameters(parameters: dict[str, Any]) -> None:
    for name in parameters:
        if name not in _PARAMETERS:
            raise ReadOnlyViolation(f"the parameter {name} is not allowed")


class SolrSession(HttpSession):
    config: SolrConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        if self.config.password is not None and not self.config.username:
            raise ConfigurationError("a password needs a username")
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        if isinstance(data, dict) and isinstance(error := data.get("error"), dict):
            return str(error.get("msg", ""))[:500]
        return super()._error_message(data)[:500]  # from the web server in front of Solr's code

    def _status_error(self, status: int, data: Any) -> AdapterError:
        if status == 400 and self._error_message(data) == "Invalid SNI":
            return ConfigurationError(
                "Solr refuses this host name because its certificate does not contain it: "
                "connect by a name in the certificate.",
                native_code="400",
            )
        return super()._status_error(status, data)

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        query = urlencode({**(params or {}), "wt": "json"}, doseq=True)
        data = self._send("GET", f"/solr{path}?{query}")
        if not isinstance(data, dict):
            raise ConfigurationError("This server does not answer like Solr.")
        return data

    def search(
        self, collection: str, parameters: dict[str, Any] | None = None, *, rows: int = 10
    ) -> QueryResult:
        parameters = parameters or {"q": "*:*"}
        assert_read_only_parameters(parameters)
        answer = self._select(collection, parameters, max(0, min(rows, 1000)))
        found = answer["response"]
        columns = sorted({name for doc in found["docs"] for name in doc})
        return QueryResult(
            columns=columns,
            rows=[[doc.get(c) for c in columns] for doc in found["docs"]],
            truncated=found["numFound"] > len(found["docs"]),
        )

    def count(self, collection: str, parameters: dict[str, Any] | None = None) -> int:
        parameters = parameters or {"q": "*:*"}
        assert_read_only_parameters(parameters)
        return int(self._select(collection, parameters, 0)["response"]["numFound"])

    def _select(self, collection: str, parameters: dict[str, Any], rows: int) -> Any:
        if not _NAME.match(collection):
            raise QueryError("not a valid collection name")
        answer = self._get(
            f"/{quote(collection)}/select",
            {**parameters, "rows": rows, "timeAllowed": self._timeout * 1000},
        )
        if answer["responseHeader"].get("partialResults"):
            raise TimeoutExceeded("the search timed out")
        if "response" not in answer:
            raise QueryError("grouped answers hold no list of documents")
        return answer

    def _system(self) -> dict[str, Any]:
        data: dict[str, Any] = self._get("/admin/info/system")
        if "solr-spec-version" not in (data.get("lucene") or {}):
            raise ConfigurationError("This server is not Solr.")
        return data

    def server_info(self) -> ServerInfo:
        data = self._system()
        version = str(data["lucene"]["solr-spec-version"])
        return ServerInfo(
            engine="solr",
            version=version,
            version_tuple=parse_version(version),
            details={"mode": data.get("mode"), "ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._system()

    def _collections(self) -> tuple[bool, dict[str, Any], dict[str, str]]:
        """Whether this is SolrCloud, its collections (or cores) and its aliases."""
        if self._system().get("mode") == "solrcloud":
            cluster = self._get("/admin/collections", {"action": "CLUSTERSTATUS"})["cluster"]
            return True, cluster.get("collections") or {}, cluster.get("aliases") or {}
        cores = self._get("/admin/cores", {"action": "STATUS", "indexInfo": "false"})
        return False, cores["status"], {}

    def _lets_in(self, collection: str, endpoint: str) -> bool:
        """Solr checks the account before it looks at the request, which is empty."""
        try:
            self._send("POST", f"/solr/{quote(collection)}/{endpoint}?wt=json", "")
        except PermissionDenied:
            return False
        except QueryError:
            pass  # let in, then refused for being empty
        return True

    def check_permissions(self) -> PermissionReport:
        security = self._system().get("security") or {}
        held = _WRITES & set(security.get("permissions") or [])
        open_to_all = not security.get("authorizationPlugin")
        endpoints: list[str] | None = None
        if not held and not open_to_all:
            try:
                names = [n for n in self._collections()[1] if _NAME.match(n)]
            except PermissionDenied:
                names = []
            if names:
                endpoints = [
                    e for e in ("update", "schema", "config") if self._lets_in(names[0], e)
                ]
        writes = True if held or open_to_all else None if endpoints is None else bool(endpoints)
        if open_to_all:
            detail = "The server has no authorization: every account can change everything."
        elif held:
            detail = f"The account holds: {', '.join(sorted(held))}."
        elif endpoints is None:
            detail = "No write permission is reported; there is no collection to ask about."
        elif endpoints:
            detail = f"The account may call these endpoints: {', '.join(endpoints)}."
        else:
            detail = "The update, schema and configuration endpoints refuse this account."
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_permissions",
                granted=writes,
                detail=detail,
                remediation=(
                    "Use an account whose role holds only read permissions." if writes else None
                ),
            ),
        ]
        account = str(security.get("username") or "anonymous")
        return PermissionReport(account=account, can_write=writes, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        cloud, collections, aliases = self._collections()
        return discover_solr(
            self._get, builder, monitor, cloud=cloud, collections=collections, aliases=aliases
        )


class SolrAdapter(Adapter):
    info = AdapterInfo(
        id="solr",
        display_name="Apache Solr",
        family=DatabaseFamily.SEARCH,
        engine="solr",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["solr"],
        description="Apache Solr 9 and 10 over its HTTP API.",
        documentation_url="https://solr.apache.org/guide/",
    )
    config_model = SolrConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> SolrSession:
        assert isinstance(config, SolrConfig)
        session = SolrSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
