"""Apache Pinot adapter over the HTTP API of its controller.

The adapter sends only GET requests and queries to ``/sql``. Pinot's SQL can write
(``INSERT INTO ... FROM FILE``), so the guard and the account's permissions matter.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field
from sqlglot import exp, parse_one

from dbchangelab_connectors.analytical.pinot_discovery import CANONICALIZATION, discover_pinot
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
    ConfigurationError,
    PermissionDenied,
    QueryError,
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


class PinotConfig(ConnectionConfig):
    host: Host
    port: int = port_field(9000)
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


class PinotSession(HttpSession, SqlSession):
    dialect = "trino"  # the nearest sqlglot has: ANSI quoting
    config: PinotConfig
    canonicalization_rules = CANONICALIZATION

    def _auth_headers(self) -> dict[str, str]:
        if self.config.password is not None and not self.config.username:
            raise ConfigurationError("a password needs a username")
        return basic_auth(self.config.username, self.config.password)

    def _error_message(self, data: Any) -> str:
        if isinstance(data, dict):
            return str(data.get("error") or "")[:500]
        return ""

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        if params:
            raise QueryError("Parameters are not supported for Pinot.")
        body = {"sql": sql, "queryOptions": f"timeoutMs={self._timeout * 1000}"}
        answer = self._send("POST", "/sql", body)
        if not isinstance(answer, dict):
            raise QueryError("Pinot's answer could not be read.")
        if failed := answer.get("exceptions"):
            code = failed[0].get("errorCode")
            message = str(failed[0].get("message", ""))[:500]
            if code in (240, 250, 400, 427) or "Timeout" in message.split("\n")[0]:
                raise TimeoutExceeded("the query exceeded its time limit", native_code=str(code))
            if code == 180:
                raise PermissionDenied(message, native_code=str(code))
            raise QueryError(message, native_code=str(code))
        table = answer.get("resultTable") or {}
        rows = table.get("rows") or []
        return QueryResult(
            columns=[str(c) for c in (table.get("dataSchema") or {}).get("columnNames", [])],
            rows=rows[:max_rows],
            truncated=len(rows) > max_rows,
        )

    def query(self, sql: str, params: Any = None, *, max_rows: int = 1000) -> QueryResult:
        refuse_table_functions(sql, self.dialect)
        # Without a limit Pinot answers ten rows and says nothing about the rest.
        if parse_one(sql, read=self.dialect).find(exp.Limit) is None:
            sql = f"{sql.rstrip().rstrip(';')}\nLIMIT {max(1, min(max_rows, 10_000)) + 1}"
        return super().query(sql, params, max_rows=max_rows)

    def check_contract(self, *args: Any, **kwargs: Any) -> Any:
        raise UnsupportedOperation("Data contracts are not run on Pinot: it has no EXISTS.")

    def _get(self, path: str) -> Any:
        return self._send("GET", path)

    def server_info(self) -> ServerInfo:
        data = self._get("/version")
        versions = (
            [v for k, v in data.items() if k.startswith("pinot-")] if isinstance(data, dict) else []
        )
        if not versions:
            raise ConfigurationError("This server is not a Pinot controller.")
        version = str(versions[0]).split("-")[0]
        return ServerInfo(
            engine="pinot",
            version=version,
            version_tuple=parse_version(version),
            details={"ssl": self._encrypted},
        )

    def ping(self) -> None:
        self._get("/tables")

    def check_permissions(self) -> PermissionReport:
        # Pinot does not tell an account its rights, and asking by trying would be a write.
        can_write = True if self.config.username is None else None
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
                detail="The server answers without an account: there is no authentication."
                if can_write
                else "Pinot does not tell an account its rights.",
                remediation="Use an account whose only permission is READ.",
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
        return discover_pinot(self._get, builder, monitor)


class PinotAdapter(Adapter):
    info = AdapterInfo(
        id="pinot",
        display_name="Apache Pinot",
        family=DatabaseFamily.ANALYTICAL,
        engine="pinot",
        driver=DriverInfo(package="http.client (Python standard library)", license="PSF-2.0"),
        query_languages=["sql"],
        description="Apache Pinot 1.3 over the HTTP API of its controller.",
        documentation_url="https://docs.pinot.apache.org/",
    )
    config_model = PinotConfig
    declared_capabilities = CapabilityProfile.build(
        cap("connection.basic", S, "Basic authentication or none."),
        cap("connection.tls", S, "Client certificates are not configurable yet."),
        cap("connection.timeouts", S),
        cap(
            "connection.read_only_session",
            P,
            "Pinot has no read-only session: the account's permissions and the adapter keep "
            "a connection read-only.",
        ),
        cap("connection.read_only_guard", S, "Also refuses table functions."),
        cap("server.version", S),
        cap("server.health", S),
        cap("permissions.probe", P, "Pinot does not tell an account its rights."),
        cap("query.read", S, "The single-stage engine's SQL."),
        cap(
            "metadata.discovery",
            P,
            "Tables, their settings and indexes, and schema columns, of the default database.",
        ),
        cap("schema.snapshot", P, "Not read in one consistent snapshot."),
        cap("schema.fingerprint", S),
        cap("schema.diff", S),
        cap("engine.transactions", U),
        cap("engine.transactional_ddl", U),
    )

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> PinotSession:
        assert isinstance(config, PinotConfig)
        session = PinotSession(self, config, mode, context)
        try:
            session.server_info()
            session.ping()
        except Exception:
            session.close()
            raise
        return session
