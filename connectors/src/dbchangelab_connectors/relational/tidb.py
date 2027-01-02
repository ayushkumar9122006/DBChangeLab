"""TiDB adapter.

It speaks the MySQL protocol and has most of MySQL's catalog, but not its read-only
transactions, stored programs or JSON plans, so what it declares is its own.
"""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.relational.mysql import MySQLConfig, MySQLSession
from dbchangelab_connectors.relational.mysql_discovery import CANONICALIZATION, discover_mysql
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import (
    CapabilityProfile,
    Condition,
    P,
    S,
    U,
    cap,
)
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
    PermissionReport,
    ServerInfo,
    parse_version,
)
from dbchangelab_connectors.sdk.workload import PlanReport, WorkloadData


class TiDBConfig(MySQLConfig):
    port: int = port_field(4000)


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates can be entered; not tested with this engine."),
    cap("connection.timeouts", S, "max_execution_time and the client read timeout."),
    cap(
        "connection.read_only_session",
        P,
        "TiDB accepts READ ONLY transactions only as a no-op. Writes are prevented only when "
        "the account's privileges are read-only, and by the adapter.",
        conditions=[
            Condition(
                kind="privilege",
                value="SELECT only",
                description="The account must not hold write privileges.",
            )
        ],
    ),
    cap("connection.read_only_guard", S),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", P, "Privileges granted through roles are reported but not expanded."),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap(
        "metadata.discovery",
        P,
        "Databases, tables (partitioned, clustered or not), sequences, views, columns, indexes, "
        "foreign keys and CHECK constraints. Placement policies, TiFlash replicas and "
        "AUTO_RANDOM are not read.",
    ),
    cap("schema.snapshot", P, "The catalog is not read in one consistent snapshot."),
    cap("schema.fingerprint", S),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", U, "DDL causes an implicit commit."),
)


class TiDBSession(MySQLSession):
    # READ ONLY is refused unless no-op functions are on; then it protects nothing.
    init_command = "SET SESSION sql_mode = @@sql_mode"
    canonicalization_rules = CANONICALIZATION

    def server_info(self) -> ServerInfo:
        banner = str(self._one("SELECT VERSION()")[0])
        _, marker, version = banner.partition("-TiDB-v")
        if not marker:
            raise ConfigurationError("This server is not TiDB.")
        cipher = self._run_read("SHOW SESSION STATUS LIKE 'Ssl_cipher'", None, 1).rows
        return ServerInfo(
            engine="tidb",
            version=version,
            version_tuple=parse_version(version),
            details={"mysql_compatibility": banner, "ssl": bool(cipher and cipher[0][1])},
        )

    def check_permissions(self) -> PermissionReport:
        report = super().check_permissions()
        # Workload capture is not implemented for TiDB, so its privilege is no concern.
        checks = [c for c in report.checks if c.name != "performance_schema"]
        return report.model_copy(update={"checks": checks})

    def probe_capabilities(self) -> CapabilityProfile:
        profile = self.adapter.declared_capabilities
        if not self.server_info().details.get("ssl"):
            profile = profile.with_override(
                cap("connection.tls", P, "This connection is not encrypted.")
            )
        return profile

    def collect_workload(self) -> WorkloadData:
        raise UnsupportedOperation("Workload capture is not implemented for TiDB yet.")

    def explain(self, sql: str) -> PlanReport:
        raise UnsupportedOperation("Query plans are not implemented for TiDB yet.")

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        with self._catalog() as fetch:
            scope = discover_mysql(
                fetch,
                builder,
                monitor,
                default_database=self.config.database,
                version=(8, 0, 16),  # the MySQL catalog it provides, CHECK constraints included
                tidb=True,
            )
            objects = {(o.kind, tuple(o.path)): o for o in builder.objects}
            for row in fetch(
                "select table_schema as db, table_name as name, tidb_pk_type as pk "
                "from information_schema.tables where table_type = 'BASE TABLE'",
                None,
            ):
                if table := objects.get(("table", (row["db"], row["name"]))):
                    table.definition["clustered_primary_key"] = row["pk"] == "CLUSTERED"
            for row in fetch(
                "select sequence_schema as db, sequence_name as name, start, increment, "
                "min_value, max_value, cycle, cache_value from information_schema.sequences",
                None,
            ):
                if sequence := objects.get(("sequence", (row.pop("db"), row.pop("name")))):
                    sequence.definition.update(row)
            for obj in builder.objects:
                if obj.kind != "check_constraint":
                    continue
                # Only the statement text says that a constraint is not enforced.
                db, table_name, name = (p.replace("`", "``") for p in obj.path)
                ddl = str(
                    fetch(f"show create table `{db}`.`{table_name}`", None)[0]["create table"]
                )
                obj.definition["enforced"] = not any(
                    line.strip().startswith(f"CONSTRAINT `{name}` CHECK ")
                    and line.rstrip(" ,").endswith("NOT ENFORCED */")
                    for line in ddl.splitlines()
                )
            builder.limitation(
                "The catalog is not read in one consistent snapshot; DDL running during "
                "discovery can produce a mixed snapshot."
            )
            monitor.step(0.98, "Finalising snapshot")
            return scope


class TiDBAdapter(Adapter):
    info = AdapterInfo(
        id="tidb",
        display_name="TiDB",
        family=DatabaseFamily.RELATIONAL,
        engine="tidb",
        driver=DriverInfo(package="PyMySQL", license="MIT"),
        query_languages=["sql"],
        description="TiDB 8.5 via PyMySQL.",
        documentation_url="https://docs.pingcap.com/tidb/stable/",
    )
    config_model = TiDBConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> TiDBSession:
        assert isinstance(config, TiDBConfig)
        session = TiDBSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
