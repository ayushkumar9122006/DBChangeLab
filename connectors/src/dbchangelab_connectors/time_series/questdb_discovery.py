"""QuestDB metadata from its catalog functions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.document.couchdb_discovery import _source
from dbchangelab_connectors.sdk.errors import QueryError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

CANONICALIZATION = (
    "Views are compared by SHA-256 of the query text the server keeps.",
    "Table identifiers, directories, row counts, transactions and refresh times are not "
    "structure. Neither is whether a view is currently valid.",
)
_SYSTEM = ("sys.", "telemetry", "_query_trace")
# Settings of a materialized view that someone chose; the rest is its current state.
_REFRESH = (
    "refresh_type", "refresh_limit", "refresh_limit_unit", "timer_time_zone", "timer_interval",
    "timer_interval_unit", "period_length", "period_length_unit", "period_delay",
    "period_delay_unit",
)  # fmt: skip


def discover_questdb(
    fetch: Callable[[str], list[dict[str, Any]]],
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"database": "qdb"}
    if wanted is not None:
        builder.limitation("QuestDB has no schemas: every table is read.")

    monitor.step(0.05, "Reading tables")
    # Named columns only: others hold times the driver cannot represent.
    tables = fetch(
        "select table_name, designatedTimestamp, partitionBy, walEnabled, dedup, ttlValue, "
        "ttlUnit, maxUncommittedRows, o3MaxLag, table_type, table_row_count from tables()"
    )
    materialized = {r["view_name"]: r for r in fetch("select * from materialized_views()")}
    views = {r["view_name"]: r for r in fetch("select view_name, view_sql from views()")}
    tables = [t for t in tables if not t["table_name"].startswith(_SYSTEM)]
    for n, table in enumerate(sorted(tables, key=lambda t: t["table_name"])):
        name = table["table_name"]
        monitor.step(0.1 + 0.85 * n / len(tables), "Reading columns")
        storage = {
            "designated_timestamp": table["designatedTimestamp"],
            "partition_by": table["partitionBy"],
            "wal": table["walEnabled"],
            "deduplicated": table["dedup"],
            "ttl": f"{table['ttlValue']} {table['ttlUnit']}" if table["ttlValue"] else None,
            "max_uncommitted_rows": table["maxUncommittedRows"],
            "o3_max_lag_us": table["o3MaxLag"],
        }
        statistics = {"row_count": table["table_row_count"]}
        parent: SchemaObject
        if name in materialized:
            view = materialized[name]
            digest, source = _source(view["view_sql"])
            parent = builder.add(
                "materialized_view",
                [name],
                definition={
                    **storage,
                    "base_table": view["base_table_name"],
                    "definition_sha256": digest,
                    **{k: view[k] for k in _REFRESH if view.get(k)},
                },
                details=_text(builder, source),
                statistics=statistics,
            )
        elif name in views:
            digest, source = _source(views[name]["view_sql"])
            parent = builder.add(
                "view",
                [name],
                definition={"definition_sha256": digest},
                details=_text(builder, source),
            )
        elif table["table_type"] == "T":
            parent = builder.add("table", [name], definition=storage, statistics=statistics)
        else:
            builder.limitation("Live views are listed, but their definition is not read.")
            parent = builder.add("live_view", [name], definition=storage, statistics=statistics)
        quoted = name.replace("'", "''")
        try:
            columns = fetch(f"select * from table_columns('{quoted}')")
        except QueryError:
            # A view whose base table changed has no columns until it is valid again.
            builder.limitation(f"The columns of some {parent.kind} objects could not be read.")
            continue
        for position, column in enumerate(columns, 1):
            definition = {
                "type": column["type"],
                "position": position,
                "designated_timestamp": column["designated"],
                "upsert_key": column["upsertKey"],
            }
            if column["type"] == "SYMBOL":
                definition["symbol_capacity"] = column["symbolCapacity"]
                definition["symbol_cached"] = column["symbolCached"]
            owner = builder.add(
                "column", [name, column["column"]], parent=parent, definition=definition
            )
            if column["indexed"]:
                builder.add(
                    "index",
                    [name, column["column"]],
                    parent=owner,
                    definition={
                        "columns": [column["column"]],
                        "type": column.get("indexType") or "BITMAP",
                        "include": column.get("indexInclude") or None,
                        "block_capacity": column["indexBlockCapacity"],
                    },
                )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _text(builder: SnapshotBuilder, source: str) -> dict[str, Any]:
    return {"source": clip_text(source)[0]} if builder.options.include_source else {}
