"""Metadata discovery for Cassandra and ScyllaDB: the ``system_schema`` keyspace."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
    sha256_hex,
)

Execute = Callable[..., tuple[list[str], list[tuple[Any, ...]]]]
Row = dict[str, Any]

SYSTEM_KEYSPACES = {
    "system", "system_auth", "system_schema", "system_distributed", "system_traces",
    "system_views", "system_virtual_schema", "system_distributed_everywhere",
    "system_replicated_keys", "system_metadata_unsafe", "system_cluster_metadata",
    "system_auth_v2", "audit",
}  # fmt: skip
_NOT_OPTIONS = {
    "keyspace_name", "table_name", "view_name", "id", "comment", "base_table_id",
    "base_table_name", "include_all_columns", "where_clause", "extensions",
}  # fmt: skip


def _options(row: Row) -> Row:
    return {k: v for k, v in row.items() if k not in _NOT_OPTIONS and v is not None}


def discover_cql(
    execute: Execute, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    options = builder.options

    def read(table: str) -> list[Row]:
        columns, rows = execute(f"SELECT * FROM system_schema.{table}")
        found = [dict(zip(columns, row, strict=True)) for row in rows]
        return [r for r in found if r["keyspace_name"] in keyspaces]

    monitor.step(0.05, "Reading keyspaces")
    columns, rows = execute("SELECT * FROM system_schema.keyspaces")
    keyspaces: dict[str, SchemaObject] = {}
    for values in sorted(rows, key=lambda r: str(r[columns.index("keyspace_name")])):
        row = dict(zip(columns, values, strict=True))
        name = row["keyspace_name"]
        if options.wants_namespace(name, system=name in SYSTEM_KEYSPACES):
            keyspaces[name] = builder.add(
                "keyspace",
                [name],
                definition={
                    "replication": row["replication"],
                    "durable_writes": row["durable_writes"],
                },
            )
    builder.scope = {"keyspaces": list(keyspaces)}

    monitor.step(0.2, "Reading tables and materialized views")
    columns_of: dict[tuple[str, str], list[Row]] = {}
    for row in read("columns"):
        columns_of.setdefault((row["keyspace_name"], row["table_name"]), []).append(row)
    indexes = read("indexes")
    # ScyllaDB stores every index as a materialized view named <index>_index.
    index_views = {(r["keyspace_name"], f"{r['index_name']}_index") for r in indexes}
    relations: dict[tuple[str, str], SchemaObject] = {}

    def add_relation(kind: str, row: Row, name: str, extra: Row) -> None:
        space = row["keyspace_name"]
        found = columns_of.get((space, name), [])
        keys = sorted(found, key=lambda c: c["position"])
        relation = relations[space, name] = builder.add(
            kind,
            [space, name],
            parent=keyspaces[space],
            definition={
                "partition_key": [c["column_name"] for c in keys if c["kind"] == "partition_key"],
                "clustering_key": [
                    {"column": c["column_name"], "order": c["clustering_order"].lower()}
                    for c in keys
                    if c["kind"] == "clustering"
                ],
                "options": _options(row),
                **extra,
            },
            details={"comment": row.get("comment") or None},
        )
        for column in sorted(found, key=lambda c: str(c["column_name"])):
            builder.add(
                "column",
                [space, name, column["column_name"]],
                parent=relation,
                definition={"data_type": column["type"], "kind": column["kind"]},
            )

    for row in read("tables"):
        add_relation("table", row, row["table_name"], {})
    for row in read("views"):
        if (row["keyspace_name"], row["view_name"]) in index_views:
            continue
        add_relation(
            "materialized_view",
            row,
            row["view_name"],
            {
                "base_table": row["base_table_name"],
                "where": row["where_clause"],
                "all_columns": row["include_all_columns"],
            },
        )

    monitor.step(0.6, "Reading indexes and triggers")
    for row in indexes:
        path = [row["keyspace_name"], row["table_name"], row["index_name"]]
        builder.add(
            "index",
            path,
            parent=relations.get((path[0], path[1])),
            definition={"kind": row["kind"], "options": row["options"]},
        )
    for row in read("triggers"):
        path = [row["keyspace_name"], row["table_name"], row["trigger_name"]]
        builder.add(
            "trigger",
            path,
            parent=relations.get((path[0], path[1])),
            definition={"options": row["options"]},
        )

    monitor.step(0.8, "Reading types, functions and aggregates")
    for row in read("types"):
        space = row["keyspace_name"]
        fields = zip(row["field_names"], row["field_types"], strict=True)
        builder.add(
            "user_type",
            [space, row["type_name"]],
            parent=keyspaces[space],
            definition={"fields": [{"name": n, "data_type": t} for n, t in fields]},
        )
    for kind, table, key in (
        ("function", "functions", "function_name"),
        ("aggregate", "aggregates", "aggregate_name"),
    ):
        for row in read(table):
            space = row["keyspace_name"]
            definition = {
                k: v for k, v in row.items() if k not in ("keyspace_name", key) and k != "body"
            }
            details: Row = {}
            if body := row.get("body"):
                # Always hashed, so that leaving the source out keeps the fingerprint.
                definition["body_sha256"] = sha256_hex(body)
                if options.include_source:
                    details["body"], _ = clip_text(body)
            signature = f"{row[key]}({', '.join(row['argument_types'] or [])})"
            builder.add(
                kind,
                [space, signature],
                parent=keyspaces[space],
                definition=definition,
                details=details,
            )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
