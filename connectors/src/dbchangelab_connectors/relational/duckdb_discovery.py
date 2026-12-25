"""DuckDB metadata discovery from its ``duckdb_*`` catalog functions."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
)

Fetch = Callable[[str], list[dict[str, Any]]]

CONSTRAINT_KINDS = {
    "PRIMARY KEY": "primary_key",
    "UNIQUE": "unique_constraint",
    "FOREIGN KEY": "foreign_key",
    "CHECK": "check_constraint",
}

CANONICALIZATION = (
    "Definitions are DuckDB's own rendering; compare fingerprints between files read by the "
    "same DuckDB version.",
    "NOT NULL constraints are recorded as column nullability, not as separate objects.",
    "Comments, row counts and statistics are not structure.",
)

_HERE = "database_name = current_database()"


def discover_duckdb(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor, *, database: str
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"database": database, "schemas": wanted}

    monitor.step(0.1, "Reading schemas and types")
    schemas: dict[str, SchemaObject] = {}
    for row in fetch(
        f"select schema_name as name from duckdb_schemas() where {_HERE} and not internal "
        "or (database_name = current_database() and schema_name = 'main') order by 1"
    ):
        name = row["name"]
        if wanted is None or name in wanted:
            schemas[name] = builder.add("schema", [name], definition={})
    for row in fetch(
        "select schema_name as schema, type_name as name, labels from duckdb_types() "
        f"where {_HERE} and not internal and logical_type = 'ENUM' order by 1, 2"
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
    for kind, sql in (
        (
            "table",
            "select schema_name as schema, table_name as name from duckdb_tables() "
            f"where {_HERE} and not internal and not temporary order by 1, 2",
        ),
        (
            "view",
            "select schema_name as schema, view_name as name, sql as body from duckdb_views() "
            f"where {_HERE} and not internal and not temporary order by 1, 2",
        ),
        (
            "sequence",
            "select schema_name as schema, sequence_name as name, start_value, increment_by, "
            f"min_value, max_value, cycle from duckdb_sequences() where {_HERE} order by 1, 2",
        ),
    ):
        for row in fetch(sql):
            schema = schemas.get(row.pop("schema"))
            if schema is None:
                continue
            name = row.pop("name")
            relations[(schema.name, name)] = builder.add(
                kind, [schema.name, name], parent=schema, definition=row
            )

    monitor.step(0.5, "Reading columns")
    for row in fetch(
        "select schema_name as schema, table_name as tbl, column_name as name, "
        "column_index as pos, data_type as type, is_nullable as nullable, "
        f"column_default as dflt from duckdb_columns() where {_HERE} and not internal "
        "order by 1, 2, pos"
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is not None:
            builder.add(
                "column",
                [row["schema"], row["tbl"], row["name"]],
                parent=parent,
                definition={
                    "position": row["pos"],
                    "data_type": row["type"],
                    "nullable": row["nullable"],
                    "default": row["dflt"],
                },
            )

    monitor.step(0.7, "Reading indexes and constraints")
    for row in fetch(
        "select schema_name as schema, table_name as tbl, index_name as name, is_unique as uniq, "
        f"sql from duckdb_indexes() where {_HERE} order by 1, 2, 3"
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is not None:
            builder.add(
                "index",
                [row["schema"], row["tbl"], row["name"]],
                parent=parent,
                definition={"unique": row["uniq"], "definition": row["sql"]},
            )
    for row in fetch(
        "select schema_name as schema, table_name as tbl, constraint_name as name, "
        "constraint_type as type, constraint_text as definition from duckdb_constraints() "
        f"where {_HERE} and constraint_type <> 'NOT NULL' order by 1, 2, 3"
    ):
        parent = relations.get((row["schema"], row["tbl"]))
        if parent is not None:
            builder.add(
                CONSTRAINT_KINDS.get(row["type"], "constraint"),
                [row["schema"], row["tbl"], row["name"]],
                parent=parent,
                definition={"definition": row["definition"]},
            )

    monitor.step(0.85, "Reading macros")
    for row in fetch(
        "select schema_name as schema, function_name as name, function_type as type, "
        "parameters, macro_definition as body from duckdb_functions() "
        f"where {_HERE} and not internal and function_type in ('macro', 'table_macro') "
        "order by 1, 2, parameters::varchar"
    ):
        schema = schemas.get(row["schema"])
        if schema is not None:
            builder.add(
                "function",
                [row["schema"], f"{row['name']}({', '.join(row['parameters'])})"],
                parent=schema,
                definition={"type": row["type"], "body": row["body"]},
            )

    builder.limitation(
        "Generated columns appear with their expression as the column default. Attached "
        "databases and installed extensions are not discovered."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
