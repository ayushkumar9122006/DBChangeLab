"""TimescaleDB adapter: PostgreSQL plus hypertables, continuous aggregates and policies."""

from __future__ import annotations

from typing import Any

from dbchangelab_connectors.relational.postgresql import PostgresConfig, PostgresSession
from dbchangelab_connectors.relational.postgresql_discovery import (
    CANONICALIZATION,
    _source,
    discover_postgres,
)
from dbchangelab_connectors.sdk.adapter import Adapter
from dbchangelab_connectors.sdk.capabilities import CapabilityProfile, P, S, cap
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
        "What the PostgreSQL connector reads, plus hypertables and their dimensions, continuous "
        "aggregates and the policies the account may see. Chunks are counted, not listed.",
    ),
    cap("schema.snapshot", S, "Read in one REPEATABLE READ transaction (consistent)."),
    cap("schema.fingerprint", S, "Comparable between servers of the same versions."),
    cap("schema.diff", S),
    cap("engine.transactions", S),
    cap(
        "engine.transactional_ddl",
        P,
        "As PostgreSQL, but creating or refreshing a continuous aggregate with data cannot run "
        "inside a transaction block.",
    ),
)

_INTERNAL = "_timescaledb_functions."
_HYPERTABLES = """
select h.hypertable_schema as db, h.hypertable_name as name, h.num_chunks,
       h.compression_enabled
from timescaledb_information.hypertables h order by 1, 2"""
_DIMENSIONS = """
select hypertable_schema as db, hypertable_name as name, column_name, dimension_type,
       time_interval::text as time_interval, integer_interval, num_partitions
from timescaledb_information.dimensions order by 1, 2, dimension_number"""
_AGGREGATES = """
select view_schema as db, view_name as name, hypertable_schema, hypertable_name,
       materialized_only, compression_enabled, view_definition
from timescaledb_information.continuous_aggregates order by 1, 2"""
_POLICIES = """
select hypertable_schema as db, hypertable_name as name, proc_name,
       schedule_interval::text as schedule_interval, config
from timescaledb_information.jobs where hypertable_name is not null order by 1, 2, 3"""


class TimescaleSession(PostgresSession):
    canonicalization_rules = (
        *CANONICALIZATION,
        "The triggers and event triggers TimescaleDB creates for itself are left out: they carry "
        "internal numbers, and the hypertable they belong to is recorded.",
        "A continuous aggregate's view is compared by the query that was written; the server's "
        "view text names internal tables.",
    )

    def server_info(self) -> ServerInfo:
        info = super().server_info()
        row = self._run_read(
            "select extversion from pg_extension where extname = 'timescaledb'", None, 1
        ).rows
        if not row:
            raise ConfigurationError("The TimescaleDB extension is not installed in this database.")
        version = str(row[0][0])
        return info.model_copy(
            update={
                "engine": "timescaledb",
                "version": version,
                "version_tuple": parse_version(version),
                "details": {**info.details, "postgresql": info.version},
            }
        )

    def check_permissions(self) -> PermissionReport:
        report = super().check_permissions()
        # Workload capture is not implemented here, so its privileges are no concern.
        checks = [c for c in report.checks if "workload.capture" not in c.required_for]
        return report.model_copy(update={"checks": checks})

    def collect_workload(self) -> WorkloadData:
        raise UnsupportedOperation("Workload capture is not implemented for TimescaleDB yet.")

    def _discover(self, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
        with self._catalog() as fetch:
            scope = discover_postgres(fetch, builder, monitor)
            builder.objects[:] = [
                o
                for o in builder.objects
                if not (
                    (o.kind == "trigger" and _INTERNAL in o.definition["definition"])
                    or (
                        o.kind == "event_trigger" and o.definition["function"].startswith(_INTERNAL)
                    )
                )
            ]
            known = {tuple(o.path): o for o in builder.objects if o.kind in ("table", "view")}
            dimensions: dict[tuple[str, str], list[dict[str, Any]]] = {}
            for row in fetch(_DIMENSIONS, None):
                dimensions.setdefault((row.pop("db"), row.pop("name")), []).append(row)
            for row in fetch(_HYPERTABLES, None):
                key = (row["db"], row["name"])
                if table := known.get(key):
                    builder.add(
                        "hypertable",
                        key,
                        parent=table,
                        definition={
                            "dimensions": dimensions.get(key, []),
                            "compression_enabled": row["compression_enabled"],
                        },
                        statistics={"chunks": row["num_chunks"]},
                    )
            for row in fetch(_AGGREGATES, None):
                key = (row.pop("db"), row.pop("name"))
                if view := known.get(key):
                    # The view's own text names internal tables; this is what was written.
                    source = row.pop("view_definition")
                    src_def, src_details = _source(source)
                    view.definition.update(src_def)
                    if builder.options.include_source:
                        view.details.update(src_details)
                    builder.add(
                        "continuous_aggregate",
                        key,
                        parent=view,
                        definition={**row, "query": source},
                    )
            for row in fetch(_POLICIES, None):
                key = (row.pop("db"), row.pop("name"))
                if parent := known.get(key):
                    row["config"] = {
                        k: v
                        for k, v in (row["config"] or {}).items()
                        if k not in ("hypertable_id", "mat_hypertable_id")
                    }
                    builder.add(
                        "policy_job", [*key, row["proc_name"]], parent=parent, definition=row
                    )
            return scope


class TimescaleAdapter(Adapter):
    info = AdapterInfo(
        id="timescaledb",
        display_name="TimescaleDB",
        family=DatabaseFamily.TIME_SERIES,
        engine="timescaledb",
        driver=DriverInfo(package="psycopg", license="LGPL-3.0"),
        query_languages=["sql"],
        description="TimescaleDB 2.17 on PostgreSQL 16 via psycopg 3.",
        documentation_url="https://docs.timescale.com/",
    )
    config_model = PostgresConfig
    declared_capabilities = _CAPS

    def _open(
        self, config: ConnectionConfig, context: AdapterContext, mode: AccessMode
    ) -> TimescaleSession:
        assert isinstance(config, PostgresConfig)
        session = TimescaleSession(self, config, mode, context)
        try:
            session.server_info()
        except Exception:
            session.close()
            raise
        return session
