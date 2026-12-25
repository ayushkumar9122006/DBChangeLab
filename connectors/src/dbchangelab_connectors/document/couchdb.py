"""Apache CouchDB adapter over its HTTP API, with the standard library's client.

CouchDB has neither a read-only session nor a read-only role: every member of a database
may write unless a validation function refuses. Protection is this adapter, which sends only
GET requests and POST to ``_find`` and ``_explain``.
"""

from __future__ import annotations

import base64
import http.client
import json
import ssl
from typing import Any
from urllib.parse import quote, urlencode

from pydantic import Field

from dbchangelab_connectors.document.couchdb_discovery import CANONICALIZATION, discover_couchdb
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult, Session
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
    tls_context,
    tls_mode_field,
)
from dbchangelab_connectors.sdk.config import ConnectionConfig, SecretField, ui
from dbchangelab_connectors.sdk.errors import (
    AdapterError,
    AuthenticationFailed,
    ConfigurationError,
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    TlsError,
)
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

MAX_RESPONSE_BYTES = 32 * 1024 * 1024


class CouchDBConfig(ConnectionConfig):
    host: Host
    port: int = port_field(6984)
    database: str = Field(
        pattern=r"^[a-z][a-z0-9_$()+/-]*$",
        max_length=238,
        title="Database",
        json_schema_extra=ui("Connection", 30),
    )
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


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S, "One database on one node."),
    cap("connection.tls", S, "Client certificates are not configurable yet."),
    cap("connection.timeouts", S, "Limits each wait for the server."),
    cap(
        "connection.read_only_session",
        P,
        "CouchDB has no read-only session or role. Writes are prevented by the adapter, and by "
        "the server only when a validation function refuses the account.",
        conditions=[
            Condition(
                kind="configuration",
                value="validate_doc_update",
                description="A design document must refuse writes by this account.",
            )
        ],
    ),
    cap("connection.read_only_guard", S, "Only GET, _find and _explain requests are sent."),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Validation functions are found but not evaluated."),
    cap("query.read", S, "Mango selectors through _find."),
    cap(
        "metadata.discovery",
        P,
        "Design documents (views, filters, validation functions), Mango indexes and the "
        "database's members and admins. Replications are not read.",
    ),
    cap("metadata.sampling", S, "Field paths and JSON types from the first documents by id."),
    cap("schema.snapshot", P, "Not read in one consistent snapshot."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", U, "Only single-document operations are atomic."),
    cap("engine.transactional_ddl", U),
)


class CouchDBSession(Session):
    config: CouchDBConfig
    canonicalization_rules = CANONICALIZATION

    def __init__(
        self, adapter: Adapter, config: CouchDBConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        context.host_policy.check(config.host, config.port)
        if config.password is not None and not config.username:
            raise ConfigurationError("a password needs a username")
        self._timeout = min(config.operation_timeout_s, context.max_operation_timeout_s)
        self._headers = {"Accept": "application/json", "User-Agent": context.application_name}
        if config.username:
            password = config.password.get_secret_value() if config.password else ""
            token = base64.b64encode(f"{config.username}:{password}".encode()).decode()
            self._headers["Authorization"] = f"Basic {token}"
        tls = tls_context(config.tls_mode, config.ca_certificate)
        self._http: http.client.HTTPConnection = (
            http.client.HTTPSConnection(
                config.host, config.port, timeout=config.connect_timeout_s, context=tls
            )
            if tls
            else http.client.HTTPConnection(
                config.host, config.port, timeout=config.connect_timeout_s
            )
        )
        self._db = "/" + quote(config.database, safe="")
        try:
            self._connect()
        except (OSError, UnicodeError) as exc:
            raise self._broken(exc) from None

    def _connect(self) -> None:
        self._http.connect()
        self._http.sock.settimeout(self._timeout)

    def _broken(self, exc: Exception) -> AdapterError:
        self._http.close()
        kw: dict[str, Any] = {"native_class": type(exc).__name__}
        if isinstance(exc, ssl.SSLError):
            return TlsError("TLS handshake or certificate verification failed", **kw)
        if isinstance(exc, TimeoutError):
            return TimeoutExceeded("the server did not answer in time", **kw)
        return ConnectionFailed("could not reach the server", **kw)

    def _send(self, method: str, path: str, body: Any = None) -> Any:
        """One request; redirects are not followed. Outside tests call ``_read``."""
        payload = None if body is None else json.dumps(body)
        headers = self._headers | ({"Content-Type": "application/json"} if payload else {})
        try:
            if self._http.sock is None:  # the last answer closed the connection
                self._connect()
            self._http.request(method, path, payload, headers)
            response = self._http.getresponse()
            raw = response.read(MAX_RESPONSE_BYTES + 1)
        except (OSError, http.client.HTTPException) as exc:
            raise self._broken(exc) from None
        if len(raw) > MAX_RESPONSE_BYTES:
            self._http.close()
            raise QueryError("the answer is larger than the adapter accepts")
        try:
            data = json.loads(raw) if raw else None
        except ValueError:
            raise ConfigurationError("The server did not answer with JSON.") from None
        if response.status >= 300:
            reason = str(data.get("reason", "")) if isinstance(data, dict) else ""
            kw: dict[str, Any] = {"native_code": str(response.status)}
            if response.status == 401:
                raise AuthenticationFailed("authentication failed", **kw)
            if response.status == 403:
                raise PermissionDenied(reason or "not allowed", **kw)
            raise QueryError(reason or f"HTTP status {response.status}", **kw)
        return data

    def _read(self, path: str, params: dict[str, Any] | None = None, body: Any = None) -> Any:
        """``path`` is relative to the database."""
        if body is not None and path not in ("/_find", "/_explain"):
            raise ReadOnlyViolation("only _find and _explain requests may carry a body")
        query = "?" + urlencode(params) if params else ""
        return self._send("GET" if body is None else "POST", f"{self._db}{path}{query}", body)

    def get(self, path: str) -> Any:
        """A document or view of the database, e.g. ``orders:1`` or ``_design/x/_view/y``."""
        parts = path.split("/")
        if ".." in parts or "" in parts or (parts[0] not in ("_design", "_all_docs") and (
            path.startswith("_")
        )):  # fmt: skip
            raise ReadOnlyViolation("only documents and views can be read")
        if parts[0] == "_design" and len(parts) > 2 and parts[2] not in ("_view", "_info"):
            raise ReadOnlyViolation("update, show, list and rewrite functions are not called")
        return self._read("/" + "/".join(quote(p, safe="") for p in parts))

    def find(self, selector: dict[str, Any], *, limit: int = 100) -> QueryResult:
        limit = max(1, min(limit, 1000))
        docs = self._read("/_find", body={"selector": selector, "limit": limit + 1})["docs"]
        return QueryResult(
            columns=["_id", "document"],
            rows=[[d["_id"], d] for d in docs[:limit]],
            truncated=len(docs) > limit,
        )

    def server_info(self) -> ServerInfo:
        data = self._send("GET", "/")
        if not isinstance(data, dict) or "couchdb" not in data:
            raise ConfigurationError("This server is not CouchDB.")
        version = str(data["version"])
        return ServerInfo(
            engine="couchdb",
            version=version,
            version_tuple=parse_version(version),
            details={
                "vendor": data.get("vendor", {}).get("name"),
                "ssl": self.config.tls_mode is not TlsMode.DISABLE,
            },
        )

    def ping(self) -> None:
        self._read("")

    def check_permissions(self) -> PermissionReport:
        account = self._send("GET", "/_session")["userCtx"]
        admin = "_admin" in account["roles"]
        self._read("")  # refuses accounts that may not read the database
        rows = self._read(
            "/_all_docs",
            {"startkey": '"_design/"', "endkey": '"_design0"', "include_docs": "true"},
        )["rows"]
        validated = any("validate_doc_update" in r["doc"] for r in rows)
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and may read the database.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="server_admin",
                granted=admin,
                detail="A server administrator." if admin else "Not a server administrator.",
                remediation="Use a member of the database only." if admin else None,
            ),
            PermissionCheck(
                name="document_writes",
                granted=admin or not validated,
                detail=(
                    "Validation functions exist; they may or may not refuse this account."
                    if validated and not admin
                    else "The account can write documents."
                ),
                remediation=None if validated else "Add a validate_doc_update that refuses it.",
            ),
        ]
        return PermissionReport(
            account=account["name"] or "anonymous",
            can_write=True if admin or not validated else None,
            checks=checks,
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if self.config.tls_mode is TlsMode.DISABLE:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_couchdb(self._read, builder, monitor, self.config.database)

    def _close(self) -> None:
        self._http.close()


class CouchDBAdapter(Adapter):
    info = AdapterInfo(
        id="couchdb",
        display_name="Apache CouchDB",
        family=DatabaseFamily.DOCUMENT,
        engine="couchdb",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["mango"],
        description="CouchDB 3.4 over its HTTP API.",
        documentation_url="https://docs.couchdb.org/",
    )
    config_model = CouchDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> CouchDBSession:
        assert isinstance(config, CouchDBConfig)
        session = CouchDBSession(self, config, mode, context)
        try:
            session.server_info()
            session.ping()
        except Exception:
            session.close()
            raise
        return session
