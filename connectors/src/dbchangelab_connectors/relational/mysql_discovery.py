"""MySQL metadata discovery from ``information_schema``.

MySQL filters ``information_schema`` by the account's privileges, so the discovery also
reports which object types may be incomplete for the connected account.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

Fetch = Callable[[str, tuple[Any, ...] | None], list[dict[str, Any]]]

SYSTEM_DATABASES = frozenset({"mysql", "sys", "performance_schema", "information_schema"})

CANONICALIZATION = (
    "Identifiers are kept as stored; their case sensitivity follows lower_case_table_names "
    "(recorded in the snapshot scope).",
    "Column types are the server's COLUMN_TYPE rendering (MySQL 8.0.19+ omits integer "
    "display widths).",
    "Primary keys and unique keys are represented as indexes, as MySQL implements them; "
    "foreign keys and CHECK constraints are separate objects.",
    "Index key parts keep their order, prefix length, direction and expression.",
    "View, routine, trigger and event bodies are fingerprinted by SHA-256; the text is "
    "kept in details.",
    "Definers, comments, row counts, sizes and AUTO_INCREMENT counters are not structure.",
)


def _source(text: str | None, keep: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    if text is None:
        return {"source_sha256": None}, {}
    digest = hashlib.sha256(text.encode()).hexdigest()
    if not keep:
        return {"source_sha256": digest}, {}
    clipped, extra = clip_text(text)
    extra.pop("source_sha256", None)
    return {"source_sha256": digest}, {"source": clipped, **extra}


def _lower(value: str | None) -> str | None:
    return value.lower() if value is not None else None


def _privileges(fetch: Fetch, databases: list[str]) -> tuple[set[str], set[str]]:
    """(global privileges, privileges granted on every discovered database)."""
    global_privs = {
        r["p"]
        for r in fetch("select privilege_type as p from information_schema.user_privileges", None)
    }
    per_db: set[str] | None = None
    for db in databases:
        privs = {
            r["p"]
            for r in fetch(
                "select privilege_type as p from information_schema.schema_privileges "
                "where table_schema = %s",
                (db,),
            )
        }
        per_db = privs if per_db is None else per_db & privs
    return global_privs, per_db or set()


def discover_mysql(
    fetch: Fetch,
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    *,
    default_database: str | None,
    version: tuple[int, ...],
    mariadb: bool = False,
    tidb: bool = False,
) -> dict[str, Any]:
    opts = builder.options
    wanted: list[str] | None = opts.namespaces
    if wanted is None and default_database:
        wanted = [default_database]
    lctn = fetch("select @@lower_case_table_names as v", None)[0]["v"]
    builder.scope = {"databases": wanted, "lower_case_table_names": int(lctn)}

    monitor.step(0.05, "Reading databases")
    dbs: dict[str, SchemaObject] = {}
    for row in fetch(
        "select schema_name as name, default_character_set_name as charset, "
        "default_collation_name as collation from information_schema.schemata order by 1",
        None,
    ):
        name = row["name"]
        if wanted is not None and name not in wanted:
            continue
        if wanted is None and name in SYSTEM_DATABASES and not opts.include_system:
            continue
        dbs[name] = builder.add(
            "database",
            [name],
            definition={
                "default_character_set": row["charset"],
                "default_collation": row["collation"],
            },
        )
    missing = [d for d in wanted or [] if d not in dbs]
    if missing:
        builder.warn(
            "Databases not visible to this account (missing or no privileges): "
            + ", ".join(missing)
        )
    names = list(dbs)
    if not names:
        return builder.scope
    marks = ", ".join(["%s"] * len(names))
    args = tuple(names)
    global_privs, db_privs = _privileges(fetch, names)
    privs = global_privs | db_privs

    monitor.step(0.15, "Reading tables and views")
    partitions: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in fetch(
        "select table_schema as db, table_name as tbl, partition_name as name, "
        "subpartition_name as sub, partition_method as method, "
        "subpartition_method as sub_method, partition_expression as expr, "
        "subpartition_expression as sub_expr, partition_description as description, "
        "partition_ordinal_position as pos, subpartition_ordinal_position as sub_pos "
        f"from information_schema.partitions where table_schema in ({marks}) "
        "and partition_name is not null order by 1, 2, pos, sub_pos",
        args,
    ):
        partitions.setdefault((row["db"], row["tbl"]), []).append(row)

    tables: dict[tuple[str, str], SchemaObject] = {}
    for row in fetch(
        "select table_schema as db, table_name as name, table_type as type, engine, "
        "row_format, table_collation as collation, create_options as options, "
        "table_comment as comment, table_rows as rows_estimate, data_length, index_length, "
        "auto_increment from information_schema.tables "
        f"where table_schema in ({marks}) order by 1, 2",
        args,
    ):
        key = (row["db"], row["name"])
        if row["type"] == "VIEW":
            continue  # views are read below with their definitions
        kind = {"SYSTEM VIEW": "system_view", "SEQUENCE": "sequence"}.get(row["type"], "table")
        definition: dict[str, Any] = {
            "engine": row["engine"],
            "row_format": row["row_format"],
            "collation": row["collation"],
            "options": " ".join(
                o for o in (row["options"] or "").split() if not o.startswith("partitioned")
            ),
        }
        if row["type"] == "SYSTEM VERSIONED":
            definition["system_versioned"] = True
        parts = partitions.get(key)
        if parts:
            first = parts[0]
            definition["partitioning"] = {
                "method": first["method"],
                "expression": first["expr"],
                "subpartition_method": first["sub_method"],
                "subpartition_expression": first["sub_expr"],
                "partitions": [
                    {"name": p["name"], "subpartition": p["sub"], "description": p["description"]}
                    for p in parts
                ],
            }
        tables[key] = builder.add(
            kind,
            [row["db"], row["name"]],
            parent=dbs[row["db"]],
            definition=definition,
            details={"comment": row["comment"] or None},
            statistics={
                "estimated_rows": row["rows_estimate"],
                "data_bytes": row["data_length"],
                "index_bytes": row["index_length"],
                "auto_increment": row["auto_increment"],
            },
        )

    views_hidden = False
    for row in fetch(
        "select table_schema as db, table_name as name, view_definition as body, "
        "check_option, is_updatable, security_type, definer "
        f"from information_schema.views where table_schema in ({marks}) order by 1, 2",
        args,
    ):
        body = row["body"] or None
        views_hidden |= body is None
        src_def, src_details = _source(body, opts.include_source)
        tables[(row["db"], row["name"])] = builder.add(
            "view",
            [row["db"], row["name"]],
            parent=dbs[row["db"]],
            definition={
                **src_def,
                "check_option": row["check_option"],
                "security_type": row["security_type"],
            },
            details={**src_details, "updatable": row["is_updatable"], "definer": row["definer"]},
        )
    if views_hidden:
        builder.limitation(
            "Some view definitions are hidden from this account (SHOW VIEW privilege "
            "needed); their changes cannot be detected."
        )

    monitor.step(0.3, "Reading columns")
    for row in fetch(
        "select table_schema as db, table_name as tbl, column_name as name, "
        "ordinal_position as pos, column_type as type, is_nullable as nullable, "
        "column_default as dflt, extra, character_set_name as charset, "
        "collation_name as collation, generation_expression as gen, "
        f"column_comment as comment, {'null' if mariadb or tidb else 'srs_id'} as srs_id "
        f"from information_schema.columns where table_schema in ({marks}) "
        "order by 1, 2, pos",
        args,
    ):
        parent = tables.get((row["db"], row["tbl"]))
        if parent is None:
            continue
        default = row["dflt"]
        if mariadb and default == "NULL":
            default = None  # MariaDB spells "no default" as the text NULL
        builder.add(
            "column",
            [row["db"], row["tbl"], row["name"]],
            parent=parent,
            definition={
                "position": row["pos"],
                "data_type": row["type"],
                "nullable": row["nullable"] == "YES",
                "default": default,
                "extra": row["extra"] or None,
                "character_set": row["charset"],
                "collation": row["collation"],
                "generation_expression": row["gen"] or None,
                "srs_id": row["srs_id"],
            },
            details={"comment": row["comment"] or None},
        )

    monitor.step(0.45, "Reading indexes")
    expr_col = "expression" if tidb or (version >= (8, 0, 13) and not mariadb) else "null"
    visible_col = "if(ignored = 'NO', 'YES', 'NO')" if mariadb else "is_visible"
    indexes: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in fetch(
        "select table_schema as db, table_name as tbl, index_name as name, "
        "non_unique, seq_in_index as seq, column_name as col, sub_part, "
        f"collation as direction, index_type, {visible_col} as visible, {expr_col} as expr, "
        "index_comment as comment "
        f"from information_schema.statistics where table_schema in ({marks}) "
        "order by 1, 2, 3, seq",
        args,
    ):
        idx = indexes.setdefault(
            (row["db"], row["tbl"], row["name"]),
            {
                "unique": not int(row["non_unique"]),
                "primary": row["name"] == "PRIMARY",
                "type": row["index_type"],
                "visible": row["visible"] == "YES",
                "comment": row["comment"] or None,
                "parts": [],
            },
        )
        idx["parts"].append(
            {
                # TiDB names the column of an expression 'NULL'.
                "column": None if row["expr"] else row["col"],
                "expression": row["expr"],
                "prefix_length": row["sub_part"],
                "order": {"A": "asc", "D": "desc"}.get(row["direction"] or ""),
            }
        )
    for (db, tbl, name), idx in indexes.items():
        parent = tables.get((db, tbl))
        if parent is None:
            continue
        comment = idx.pop("comment")
        builder.add(
            "index", [db, tbl, name], parent=parent, definition=idx, details={"comment": comment}
        )

    monitor.step(0.6, "Reading constraints")
    fk_cols: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in fetch(
        "select constraint_schema as db, constraint_name as name, table_name as tbl, "
        "column_name as col, referenced_table_schema as ref_db, "
        "referenced_table_name as ref_tbl, referenced_column_name as ref_col, "
        "ordinal_position as pos from information_schema.key_column_usage "
        f"where constraint_schema in ({marks}) and referenced_table_name is not null "
        "order by 1, 3, 2, pos",
        args,
    ):
        fk_cols.setdefault((row["db"], row["name"]), []).append(row)
    rules = fetch(
        "select constraint_schema as db, constraint_name as name, table_name as tbl, "
        "update_rule, delete_rule, match_option from information_schema.referential_constraints "
        f"where constraint_schema in ({marks}) order by 1, 3, 2",
        args,
    )
    if mariadb:
        # A SELECT-only account sees the key columns but not the rules: keep those keys.
        seen = {(r["db"], r["name"]) for r in rules}
        hidden = [
            {"db": db, "name": name, "tbl": cols[0]["tbl"], "update_rule": None,
             "delete_rule": None, "match_option": None}
            for (db, name), cols in fk_cols.items()
            if (db, name) not in seen
        ]  # fmt: skip
        if hidden:
            builder.limitation(
                "The ON DELETE and ON UPDATE rules of some foreign keys are hidden from this "
                "account; changes to them cannot be detected."
            )
        rules = [*rules, *hidden]
    for row in rules:
        parent = tables.get((row["db"], row["tbl"]))
        cols = fk_cols.get((row["db"], row["name"]), [])
        if parent is None:
            continue
        builder.add(
            "foreign_key",
            [row["db"], row["tbl"], row["name"]],
            parent=parent,
            definition={
                "columns": [c["col"] for c in cols],
                "references": {
                    "database": cols[0]["ref_db"] if cols else None,
                    "table": cols[0]["ref_tbl"] if cols else None,
                    "columns": [c["ref_col"] for c in cols],
                },
                "on_update": _lower(row["update_rule"]),
                "on_delete": _lower(row["delete_rule"]),
                "match": _lower(row["match_option"]),
            },
        )
    if version >= (8, 0, 16):
        if mariadb:  # constraint names repeat across tables, and all are enforced
            checks = (
                "select constraint_schema as db, table_name as tbl, constraint_name as name, "
                "'YES' as enforced, check_clause as clause "
                "from information_schema.check_constraints "
                f"where constraint_schema in ({marks}) order by 1, 2, 3"
            )
        elif tidb:  # whether one is enforced is read by the adapter
            checks = (
                "select constraint_schema as db, table_name as tbl, constraint_name as name, "
                "'YES' as enforced, check_clause as clause "
                "from information_schema.tidb_check_constraints "
                f"where constraint_schema in ({marks}) order by 1, 2, 3"
            )
        else:
            checks = (
                "select tc.table_schema as db, tc.table_name as tbl, "
                "tc.constraint_name as name, tc.enforced, cc.check_clause as clause "
                "from information_schema.table_constraints tc "
                "join information_schema.check_constraints cc "
                "on cc.constraint_schema = tc.constraint_schema "
                "and cc.constraint_name = tc.constraint_name "
                f"where tc.constraint_type = 'CHECK' and tc.table_schema in ({marks}) "
                "order by 1, 2, 3"
            )
        for row in fetch(checks, args):
            parent = tables.get((row["db"], row["tbl"]))
            if parent is None:
                continue
            builder.add(
                "check_constraint",
                [row["db"], row["tbl"], row["name"]],
                parent=parent,
                definition={"clause": row["clause"], "enforced": row["enforced"] == "YES"},
            )

    if tidb:  # has no stored programs, and so none that could be hidden
        return builder.scope

    monitor.step(0.72, "Reading routines")
    routine_privs = {"EXECUTE", "ALTER ROUTINE", "CREATE ROUTINE"}
    if not (
        global_privs & (routine_privs | {"SELECT", "SHOW_ROUTINE"}) or db_privs & routine_privs
    ):
        builder.limitation(
            "Stored procedures and functions are only listed for accounts with EXECUTE, "
            "ALTER ROUTINE or SHOW_ROUTINE privileges; this account has none of them on the "
            "discovered databases, so routines may be missing."
        )
    params: dict[tuple[str, str, str], list[str]] = {}
    for row in fetch(
        "select specific_schema as db, specific_name as name, routine_type as type, "
        "parameter_mode as mode, parameter_name as pname, dtd_identifier as dtype, "
        "ordinal_position as pos from information_schema.parameters "
        f"where specific_schema in ({marks}) order by 1, 2, pos",
        args,
    ):
        if row["pos"] == 0:
            continue  # function return value
        text = " ".join(p for p in (row["mode"], row["pname"], row["dtype"]) if p)
        params.setdefault((row["db"], row["name"], row["type"]), []).append(text)
    bodies_hidden = False
    for row in fetch(
        "select routine_schema as db, routine_name as name, routine_type as type, "
        "dtd_identifier as returns, routine_definition as body, is_deterministic, "
        "sql_data_access, security_type, sql_mode, definer, routine_comment as comment "
        f"from information_schema.routines where routine_schema in ({marks}) "
        "order by 1, 3, 2",
        args,
    ):
        bodies_hidden |= row["body"] is None
        src_def, src_details = _source(row["body"], opts.include_source)
        kind = "procedure" if row["type"] == "PROCEDURE" else "function"
        builder.add(
            kind,
            [row["db"], row["name"]],
            parent=dbs[row["db"]],
            definition={
                "parameters": params.get((row["db"], row["name"], row["type"]), []),
                "returns": row["returns"],
                "deterministic": row["is_deterministic"] == "YES",
                "data_access": row["sql_data_access"],
                "security_type": row["security_type"],
                "sql_mode": row["sql_mode"],
                **src_def,
            },
            details={**src_details, "definer": row["definer"], "comment": row["comment"] or None},
        )
    if bodies_hidden:
        builder.limitation(
            "Some routine bodies are hidden from this account (SHOW_ROUTINE or ownership "
            "needed); body changes of those routines cannot be detected."
        )

    monitor.step(0.85, "Reading triggers and events")
    if not privs & {"TRIGGER"}:
        builder.limitation(
            "Triggers are only listed for accounts with the TRIGGER privilege; this account "
            "does not have it, so triggers may be missing."
        )
    for row in fetch(
        "select trigger_schema as db, trigger_name as name, event_object_table as tbl, "
        "event_manipulation as event, action_timing as timing, action_order as ord, "
        "action_statement as body, sql_mode, definer from information_schema.triggers "
        f"where trigger_schema in ({marks}) order by 1, 3, 2",
        args,
    ):
        parent = tables.get((row["db"], row["tbl"]))
        if parent is None:
            continue
        src_def, src_details = _source(row["body"], opts.include_source)
        builder.add(
            "trigger",
            [row["db"], row["tbl"], row["name"]],
            parent=parent,
            definition={
                "timing": row["timing"],
                "event": row["event"],
                "order": row["ord"],
                "sql_mode": row["sql_mode"],
                **src_def,
            },
            details={**src_details, "definer": row["definer"]},
        )
    if not privs & {"EVENT"}:
        builder.limitation(
            "Scheduled events are only listed for accounts with the EVENT privilege; this "
            "account does not have it, so events may be missing."
        )
    for row in fetch(
        "select event_schema as db, event_name as name, event_type as type, "
        "execute_at, interval_value, interval_field, starts, ends, status, "
        "on_completion, event_definition as body, definer from information_schema.events "
        f"where event_schema in ({marks}) order by 1, 2",
        args,
    ):
        src_def, src_details = _source(row["body"], opts.include_source)
        builder.add(
            "event",
            [row["db"], row["name"]],
            parent=dbs[row["db"]],
            definition={
                "type": row["type"],
                "execute_at": row["execute_at"],
                "interval": (
                    f"{row['interval_value']} {row['interval_field']}"
                    if row["interval_value"]
                    else None
                ),
                "status": row["status"],
                "on_completion": row["on_completion"],
                **src_def,
            },
            details={
                **src_details,
                "definer": row["definer"],
                "starts": row["starts"],
                "ends": row["ends"],
            },
        )
    builder.limitation(
        "The data dictionary is not read in one consistent snapshot; DDL running "
        "during discovery can produce a mixed snapshot."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
