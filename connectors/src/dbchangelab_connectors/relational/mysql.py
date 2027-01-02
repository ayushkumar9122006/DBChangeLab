"""MySQL adapter (PyMySQL, pure Python).

Read-only protection: ``SET SESSION TRANSACTION READ ONLY`` at connect (verified
against MySQL 8.0/8.4 to reject DML, DDL and temporary tables with error 1792), plus
the sqlglot read-only guard. MariaDB and managed variants are not yet verified.
"""

from __future__ import annotations

import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from typing import Any

from pydantic import Field

from dbchangelab_connectors.relational import mysql_experiment, mysql_workload
from dbchangelab_connectors.relational.base import SqlSession, to_result
from dbchangelab_connectors.relational.mysql_discovery import (
    CANONICALIZATION,
    Fetch,
    discover_mysql,
)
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
    ClientCertificateFields,
    Host,
    Pem,
    pem_field,
    port_field,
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
    UnsupportedOperation,
)
from dbchangelab_connectors.sdk.experiment import ExperimentResult, ExperimentSpec, Monitor
from dbchangelab_connectors.sdk.files import PrivateTempFiles
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder
from dbchangelab_connectors.sdk.policy import AdapterContext
from dbchangelab_connectors.sdk.rehearsal import (
    RehearsalContract,
    RehearsalResult,
    RehearsalSpec,
)
from dbchangelab_connectors.sdk.tunnel import SshTunnel, SshTunnelFields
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
from dbchangelab_connectors.sdk.workload import (
    PlanReport,
    WorkloadData,
    check_explainable,
    mysql_plan,
)


class MySQLSslMode(StrEnum):
    DISABLED = "disabled"
    PREFERRED = "preferred"
    REQUIRED = "required"
    VERIFY_CA = "verify_ca"
    VERIFY_IDENTITY = "verify_identity"


class MySQLConfig(ClientCertificateFields, SshTunnelFields):
    host: Host
    port: int = port_field(3306)
    database: str | None = Field(
        None, max_length=64, title="Default database", json_schema_extra=ui("Connection", 30)
    )
    username: str = Field(
        min_length=1, max_length=255, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    ssl_mode: MySQLSslMode = Field(
        MySQLSslMode.VERIFY_IDENTITY,
        title="TLS mode",
        description="verify_identity is recommended. 'required' encrypts without verifying "
        "the server; 'preferred' and 'disabled' may send data unencrypted.",
        json_schema_extra=ui("TLS", 10),
    )
    ca_certificate: Pem = pem_field()
    statement_timeout_s: int = Field(
        30, ge=1, le=600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )


_CAPS = CapabilityProfile.build(
    cap("contracts.execute", S),
    cap(
        "experiment.isolation",
        P,
        "Copies tables, rows and views to a disposable database. The account must only be able "
        "to change databases named dbcl_exp_...; triggers, routines and events are not copied.",
    ),
    cap("failure.injection", P, "Interrupted change and lock timeout, on a copy."),
    cap("workload.capture", P, "Query statistics need performance_schema and SELECT on it."),
    cap("plan.explain", S, "SELECT only; never ANALYZE."),
    cap("index.analysis", S),
    cap(
        "change.parse",
        P,
        "Common DDL forms are read statically; other statements are reported as not analysed.",
    ),
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates are supported."),
    cap(
        "connection.timeouts",
        S,
        "The server-side limit (max_execution_time) applies to SELECT only; other "
        "statements are bounded by the client read timeout.",
    ),
    cap(
        "connection.read_only_session",
        S,
        "Verified on MySQL 8.0 and 8.4 only (MariaDB not yet verified).",
    ),
    cap(
        "connection.read_only_guard",
        S,
        "Side effects of stored functions called from SELECT cannot be detected statically; "
        "the read-only session rejects them.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Privileges granted through roles are reported but not expanded."),
    cap("query.read", S),
    cap(
        "metadata.discovery",
        P,
        "Databases, tables (with partitioning), views, columns, indexes (including primary "
        "and unique keys), foreign keys, CHECK constraints, procedures, functions, triggers "
        "and events. information_schema only shows objects the account has privileges on; "
        "missing privileges are reported with each snapshot. MariaDB has its own connector.",
        conditions=[
            Condition(
                kind="privilege",
                value="SHOW VIEW, SHOW_ROUTINE, TRIGGER, EVENT",
                description="Needed to see view and routine bodies, triggers and events.",
            )
        ],
    ),
    cap(
        "schema.snapshot",
        P,
        "The data dictionary is not read in one consistent snapshot.",
    ),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap(
        "engine.transactions",
        S,
        "Only for transactional storage engines (InnoDB); "
        "MyISAM and MEMORY tables ignore rollback.",
    ),
    cap(
        "engine.transactional_ddl",
        U,
        "DDL causes an implicit commit and cannot be rolled back (MySQL 8 DDL is atomic "
        "per statement only).",
    ),
)

_WRITE_PRIVS = {
    "ALL PRIVILEGES",
    "INSERT",
    "UPDATE",
    "DELETE",
    "CREATE",
    "DROP",
    "ALTER",
    "INDEX",
    "CREATE VIEW",
    "CREATE ROUTINE",
    "ALTER ROUTINE",
    "TRIGGER",
    "EVENT",
    "SUPER",
    "CREATE USER",
    "FILE",
    "REFERENCES",
    "CREATE TABLESPACE",
    "SHUTDOWN",
    "GRANT OPTION",
    "LOCK TABLES",
    "RELOAD",
}
_GRANT_RE = re.compile(r"^GRANT (?P<privs>.+?) ON (?P<on>\S+) TO ", re.IGNORECASE)
_ROLE_RE = re.compile(r"^GRANT [`'].+ TO ", re.IGNORECASE)


def _map_error(exc: Exception) -> AdapterError:
    args: tuple[Any, ...] = tuple(getattr(exc, "args", ()))
    code = args[0] if args and isinstance(args[0], int) else None
    msg = str(args[1]) if len(args) > 1 else str(exc)
    kw: dict[str, Any] = {
        "native_class": type(exc).__name__,
        "native_code": str(code) if code is not None else None,
    }
    if code == 1045:
        return AuthenticationFailed(msg, **kw)
    if code == 1792:
        return ReadOnlyViolation(msg, **kw)
    if code in (3024, 1969):
        return TimeoutExceeded("statement timeout exceeded", **kw)
    if code in (1044, 1142, 1143, 1227, 1370):
        return PermissionDenied(msg, **kw)
    if code in (2013,) and "timed out" in msg.lower():
        return TimeoutExceeded("read timeout exceeded", **kw)
    if code in {2003, 2013, 2006}:
        lower = msg.lower()
        if "ssl" in lower or "certificate" in lower or "tls" in lower:
            return TlsError(msg, **kw)
        if "timed out" in lower:
            return TimeoutExceeded("connect timeout exceeded", **kw)
        return ConnectionFailed(msg, **kw)
    if code is None and ("ssl" in msg.lower() or "certificate" in msg.lower()):
        return TlsError(msg, **kw)
    if code is None:
        return ConnectionFailed(msg, **kw)
    return QueryError(msg, **kw)


def _tls_arguments(config: MySQLConfig, files: PrivateTempFiles) -> dict[str, Any]:
    out: dict[str, Any] = {}
    mode_ = config.ssl_mode
    verified = mode_ in (MySQLSslMode.VERIFY_CA, MySQLSslMode.VERIFY_IDENTITY)
    if verified and not config.ca_certificate:
        raise ConfigurationError(f"ssl_mode {mode_.value} needs a CA certificate")
    pem = config.client_pem()
    if pem and not verified and mode_ is not MySQLSslMode.REQUIRED:
        raise ConfigurationError(f"ssl_mode {mode_.value} sends no client certificate")
    certificate: dict[str, str] = {}
    if pem:
        certificate = {
            "cert": files.write("client.pem", pem[0]),
            "key": files.write("client.key", pem[1]),
        }
    if mode_ is MySQLSslMode.DISABLED:
        out["ssl_disabled"] = True
    elif mode_ is MySQLSslMode.REQUIRED:
        out["ssl"] = {"check_hostname": False, **certificate}
    elif verified and config.ca_certificate:
        out["ssl_ca"] = files.write("ca.pem", config.ca_certificate)
        out["ssl_verify_cert"] = True
        out["ssl_verify_identity"] = mode_ is MySQLSslMode.VERIFY_IDENTITY
        out.update({f"ssl_{k}": v for k, v in certificate.items()})
    return out


class MySQLSession(SqlSession):
    dialect = "mysql"
    config: MySQLConfig
    init_command = "SET SESSION TRANSACTION READ ONLY"

    def __init__(
        self, adapter: Adapter, config: MySQLConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import pymysql

        self._files = PrivateTempFiles()
        self._timeout_s = min(config.statement_timeout_s, context.max_operation_timeout_s)
        kwargs: dict[str, Any] = {
            "host": config.host,
            "port": config.port,
            "user": config.username,
            "database": config.database,
            "connect_timeout": config.connect_timeout_s,
            "read_timeout": self._timeout_s + 5,
            "write_timeout": self._timeout_s + 5,
            "autocommit": True,
            "charset": "utf8mb4",
            "init_command": self.init_command,
            "program_name": context.application_name,
            "local_infile": False,
        }
        if config.password is not None:
            kwargs["password"] = config.password.get_secret_value()
        kwargs |= _tls_arguments(config, self._files)
        try:
            if config.ssh_host:
                tunnel = SshTunnel(config, context)
                self._files.on_cleanup(tunnel.close)
                # Keeping the database's own name lets its certificate be checked.
                self._conn = pymysql.connect(**kwargs, defer_connect=True)
                self._conn.connect(socket.create_connection(("127.0.0.1", tunnel.port)))
            else:
                context.host_policy.check(config.host, config.port)
                self._conn = pymysql.connect(**kwargs)
        except AdapterError:
            self._files.cleanup()
            raise
        except (pymysql.Error, OSError) as exc:
            self._files.cleanup()
            raise _map_error(exc) from None
        try:
            self._flavour = self._detect_flavour()
            var = "max_statement_time" if self._flavour == "mariadb" else "max_execution_time"
            value = self._timeout_s if self._flavour == "mariadb" else self._timeout_s * 1000
            with self._conn.cursor() as cur:
                cur.execute(f"SET SESSION {var} = %s", (value,))
        except (pymysql.Error, OSError) as exc:
            self.close()
            raise _map_error(exc) from None

    def _detect_flavour(self) -> str | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            row = cur.fetchone()
        version = str(row[0]) if row else ""
        return "mariadb" if "mariadb" in version.lower() else None

    def collect_workload(self) -> WorkloadData:
        return mysql_workload.collect(self)

    def explain(self, sql: str) -> PlanReport:
        statement = check_explainable(sql, "mysql")
        result = self._run_read(f"EXPLAIN FORMAT=JSON {statement}", None, 1)
        return mysql_plan(result.rows[0][0])

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        import pymysql

        try:
            with self._conn.cursor() as cur:
                cur.execute(sql, params)
                return to_result(cur, max_rows)
        except (pymysql.Error, OSError) as exc:
            raise _map_error(exc) from None

    def _one(self, sql: str) -> list[Any]:
        return self._run_read(sql, None, 1).rows[0]

    def server_info(self) -> ServerInfo:
        version, comment = self._one("SELECT VERSION(), @@version_comment")
        read_only = self._session_read_only()
        cipher = self._run_read("SHOW SESSION STATUS LIKE 'Ssl_cipher'", None, 1).rows
        flavour = self._flavour
        try:
            aurora = self._run_read("SELECT AURORA_VERSION()", None, 1).rows
            if aurora:
                flavour = "aurora"
        except AdapterError:
            pass
        return ServerInfo(
            engine="mysql",
            version=str(version).split("-")[0],
            version_tuple=parse_version(str(version)),
            flavour=flavour,
            details={
                "version_comment": comment,
                "session_read_only": bool(read_only),
                "ssl": bool(cipher and cipher[0][1]),
                "ssl_cipher": cipher[0][1] if cipher else None,
            },
        )

    def _session_read_only(self) -> bool:
        return bool(self._one("SELECT @@session.transaction_read_only")[0])

    def ping(self) -> None:
        self._run_read("SELECT 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        account = str(self._one("SELECT CURRENT_USER()")[0])
        grants = [str(r[0]) for r in self._run_read("SHOW GRANTS", None, 500).rows]
        write: set[str] = set()
        roles = False
        for line in grants:
            if _ROLE_RE.match(line) and " ON " not in line.upper().split(" TO ")[0]:
                roles = True
                continue
            m = _GRANT_RE.match(line)
            if not m:
                continue
            privs = {p.strip().upper() for p in m.group("privs").split(",")}
            privs = {re.sub(r"\s*\(.*\)$", "", p) for p in privs}
            write |= privs & _WRITE_PRIVS
            if line.upper().rstrip().endswith("WITH GRANT OPTION"):
                write.add("GRANT OPTION")
        perf = True
        try:
            self._run_read(
                "SELECT 1 FROM performance_schema.events_statements_summary_by_digest LIMIT 1",
                None,
                1,
            )
        except PermissionDenied:
            perf = False
        except AdapterError:
            perf = False
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="write_privileges",
                granted=bool(write),
                detail=(
                    f"Write or administrative privileges: {', '.join(sorted(write))}."
                    if write
                    else "No write privileges in direct grants."
                ),
                remediation="Grant only SELECT (and SHOW VIEW)." if write else None,
            ),
            PermissionCheck(
                name="performance_schema",
                granted=perf,
                detail="Needed to read statement digests for workload analysis.",
                required_for=["workload.capture"],
                remediation=None if perf else "GRANT SELECT ON performance_schema.* TO the user.",
            ),
        ]
        warnings = []
        if roles:
            checks.append(
                PermissionCheck(
                    name="role_privileges",
                    granted=None,
                    detail="The account has roles; their privileges are not expanded.",
                )
            )
            warnings.append("Privileges granted through roles were not evaluated.")
        can_write: bool | None = True if write else (None if roles else False)
        return PermissionReport(
            account=account, can_write=can_write, checks=checks, warnings=warnings
        )

    def probe_capabilities(self) -> CapabilityProfile:
        profile = super().probe_capabilities()
        info = self.server_info()
        if not info.details.get("ssl"):
            profile = profile.with_override(
                cap(
                    "connection.tls",
                    P,
                    "This connection is not encrypted.",
                    conditions=[
                        Condition(
                            kind="configuration",
                            value="ssl_mode",
                            description="Server or ssl_mode does not use TLS.",
                        )
                    ],
                )
            )
        if info.flavour == "mariadb":
            for key in ("metadata.discovery", "schema.snapshot", "schema.fingerprint"):
                profile = profile.with_override(
                    cap(key, U, "This server is MariaDB: use the MariaDB connector.")
                )
            profile = profile.with_override(
                cap(
                    "connection.read_only_session",
                    P,
                    "MariaDB read-only session behaviour is not yet verified by the conformance "
                    "suite.",
                )
            )
        return profile

    canonicalization_rules = CANONICALIZATION

    @contextmanager
    def _catalog(self) -> Iterator[Fetch]:
        import pymysql
        import pymysql.cursors

        try:
            with self._conn.cursor(pymysql.cursors.DictCursor) as cur:

                def fetch(sql: str, params: tuple[Any, ...] | None) -> list[dict[str, Any]]:
                    cur.execute(sql, params)
                    # information_schema returns upper-case names for unaliased columns
                    return [{k.lower(): v for k, v in r.items()} for r in cur.fetchall()]

                yield fetch
        except (pymysql.Error, OSError) as exc:
            raise _map_error(exc) from None

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        info = self.server_info()
        if info.flavour == "mariadb":
            raise UnsupportedOperation("This server is MariaDB: use the MariaDB connector.")
        with self._catalog() as fetch:
            return discover_mysql(
                fetch,
                builder,
                monitor,
                default_database=self.config.database,
                version=info.version_tuple,
            )

    def _close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: S110 - closing a broken socket must not raise
            pass
        finally:
            self._files.cleanup()


class MySQLAdapter(Adapter):
    info = AdapterInfo(
        id="mysql",
        display_name="MySQL",
        family=DatabaseFamily.RELATIONAL,
        engine="mysql",
        driver=DriverInfo(package="PyMySQL", license="MIT"),
        query_languages=["sql"],
        description="MySQL 8.0 and 8.4 via PyMySQL.",
        documentation_url="https://dev.mysql.com/doc/",
    )
    config_model = MySQLConfig
    declared_capabilities = _CAPS

    def run_rehearsal(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: RehearsalSpec,
        contracts: list[RehearsalContract],
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[RehearsalResult, list[str]]:
        assert isinstance(config, MySQLConfig)
        return mysql_experiment.rehearse(
            self, config, context, spec, contracts, monitor,
            sandbox_name=sandbox_name, leftovers=leftovers, max_bytes=max_bytes,
        )  # fmt: skip

    def run_experiment(
        self,
        config: ConnectionConfig,
        context: AdapterContext,
        spec: ExperimentSpec,
        monitor: Monitor,
        *,
        sandbox_name: str,
        leftovers: list[str],
        max_bytes: int,
    ) -> tuple[ExperimentResult, list[str]]:
        assert isinstance(config, MySQLConfig)
        return mysql_experiment.run(
            self, config, context, spec, monitor,
            sandbox_name=sandbox_name, leftovers=leftovers, max_bytes=max_bytes,
        )  # fmt: skip

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> MySQLSession:
        assert isinstance(config, MySQLConfig)
        return MySQLSession(self, config, mode, context)
