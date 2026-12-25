"""ClickHouse metadata discovery from the ``system`` tables."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.errors import PermissionDenied
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
)

Fetch = Callable[[str], list[dict[str, Any]]]

CANONICALIZATION = (
    "Table definitions of MergeTree-family tables are the server's own CREATE statement, so "
    "a changed comment also changes the table's fingerprint. Compare servers of one version.",
    "Parts, row counts, sizes and replication state are not structure.",
)

_USER_DATABASES = "database not in ('system', 'information_schema', 'INFORMATION_SCHEMA')"


def discover_clickhouse(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"databases": wanted}

    monitor.step(0.1, "Reading databases")
    databases: dict[str, SchemaObject] = {}
    for row in fetch(
        "select name, engine from system.databases where name not in "
        "('system', 'information_schema', 'INFORMATION_SCHEMA') order by name"
    ):
        if wanted is None or row["name"] in wanted:
            databases[row["name"]] = builder.add(
                "database", [row["name"]], definition={"engine": row["engine"]}
            )

    monitor.step(0.3, "Reading tables and views")
    relations: dict[tuple[str, str], SchemaObject] = {}
    external = 0
    for row in fetch(
        "select database, name, engine, engine_full, create_table_query, as_select, "
        "sorting_key, primary_key, partition_key, sampling_key from system.tables "
        f"where {_USER_DATABASES} and not is_temporary order by database, name"
    ):
        parent = databases.get(row["database"])
        if parent is None:
            continue
        engine = row["engine"]
        definition: dict[str, Any] = {"engine": engine}
        if engine in ("View", "MaterializedView", "LiveView", "WindowView"):
            kind = "view" if engine == "View" else "materialized_view"
            definition["body"] = row["as_select"]
        elif engine == "Dictionary":
            kind = "dictionary"
        else:
            kind = "table"
            if engine.endswith("MergeTree"):
                for key in ("sorting_key", "primary_key", "partition_key", "sampling_key"):
                    definition[key] = row[key] or None
                definition["definition"] = row["create_table_query"]
            else:
                external += 1  # engine arguments of external engines can name credentials
        relations[(row["database"], row["name"])] = builder.add(
            kind, [row["database"], row["name"]], parent=parent, definition=definition
        )
    if external:
        builder.limitation(
            "Only the engine name is recorded for tables that are not MergeTree tables; their "
            "settings can hold connection credentials."
        )

    monitor.step(0.6, "Reading columns")
    for row in fetch(
        "select database, table, name, type, position, default_kind, default_expression, "
        f"compression_codec from system.columns where {_USER_DATABASES} "
        "order by database, table, position"
    ):
        parent = relations.get((row["database"], row["table"]))
        if parent is not None:
            builder.add(
                "column",
                [row["database"], row["table"], row["name"]],
                parent=parent,
                definition={
                    "position": int(row["position"]),
                    "data_type": row["type"],
                    "nullable": row["type"].startswith("Nullable("),
                    "default_kind": row["default_kind"] or None,
                    "default": row["default_expression"] or None,
                    "codec": row["compression_codec"] or None,
                },
            )

    monitor.step(0.85, "Reading data-skipping indexes")
    try:
        indexes = fetch(
            "select database, table, name, type, expr, granularity "
            f"from system.data_skipping_indices where {_USER_DATABASES} "
            "order by database, table, name"
        )
    except PermissionDenied:
        indexes = []
        builder.limitation(
            "Data-skipping indexes are hidden from this account (GRANT SELECT ON "
            "system.data_skipping_indices); they still appear in table definitions."
        )
    for row in indexes:
        parent = relations.get((row["database"], row["table"]))
        if parent is not None:
            builder.add(
                "index",
                [row["database"], row["table"], row["name"]],
                parent=parent,
                definition={
                    "type": row["type"],
                    "expression": row["expr"],
                    "granularity": int(row["granularity"]),
                },
            )

    builder.limitation(
        "User-defined functions, users, roles and row policies are not discovered. CHECK "
        "constraints and projections are only visible inside MergeTree table definitions."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
