"""CockroachDB adapter.

It speaks the PostgreSQL protocol, so it reuses the psycopg session plumbing and the
read-only protections. Catalog queries, permissions and capabilities are its own.
"""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.relational.cockroachdb_discovery import (
    CANONICALIZATION,
    discover_cockroach,
)
from dbchangelab_connectors.relational.postgresql import PostgresConfig, PostgresSession
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, cap
from dbchangelab_connectors.sdk.common import port_field
from dbchangelab_connectors.sdk.config import ConnectionConfig
from dbchangelab_connectors.sdk.errors import ConfigurationError, UnsupportedOperation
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
from dbchangelab_connectors.sdk.workload import PlanReport, WorkloadData


class CockroachConfig(PostgresConfig):
    port: int = port_field(26257)


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates can be entered; not tested with this engine."),
    cap("connection.timeouts", S, "statement_timeout and the connect timeout."),
    cap("connection.read_only_session", S, "default_transaction_read_only."),
    cap("connection.read_only_guard", S),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Checks the admin role, table writes and schema creation."),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "metadata.discovery",
        P,
        "Schemas, enum types, tables, views, materialized views, sequences, columns, indexes "
        "and constraints. Functions, triggers and locality settings are not read.",
    ),
    cap("schema.snapshot", S, "Read in one transaction."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap(
        "engine.transactional_ddl",
        P,
        "Schema changes in explicit transactions have restrictions and can fail at commit.",
    ),
)

_WRITABLE = """
select exists (
  select 1 from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace
  where c.relkind = 'r'
    and n.nspname not in ('pg_catalog', 'information_schema', 'crdb_internal', 'pg_extension')
    and (has_table_privilege(c.oid, 'INSERT') or has_table_privilege(c.oid, 'UPDATE')
         or has_table_privilege(c.oid, 'DELETE'))
)"""
_CREATE_IN_SCHEMA = """
select coalesce(string_agg(n.nspname, ', ' order by n.nspname), '')
from pg_catalog.pg_namespace n
where n.nspname not in ('pg_catalog', 'information_schema', 'crdb_internal', 'pg_extension')
  and has_schema_privilege(n.oid, 'CREATE')"""


class CockroachSession(PostgresSession):
    canonicalization_rules = CANONICALIZATION

    def server_info(self) -> ServerInfo:
        banner = str(self._one("select version()")[0])
        if "CockroachDB" not in banner:
            raise ConfigurationError("This server is not CockroachDB.")
        version = next(part[1:] for part in banner.split() if part.startswith("v"))
        return ServerInfo(
            engine="cockroachdb",
            version=version,
            version_tuple=parse_version(version),
            details={"version_string": banner, "ssl": bool(self._conn.pgconn.ssl_in_use)},
        )

    def check_permissions(self) -> PermissionReport:
        user = str(self._one("select current_user")[0])
        admin = bool(self._one("select pg_has_role(current_user, 'admin', 'member')")[0])
        writes = bool(self._one(_WRITABLE)[0])
        schemas = str(self._one(_CREATE_IN_SCHEMA)[0])
        checks = [
            PermissionCheck(
                name="connect",
                granted=True,
                detail="Connected and authenticated.",
                required_for=["connection.basic"],
            ),
            PermissionCheck(
                name="admin_role",
                granted=admin,
                detail="Member of admin." if admin else "Not a member of admin.",
                remediation="Use a role without admin." if admin else None,
            ),
            PermissionCheck(
                name="table_write_privileges",
                granted=writes,
                detail="Can write at least one table." if writes else "No table write privileges.",
                remediation="Grant only SELECT." if writes else None,
            ),
            PermissionCheck(
                name="schema_create_privileges",
                granted=bool(schemas),
                detail=(
                    f"Can create objects in: {schemas}."
                    if schemas
                    else "Cannot create objects in any schema."
                ),
                remediation="REVOKE CREATE ON SCHEMA public FROM public." if schemas else None,
            ),
        ]
        can_write = admin or writes or bool(schemas)
        return PermissionReport(account=user, can_write=can_write, checks=checks)

    def collect_workload(self) -> WorkloadData:
        raise UnsupportedOperation("Workload capture is not implemented for CockroachDB yet.")

    def explain(self, sql: str) -> PlanReport:
        raise UnsupportedOperation("Query plans are not implemented for CockroachDB yet.")

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        with self._catalog() as fetch:
            return discover_cockroach(fetch, builder, monitor, database=self.config.database)


class CockroachDBAdapter(Adapter):
    info = AdapterInfo(
        id="cockroachdb",
        display_name="CockroachDB",
        family=DatabaseFamily.RELATIONAL,
        engine="cockroachdb",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="CockroachDB 24.3 and 25.2 via psycopg 3.",
        documentation_url="https://www.cockroachlabs.com/docs/",
    )
    config_model = CockroachConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> CockroachSession:
        assert isinstance(config, CockroachConfig)
        session = CockroachSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
