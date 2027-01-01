"""Apache Druid adapter over its HTTP API (the router, or the broker for queries only).

Queries go to the native SQL endpoint, which cannot write: ingestion is a separate task API
that the adapter never calls.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from pydantic import Field

from dbchangelab_connectors.analytical.druid_discovery import CANONICALIZATION, discover_druid
from dbchangelab_connectors.analytical.trino import refuse_table_functions
from dbchangelab_connectors.relational.base import SqlSession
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
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    UnsupportedOperation,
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

SECURITY = "/proxy/coordinator/druid-ext/basic-security/authorization"


class DruidConfig(ConnectionConfig):
    host: Host
    port: int = port_field(8888)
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


class DruidSession(HttpSession, SqlSession):
    dialect = "druid"
    config: DruidConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        if self.config.password is not None and not self.config.username:
            raise ConfigurationError("a password needs a username")
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        if isinstance(data, dict):
            return str(data.get("errorMessage") or data.get("error") or "")[:500]
        return ""

    def _status_error(self, status: int, data: Any) -> AdapterError:
        if isinstance(data, dict) and data.get("category") == "TIMEOUT":
            return TimeoutExceeded("the query exceeded its time limit", native_code=str(status))
        if "operations are not supported by requested SQL engine" in self._error_message(data):
            return ReadOnlyViolation("Druid's native SQL endpoint cannot write")
        return super()._status_error(status, data)

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        if params:
            raise QueryError("Parameters are not supported for Druid.")
        body = {
            "query": sql,
            "resultFormat": "array",
            "header": True,
            "context": {"timeout": self._timeout * 1000, "sqlOuterLimit": max_rows + 1},
        }
        answer = self._send("POST", "/druid/v2/sql", body)
        if not isinstance(answer, list) or not answer:
            raise QueryError("Druid's answer could not be read.")
        rows = answer[1:]
        return QueryResult(
            columns=[str(c) for c in answer[0]],
            rows=rows[:max_rows],
            truncated=len(rows) > max_rows,
        )

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        refuse_table_functions(sql, self.dialect)
        return super().query(sql, params, max_rows=max_rows)

    def check_contract(self, *args: Any, **kwargs: Any) -> Any:
        raise UnsupportedOperation("Data contracts are not run on Druid: it has no EXISTS.")

    def _fetch(self, sql: str) -> list[dict[str, Any]]:
        result = self._run_read(sql, None, 200_000)
        if result.truncated:
            raise QueryError("the cluster has more objects than the adapter reads")
        return [dict(zip(result.columns, row, strict=True)) for row in result.rows]

    def _get(self, path: str) -> Any:
        return self._send("GET", path)

    def server_info(self) -> ServerInfo:
        data = self._get("/status")
        if not isinstance(data, dict) or "version" not in data or "modules" not in data:
            raise ConfigurationError("This server is not Druid.")
        version = str(data["version"])
        modules = {str(m.get("artifact")) for m in data["modules"]}
        return ServerInfo(
            engine="druid",
            version=version,
            version_tuple=parse_version(version),
            details={"basic_security": "druid-basic-security" in modules, "ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._run_read("SELECT 1", None, 1)

    def _may_write(self) -> bool | None:
        """From the account's own roles, which only accounts allowed to see security can read."""
        user = self.config.username
        if user is None:
            return True  # the server answers without an account: there is no authentication
        if not self.server_info().details["basic_security"]:
            return None
        try:
            authorizers = self._get(f"{SECURITY}/loadStatus")
            for name in authorizers:
                path = f"{SECURITY}/db/{quote(str(name), safe='')}/users/{quote(user, safe='')}"
                found = self._get(path + "?full")
                return any(
                    permission["resourceAction"]["action"] == "WRITE"
                    for role in found.get("roles", [])
                    for permission in role.get("permissions", [])
                )
        except (PermissionDenied, QueryError):
            return None
        return None

    def check_permissions(self) -> PermissionReport:
        can_write = self._may_write()
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=can_write,
                detail={
                    True: "The account may change data or settings (or there is no "
                    "authentication).",
                    False: "The account's roles only read.",
                    None: "The account may not see its roles, so its rights are unknown.",
                }[can_write],
                remediation="Give the account read permissions only." if can_write else None,
            ),
        ]
        return PermissionReport(account=self.config.username, can_write=can_write, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self._encrypted:
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        return discover_druid(self._fetch, self._get, builder, monitor)


class DruidAdapter(Adapter):
    info = AdapterInfo(
        id="druid",
        display_name="Apache Druid",
        family=DatabaseFamily.ANALYTICAL,
        engine="druid",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["sql"],
        description="Apache Druid 34 over the HTTP API of its router.",
        documentation_url="https://druid.apache.org/docs/latest/",
    )
    config_model = DruidConfig
    declared_capabilities = CapabilityProfile.build(
        cap("connection.basic", S, "Basic authentication or none."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap("connection.read_only_session", S, "The native SQL endpoint cannot write."),
        cap("connection.read_only_guard", S, "Also refuses table functions."),
        cap("server.version", S),
        cap("server.health", S),
        cap(
            "permissions.probe",
            P,
            "Read from the roles of druid-basic-security, when the account may see them.",
        ),
        cap("query.read", S),
        cap(
            "metadata.discovery",
            P,
            "Datasources, lookups, columns, retention rules, compaction settings and "
            "supervisors. A datasource without loaded data is not listed.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", U),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> DruidSession:
        assert isinstance(config, DruidConfig)
        session = DruidSession(self, config, mode, context)
        try:
            session.server_info()
            session.ping()
        except Exception:
            session.close()
            raise
        return session
