"""CockroachDB metadata discovery from the catalogs it shares with PostgreSQL."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
)

Fetch = Callable[[str, dict[str, Any] | None], list[dict[str, Any]]]

SYSTEM_SCHEMAS = ("crdb_internal", "information_schema", "pg_catalog", "pg_extension")
RELATION_KINDS = {"r": "table", "v": "view", "m": "materialized_view", "S": "sequence"}
# System catalogs hold hundreds of views; their definitions are expensive to render.
USER_SCHEMAS = "not in ('crdb_internal', 'information_schema', 'pg_catalog', 'pg_extension')"
CONSTRAINT_KINDS = {
    "p": "primary_key",
    "u": "unique_constraint",
    "f": "foreign_key",
    "c": "check_constraint",
}

CANONICALIZATION = (
    "Definitions of indexes, constraints and views are the server's own rendering; compare "
    "fingerprints between servers of the same version.",
    "Hidden columns (such as the implicit rowid) are not structure.",
    "Comments and statistics are not structure.",
)


def discover_cockroach(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor, *, database: str
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"database": database, "schemas": wanted}

    monitor.step(0.1, "Reading schemas and types")
    schemas: dict[str, SchemaObject] = {}
    for row in fetch("select nspname as name from pg_catalog.pg_namespace order by 1", None):
        name = row["name"]
        if name in SYSTEM_SCHEMAS or (wanted is not None and name not in wanted):
            continue
        schemas[name] = builder.add("schema", [name], definition={})
    for row in fetch(
        "select n.nspname as schema, t.typname as name, "
        "array_agg(e.enumlabel order by e.enumsortorder) as labels "
        "from pg_catalog.pg_type t join pg_catalog.pg_namespace n on n.oid = t.typnamespace "
        "join pg_catalog.pg_enum e on e.enumtypid = t.oid group by 1, 2 order by 1, 2",
        None,
    ):
        if row["schema"] in schemas:
            builder.add(
                "enum_type",
                [row["schema"], row["name"]],
                parent=schemas[row["schema"]],
                definition={"labels": list(row["labels"])},
            )

    monitor.step(0.3, "Reading tables, views and sequences")
    relations: dict[tuple[str, str], SchemaObject] = {}
    for row in fetch(
        "select n.nspname as schema, c.relname as name, c.relkind as kind, "
        "case when c.relkind in ('v', 'm') then pg_get_viewdef(c.oid) end as body "
        "from pg_catalog.pg_class c join pg_catalog.pg_namespace n on n.oid = c.relnamespace "
        f"where c.relkind in ('r', 'v', 'm', 'S') and n.nspname {USER_SCHEMAS} order by 1, 2",
        None,
    ):
        schema = schemas.get(row["schema"])
        if schema is None:
            continue
        body = {"body": row["body"]} if row["body"] is not None else {}
        relations[(row["schema"], row["name"])] = builder.add(
            RELATION_KINDS[row["kind"]],
            [row["schema"], row["name"]],
            parent=schema,
            definition=body,
        )

    monitor.step(0.5, "Reading columns")
    for row in fetch(
        "select table_schema as schema, table_name as tbl, column_name as name, "
        "ordinal_position as pos, crdb_sql_type as type, is_nullable as nullable, "
        "column_default as dflt, generation_expression as gen "
        f"from information_schema.columns where is_hidden = 'NO' and table_schema {USER_SCHEMAS} "
        "order by 1, 2, pos",
        None,
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is None or parent.kind == "sequence":
            continue
        builder.add(
            "column",
            [row["schema"], row["tbl"], row["name"]],
            parent=parent,
            definition={
                "position": row["pos"],
                "data_type": row["type"],
                "nullable": row["nullable"] == "YES",
                "default": row["dflt"],
                "generation_expression": row["gen"] or None,
            },
        )

    monitor.step(0.7, "Reading indexes")
    for row in fetch(
        "select n.nspname as schema, t.relname as tbl, i.relname as name, x.indisunique as uniq, "
        "x.indisprimary as prim, pg_get_indexdef(x.indexrelid) as definition "
        "from pg_catalog.pg_index x "
        "join pg_catalog.pg_class t on t.oid = x.indrelid "
        "join pg_catalog.pg_class i on i.oid = x.indexrelid "
        f"join pg_catalog.pg_namespace n on n.oid = t.relnamespace where n.nspname {USER_SCHEMAS} "
        "order by 1, 2, 3",
        None,
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is not None:
            builder.add(
                "index",
                [row["schema"], row["tbl"], row["name"]],
                parent=parent,
                definition={
                    "unique": row["uniq"],
                    "primary": row["prim"],
                    "definition": row["definition"],
                },
            )

    monitor.step(0.85, "Reading constraints")
    for row in fetch(
        "select n.nspname as schema, t.relname as tbl, c.conname as name, c.contype as type, "
        "pg_get_constraintdef(c.oid) as definition from pg_catalog.pg_constraint c "
        "join pg_catalog.pg_class t on t.oid = c.conrelid "
        f"join pg_catalog.pg_namespace n on n.oid = t.relnamespace where n.nspname {USER_SCHEMAS} "
        "order by 1, 2, 3",
        None,
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is not None:
            builder.add(
                CONSTRAINT_KINDS.get(row["type"], "constraint"),
                [row["schema"], row["tbl"], row["name"]],
                parent=parent,
                definition={"definition": row["definition"]},
            )

    builder.limitation(
        "Functions, procedures, triggers, row-level security policies and zone or locality "
        "settings are not discovered."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
