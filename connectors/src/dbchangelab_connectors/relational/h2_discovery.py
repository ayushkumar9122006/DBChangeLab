"""H2 metadata from INFORMATION_SCHEMA."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

Fetch = Callable[[str], list[dict[str, Any]]]

CANONICALIZATION = (
    "Constraints are named after their type and columns, as H2 generates their names.",
    "Indexes that H2 creates for constraints are left out.",
    "View definitions, defaults and check clauses are compared by SHA-256.",
)
_USER = "not in ('information_schema', 'pg_catalog', 'INFORMATION_SCHEMA', 'PG_CATALOG')"


def discover_h2(fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> None:
    options = builder.options
    wanted = options.namespaces
    schemas: dict[str, SchemaObject] = {}

    def rows(sql: str) -> list[dict[str, Any]]:
        found = fetch(sql)
        return [r for r in found if wanted is None or r["s"] in wanted]

    monitor.step(0.1, "Reading tables and views")
    tables: dict[tuple[str, str], SchemaObject] = {}
    views = {
        (r["s"], r["t"]): r["d"]
        for r in rows(
            "select table_schema as s, table_name as t, view_definition as d "
            f"from information_schema.views where table_schema {_USER}"
        )
    }
    for row in rows(
        "select table_schema as s, table_name as t, table_type as y, row_count_estimate as n "
        f"from information_schema.tables where table_schema {_USER} order by 1, 2"
    ):
        schema = schemas.get(row["s"]) or builder.add("schema", [row["s"]])
        schemas[row["s"]] = schema
        view = (row["s"], row["t"]) in views
        definition: dict[str, Any] = {}
        details: dict[str, Any] = {}
        if view:
            source = views[row["s"], row["t"]] or ""
            definition = dict(_source(source)[0])
            if options.include_source:
                details = {"definition": clip_text(source)[0]}
        tables[row["s"], row["t"]] = builder.add(
            "view" if view else "table",
            [row["s"], row["t"]],
            parent=schema,
            definition=definition,
            details=details,
            statistics={"row_count": row["n"]} if options.include_statistics and not view else {},
        )

    monitor.step(0.3, "Reading columns")
    for row in rows(
        "select table_schema as s, table_name as t, column_name as c, ordinal_position as p, "
        "data_type as y, character_maximum_length as len, numeric_precision as prec, "
        "numeric_scale as scale, is_nullable as n, column_default as d, is_identity as i "
        f"from information_schema.columns where table_schema {_USER} order by 1, 2, 4"
    ):
        if parent := tables.get((row["s"], row["t"])):
            definition = {
                "position": row["p"],
                "data_type": row["y"],
                "length": row["len"],
                "precision": row["prec"],
                "scale": row["scale"],
                "nullable": row["n"] == "YES",
                "identity": row["i"] == "YES",
            }
            if row["d"] is not None:
                definition["default_sha256"] = _source(row["d"])[0]
            builder.add(
                "column", [row["s"], row["t"], row["c"]], parent=parent, definition=definition
            )

    monitor.step(0.55, "Reading constraints")
    columns: dict[tuple[str, str], list[str]] = {}
    for row in rows(
        "select constraint_schema as s, constraint_name as k, column_name as c "
        f"from information_schema.key_column_usage where constraint_schema {_USER} "
        "order by 1, 2, ordinal_position"
    ):
        columns.setdefault((row["s"], row["k"]), []).append(row["c"])
    checked: dict[tuple[str, str], list[str]] = {}
    for row in rows(
        "select constraint_schema as s, constraint_name as k, column_name as c "
        f"from information_schema.constraint_column_usage where constraint_schema {_USER} "
        "order by 1, 2, 3"
    ):
        checked.setdefault((row["s"], row["k"]), []).append(row["c"])
    clauses = {
        (r["s"], r["k"]): r["d"]
        for r in rows(
            "select constraint_schema as s, constraint_name as k, check_clause as d "
            f"from information_schema.check_constraints where constraint_schema {_USER}"
        )
    }
    targets = {
        (r["s"], r["k"]): r
        for r in rows(
            "select r.constraint_schema as s, r.constraint_name as k, t.table_schema as ts, "
            "t.table_name as tt, r.update_rule as u, r.delete_rule as d "
            "from information_schema.referential_constraints r "
            "join information_schema.table_constraints t "
            "on t.constraint_schema = r.unique_constraint_schema "
            "and t.constraint_name = r.unique_constraint_name "
            f"where r.constraint_schema {_USER}"
        )
    }
    for row in rows(
        "select table_schema as s, table_name as t, constraint_name as k, constraint_type as y "
        f"from information_schema.table_constraints where table_schema {_USER} order by 1, 2, 3"
    ):
        parent = tables.get((row["s"], row["t"]))
        if parent is None:
            continue
        key = (row["s"], row["k"])
        kind = row["y"].lower().replace(" ", "_")
        used = columns.get(key) or checked.get(key, [])
        definition = {"columns": used}
        label = f"{kind}:{','.join(used)}"
        if kind == "check":
            definition["clause_sha256"] = _source(clauses.get(key) or "")[0]
            label += f":{str(definition['clause_sha256'])[:80]}"
        if found := targets.get(key):
            definition |= {
                "references": f"{found['ts']}.{found['tt']}",
                "on_update": found["u"],
                "on_delete": found["d"],
            }
        builder.add(kind, [row["s"], row["t"], label], parent=parent, definition=definition)

    monitor.step(0.75, "Reading indexes and sequences")
    indexed: dict[tuple[str, str], list[str]] = {}
    for row in rows(
        "select index_schema as s, index_name as k, column_name as c "
        f"from information_schema.index_columns where index_schema {_USER} "
        "order by 1, 2, ordinal_position"
    ):
        indexed.setdefault((row["s"], row["k"]), []).append(row["c"])
    for row in rows(
        "select index_schema as s, table_name as t, index_name as k, index_type_name as y "
        "from information_schema.indexes where is_generated = false "
        f"and index_schema {_USER} order by 1, 2, 3"
    ):
        if parent := tables.get((row["s"], row["t"])):
            builder.add(
                "index",
                [row["s"], row["t"], row["k"]],
                parent=parent,
                definition={"type": row["y"], "columns": indexed.get((row["s"], row["k"]), [])},
            )
    for row in rows(
        "select sequence_schema as s, sequence_name as k, data_type as y, increment as i "
        f"from information_schema.sequences where sequence_schema {_USER} order by 1, 2"
    ):
        if owner := schemas.get(row["s"]):
            builder.add(
                "sequence",
                [row["s"], row["k"]],
                parent=owner,
                definition={"data_type": row["y"], "increment": row["i"]},
            )
    builder.limitation("Objects the account has no rights on may be hidden.")
    monitor.step(0.98, "Finalising snapshot")
