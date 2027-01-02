"""PostgreSQL adapter (psycopg 3).

Read-only protection, in layers:
1. ``default_transaction_read_only=on`` set as a startup option, and every statement
   runs in ``BEGIN READ ONLY`` (server-enforced);
2. the sqlglot read-only guard for caller-supplied SQL (client-side).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from typing import Any, ClassVar

from pydantic import Field, field_validator

from dbchangelab_connectors.relational import postgresql_experiment, postgresql_workload
from dbchangelab_connectors.relational.base import SqlSession, to_result
from dbchangelab_connectors.relational.postgresql_discovery import (
    CANONICALIZATION,
    Fetch,
    discover_postgres,
)
from dbchangelab_connectors.sdk.adapter import Adapter, QueryResult
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    Condition,
    P,
    S,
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
    ConnectionFailed,
    PermissionDenied,
    QueryError,
    ReadOnlyViolation,
    TimeoutExceeded,
    TlsError,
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
    postgres_plan,
)


class SslMode(StrEnum):
    DISABLE = "disable"
    PREFER = "prefer"
    REQUIRE = "require"
    VERIFY_CA = "verify-ca"
    VERIFY_FULL = "verify-full"


class PostgresConfig(ClientCertificateFields, SshTunnelFields):
    host: Host
    port: int = port_field(5432)
    database: str = Field(
        min_length=1, max_length=63, title="Database", json_schema_extra=ui("Connection", 30)
    )
    username: str = Field(
        min_length=1, max_length=63, title="Username", json_schema_extra=ui("Authentication", 10)
    )
    password: SecretField | None = Field(
        None, title="Password", json_schema_extra=ui("Authentication", 20)
    )
    sslmode: SslMode = Field(
        SslMode.VERIFY_FULL,
        title="TLS mode",
        description="verify-full is recommended; 'prefer' and 'disable' send credentials "
        "and data unencrypted when the server does not use TLS.",
        json_schema_extra=ui("TLS", 10),
    )
    ca_certificate: Pem = pem_field()
    statement_timeout_s: int = Field(
        30, ge=1, le=600, title="Statement timeout (s)", json_schema_extra=ui("Advanced", 10)
    )

    @field_validator("database", "username")
    @classmethod
    def _no_nul(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("invalid character")
        return v


_CAPS = CapabilityProfile.build(
    cap("contracts.execute", S),
    cap(
        "experiment.isolation",
        P,
        "Clones the connection's database: the account must own it and not be a superuser.",
    ),
    cap("failure.injection", P, "Interrupted change and lock timeout, on a copy."),
    cap("workload.capture", P, "Query statistics need the pg_stat_statements extension."),
    cap("plan.explain", S, "SELECT only; never ANALYZE."),
    cap("index.analysis", S),
    cap(
        "change.parse",
        P,
        "Common DDL forms are read statically; other statements are reported as not analysed.",
    ),
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates are supported."),
    cap("connection.timeouts", S),
    cap(
        "connection.read_only_session",
        S,
        "Read-only transactions still allow writes to temporary tables and side effects "
        "of functions that bypass the transaction (e.g. dblink to another server).",
    ),
    cap(
        "connection.read_only_guard",
        S,
        "Side effects of user-defined functions called from SELECT cannot be detected "
        "statically; the server-side read-only transaction rejects them.",
    ),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S),
    cap("query.read", S),
    cap(
        "metadata.discovery",
        S,
        "Schemas, extensions, types (enum, domain, composite, range), tables, partitioned "
        "and foreign tables, views, materialized views, columns, indexes, constraints, "
        "sequences, functions, procedures, aggregates, triggers, event triggers and "
        "row-level security policies. Objects owned by extensions are summarised by the "
        "extension.",
    ),
    cap("schema.snapshot", S, "Read in one REPEATABLE READ transaction (consistent)."),
    cap(
        "schema.fingerprint",
        S,
        "Definitions are rendered by the server; fingerprints are comparable between "
        "servers of the same major version.",
    ),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap(
        "engine.transactional_ddl",
        S,
        "Some commands cannot run inside a transaction block, e.g. CREATE INDEX "
        "CONCURRENTLY, VACUUM and ALTER SYSTEM.",
    ),
)

_WRITE_ON_TABLES = """
select exists (
  select 1 from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace
  where c.relkind in ('r', 'p', 'v', 'm', 'f')
    and n.nspname not in ('pg_catalog', 'information_schema') and n.nspname not like 'pg_toast%'
    and (has_table_privilege(c.oid, 'INSERT') or has_table_privilege(c.oid, 'UPDATE')
         or has_table_privilege(c.oid, 'DELETE') or has_table_privilege(c.oid, 'TRUNCATE'))
)"""
_CREATE_IN_SCHEMA = """
select coalesce(string_agg(quote_ident(n.nspname), ', ' order by n.nspname), '')
from pg_catalog.pg_namespace n
where n.nspname not like 'pg\\_%' and n.nspname <> 'information_schema'
  and has_schema_privilege(n.oid, 'CREATE')"""


def _map_error(exc: Exception) -> AdapterError:
    import psycopg

    sqlstate = getattr(exc, "sqlstate", None)
    text = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    kw: dict[str, Any] = {"native_class": type(exc).__name__, "sqlstate": sqlstate}
    if sqlstate in ("28P01", "28000"):
        return AuthenticationFailed(text, **kw)
    if sqlstate == "57014":
        return TimeoutExceeded("statement timeout exceeded", **kw)
    if sqlstate == "25006":
        return ReadOnlyViolation(text, **kw)
    if sqlstate == "42501":
        return PermissionDenied(text, **kw)
    if isinstance(exc, psycopg.OperationalError) and sqlstate is None:
        lower = text.lower()
        if "password authentication failed" in lower or "no password supplied" in lower:
            return AuthenticationFailed(text, **kw)
        if "ssl" in lower or "certificate" in lower or "server does not support" in lower:
            return TlsError(text, **kw)
        if "timeout expired" in lower:
            return TimeoutExceeded("connect timeout exceeded", **kw)
        return ConnectionFailed(text, **kw)
    return QueryError(text, **kw)


def _connection_arguments(
    config: PostgresConfig, context: AdapterContext, files: PrivateTempFiles
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "host": config.host,
        "port": config.port,
        "dbname": config.database,
        "user": config.username,
        "sslmode": config.sslmode.value,
        "connect_timeout": config.connect_timeout_s,
        "application_name": context.application_name,
    }
    if config.ssh_host:
        tunnel = SshTunnel(config, context)
        files.on_cleanup(tunnel.close)
        # libpq connects to hostaddr and still checks the certificate against host.
        kwargs["hostaddr"], kwargs["port"] = "127.0.0.1", tunnel.port
    else:
        context.host_policy.check(config.host, config.port)
    if config.password is not None:
        kwargs["password"] = config.password.get_secret_value()
    if pem := config.client_pem():
        kwargs["sslcert"] = files.write("client.pem", pem[0])
        kwargs["sslkey"] = files.write("client.key", pem[1])
    if config.ca_certificate:
        kwargs["sslrootcert"] = files.write("ca.pem", config.ca_certificate)
    elif config.sslmode in (SslMode.VERIFY_CA, SslMode.VERIFY_FULL):
        kwargs["sslrootcert"] = "system"
    return kwargs


class PostgresSession(SqlSession):
    dialect = "postgres"
    config: PostgresConfig

    def __init__(
        self, adapter: Adapter, config: PostgresConfig, mode: AccessMode, context: AdapterContext
    ) -> None:
        super().__init__(adapter, config, mode, context)
        import psycopg

        self._files = PrivateTempFiles()
        timeout_ms = min(config.statement_timeout_s, context.max_operation_timeout_s) * 1000
        kwargs = _connection_arguments(config, context, self._files)
        kwargs["options"] = (
            f"-c default_transaction_read_only=on -c statement_timeout={timeout_ms} "
            f"-c lock_timeout={min(timeout_ms, 5000)} "
            f"-c idle_in_transaction_session_timeout={timeout_ms * 2}"
        )
        kwargs["autocommit"] = True
        try:
            self._conn = psycopg.connect(**kwargs)
            self._conn.read_only = True
        except AdapterError:
            self._files.cleanup()
            raise
        except psycopg.Error as exc:
            self._files.cleanup()
            raise _map_error(exc) from None

    def collect_workload(self) -> WorkloadData:
        return postgresql_workload.collect(self)

    def explain(self, sql: str) -> PlanReport:
        statement = check_explainable(sql, "postgres")
        result = self._run_read(f"EXPLAIN (FORMAT JSON) {statement}", None, 1)
        return postgres_plan(result.rows[0][0])

    def _run_read(self, sql: str, params: Any, max_rows: int) -> QueryResult:
        import psycopg

        try:
            with self._conn.transaction(), self._conn.cursor() as cur:
                cur.execute(sql, params)
                return to_result(cur, max_rows)
        except psycopg.Error as exc:
            raise _map_error(exc) from None

    canonicalization_rules: ClassVar[tuple[str, ...]] = CANONICALIZATION

    @contextmanager
    def _catalog(self) -> Iterator[Fetch]:
        """One consistent REPEATABLE READ, read-only transaction for catalog reads."""
        import psycopg
        from psycopg.rows import dict_row

        self._conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
        try:
            with self._conn.transaction(), self._conn.cursor(row_factory=dict_row) as cur:

                def fetch(sql: str, params: dict[str, Any] | None) -> list[dict[str, Any]]:
                    cur.execute(sql, params)
                    return cur.fetchall()

                yield fetch
        except psycopg.Error as exc:
            raise _map_error(exc) from None
        finally:
            self._conn.isolation_level = None

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        with self._catalog() as fetch:
            return discover_postgres(fetch, builder, monitor)

    def _one(self, sql: str) -> list[Any]:
        result = self._run_read(sql, None, 1)
        return result.rows[0]

    def server_info(self) -> ServerInfo:
        version, num, recovery, ssl = self._one(
            "select version(), current_setting('server_version_num')::int, pg_is_in_recovery(),"
            " coalesce((select ssl from pg_stat_ssl where pid = pg_backend_pid()), false)"
        )
        short = self._one("show server_version")[0]
        flavour = None
        if self._one("select exists(select 1 from pg_proc where proname = 'aurora_version')")[0]:
            flavour = "aurora"
        return ServerInfo(
            engine="postgresql",
            version=str(short),
            version_tuple=parse_version(str(short)),
            flavour=flavour,
            details={
                "version_string": version,
                "server_version_num": num,
                "in_recovery": recovery,
                "ssl": ssl,
            },
        )

    def ping(self) -> None:
        self._run_read("select 1", None, 1)

    def check_permissions(self) -> PermissionReport:
        user, superuser, createrole, createdb, bypassrls = self._one(
            "select current_user, rolsuper, rolcreaterole, rolcreatedb, rolbypassrls "
            "from pg_roles where rolname = current_user"
        )
        db_owner = self._one(
            "select pg_get_userbyid(datdba) = current_user from pg_database "
            "where datname = current_database()"
        )[0]
        table_write = self._one(_WRITE_ON_TABLES)[0]
        create_schemas = self._one(_CREATE_IN_SCHEMA)[0]
        monitor = self._one("select pg_has_role(current_user, 'pg_read_all_stats', 'member')")[0]
        pgss = self._one(
            "select exists(select 1 from pg_extension where extname = 'pg_stat_statements')"
        )[0]
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="superuser",
                granted=bool(superuser),
                detail="The role is a superuser." if superuser else "Not a superuser.",
                remediation="Use a dedicated non-superuser role." if superuser else None,
            ),
            PermissionCheck(
                name="table_write_privileges",
                granted=bool(table_write),
                detail=(
                    "The role can INSERT/UPDATE/DELETE/TRUNCATE at least one table."
                    if table_write
                    else "No write privileges on user tables."
                ),
                remediation=(
                    "Grant only SELECT (e.g. membership in pg_read_all_data)."
                    if table_write
                    else None
                ),
            ),
            PermissionCheck(
                name="schema_create_privileges",
                granted=bool(create_schemas),
                detail=(
                    f"The role can create objects in: {create_schemas}."
                    if create_schemas
                    else "Cannot create objects in any schema."
                ),
                remediation=(
                    "REVOKE CREATE ON SCHEMA ... FROM the role (and FROM PUBLIC on "
                    "PostgreSQL < 15)."
                    if create_schemas
                    else None
                ),
            ),
            PermissionCheck(
                name="pg_read_all_stats",
                granted=bool(monitor),
                detail="Needed to read workload statistics of other sessions.",
                required_for=["workload.capture"],
                remediation=None if monitor else "GRANT pg_read_all_stats TO the role.",
            ),
            PermissionCheck(
                name="pg_stat_statements",
                granted=bool(pgss),
                detail=(
                    "Extension installed in this database."
                    if pgss
                    else "Extension not installed in this database."
                ),
                required_for=["workload.capture"],
            ),
        ]
        can_write = bool(
            superuser
            or table_write
            or create_schemas
            or db_owner
            or createdb
            or createrole
            or bypassrls
        )
        return PermissionReport(account=str(user), can_write=can_write, checks=checks)

    def probe_capabilities(self) -> CapabilityProfile:
        profile = super().probe_capabilities()
        if not self.server_info().details.get("ssl"):
            profile = profile.with_override(
                cap(
                    "connection.tls",
                    P,
                    "This connection is not encrypted.",
                    conditions=[
                        Condition(
                            kind="configuration",
                            value="sslmode",
                            description="Server or sslmode does not use TLS.",
                        )
                    ],
                )
            )
        return profile

    def _close(self) -> None:
        try:
            self._conn.close()
        finally:
            self._files.cleanup()


class PostgresAdapter(Adapter):
    info = AdapterInfo(
        id="postgresql",
        display_name="PostgreSQL",
        family=DatabaseFamily.RELATIONAL,
        engine="postgresql",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="PostgreSQL 13-17 via psycopg 3 (libpq).",
        documentation_url="https://www.postgresql.org/docs/",
    )
    config_model = PostgresConfig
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
        return postgresql_experiment.rehearse(
            config, context, spec, contracts, monitor,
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
        return postgresql_experiment.run(
            config, context, spec, monitor,
            sandbox_name=sandbox_name, leftovers=leftovers, max_bytes=max_bytes,
        )  # fmt: skip

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> PostgresSession:
        assert isinstance(config, PostgresConfig)
        return PostgresSession(self, config, mode, context)
