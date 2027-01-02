"""YugabyteDB adapter (YSQL).

YSQL is PostgreSQL's own query layer on distributed storage, so the PostgreSQL catalog
queries apply; 2024.2 is based on PostgreSQL 11, 2025.1 on 15.
"""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.relational.postgresql import PostgresConfig, PostgresSession
from dbchangelab_connectors.relational.postgresql_discovery import discover_postgres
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
    PermissionReport,
    ServerInfo,
    parse_version,
)
from dbchangelab_connectors.sdk.workload import WorkloadData


class YugabyteConfig(PostgresConfig):
    port: int = port_field(5433)


_CAPS = CapabilityProfile.build(
    cap("connection.basic", S),
    cap("connection.tls", S, "Client certificates can be entered; not tested with this engine."),
    cap("connection.timeouts", S),
    cap("connection.read_only_session", S, "default_transaction_read_only."),
    cap("connection.read_only_guard", S),
    cap("server.version", S),
    cap("server.health", S),
    cap("permissions.probe", S),
    cap("query.read", S),
    cap("contracts.execute", S),
    cap("plan.explain", S, "SELECT only; never ANALYZE."),
    cap(
        "metadata.discovery",
        P,
        "What the PostgreSQL connector reads, plus tablet count and colocation of tables. "
        "Tablespace placement policies are read as options only. The YCQL API is not covered.",
    ),
    cap("schema.snapshot", S, "Read in one REPEATABLE READ transaction."),
    cap("schema.fingerprint", S, "Comparable between servers of the same major version."),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap("engine.transactional_ddl", P, "Each DDL statement commits on its own."),
)

_TABLETS = """
select n.nspname, c.relname, p.num_tablets, p.is_colocated,
       p.num_hash_key_columns
from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace,
     lateral yb_table_properties(c.oid) p
where c.relkind = 'r' and n.nspname not in ('pg_catalog', 'information_schema')"""


class YugabyteSession(PostgresSession):
    def server_info(self) -> ServerInfo:
        info = super().server_info()
        compat, marker, version = info.version.partition("-YB-")
        if not marker:
            raise ConfigurationError("This server is not YugabyteDB.")
        return info.model_copy(
            update={
                "engine": "yugabytedb",
                "version": version,
                "version_tuple": parse_version(version),
                "flavour": None,
                "details": {**info.details, "postgresql_compatibility": compat},
            }
        )

    def check_permissions(self) -> PermissionReport:
        report = super().check_permissions()
        # Workload capture is not implemented here, so its privileges are no concern.
        checks = [c for c in report.checks if "workload.capture" not in c.required_for]
        return report.model_copy(update={"checks": checks})

    def collect_workload(self) -> WorkloadData:
        raise UnsupportedOperation("Workload capture is not implemented for YugabyteDB yet.")

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        old = self.server_info().details["server_version_num"] < 120000
        with self._catalog() as fetch:

            def compatible(sql: str, params: dict[str, Any] | None) -> list[dict[str, Any]]:
                # Generated columns came with PostgreSQL 12.
                return fetch(sql.replace("a.attgenerated", "'' as attgenerated"), params)

            scope = discover_postgres(compatible if old else fetch, builder, monitor)
            tables = {tuple(o.path): o for o in builder.objects if o.kind == "table"}
            for row in fetch(_TABLETS, None):
                if table := tables.get((row["nspname"], row["relname"])):
                    table.definition["colocated"] = row["is_colocated"]
                    table.definition["hash_key_columns"] = row["num_hash_key_columns"]
                    table.details["tablets"] = row["num_tablets"]  # splits by itself
            return scope


class YugabyteAdapter(Adapter):
    info = AdapterInfo(
        id="yugabytedb",
        display_name="YugabyteDB",
        family=DatabaseFamily.RELATIONAL,
        engine="yugabytedb",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="YugabyteDB 2024.2 and 2025.1 (YSQL) via psycopg 3.",
        documentation_url="https://docs.yugabyte.com/",
    )
    config_model = YugabyteConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> YugabyteSession:
        assert isinstance(config, YugabyteConfig)
        session = YugabyteSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
