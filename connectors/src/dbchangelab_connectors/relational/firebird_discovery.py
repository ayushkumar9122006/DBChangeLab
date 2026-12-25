"""Firebird metadata from the RDB$ system tables."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder

Fetch = Callable[[str], list[dict[str, Any]]]

CANONICALIZATION = (
    "Types are rebuilt from the system tables. Domains the server makes for single columns "
    "(RDB$n) are left out.",
    "Constraints without a name are called INTEG_n by the server; name them to compare databases.",
    "Source text is compared by SHA-256 and kept in details.",
)

_NUMBERS = {
    7: "SMALLINT", 8: "INTEGER", 10: "FLOAT", 12: "DATE", 13: "TIME", 16: "BIGINT",
    23: "BOOLEAN", 24: "DECFLOAT(16)", 25: "DECFLOAT(34)", 26: "INT128", 27: "DOUBLE PRECISION",
    28: "TIME WITH TIME ZONE", 29: "TIMESTAMP WITH TIME ZONE", 35: "TIMESTAMP",
}  # fmt: skip
_EVENTS = {1: "INSERT", 2: "UPDATE", 3: "DELETE"}
_DATABASE_EVENTS = {
    8192: "ON CONNECT", 8193: "ON DISCONNECT", 8194: "ON TRANSACTION START",
    8195: "ON TRANSACTION COMMIT", 8196: "ON TRANSACTION ROLLBACK",
}  # fmt: skip
_TYPE = """f.rdb$field_type as ftype, f.rdb$field_sub_type as subtype,
  f.rdb$field_precision as fprecision, f.rdb$field_scale as fscale,
  f.rdb$character_length as chars, trim(cs.rdb$character_set_name) as charset"""
_JOIN = """left join rdb$character_sets cs on cs.rdb$character_set_id = f.rdb$character_set_id"""
_USER = "coalesce({}.rdb$system_flag, 0) = 0"


def type_name(row: dict[str, Any]) -> str:
    kind, subtype, scale = row["ftype"], row["subtype"] or 0, row["fscale"] or 0
    if kind in (14, 37):
        name = f"{'CHAR' if kind == 14 else 'VARCHAR'}({row['chars']})"
        return name + (f" CHARACTER SET {row['charset']}" if row["charset"] else "")
    if kind == 261:
        text = f" CHARACTER SET {row['charset']}" if subtype == 1 and row["charset"] else ""
        return f"BLOB SUB_TYPE {'TEXT' if subtype == 1 else subtype}{text}"
    if kind in (7, 8, 16, 26, 27) and (subtype in (1, 2) or scale < 0):
        return f"{'DECIMAL' if subtype == 2 else 'NUMERIC'}({row['fprecision']},{-scale})"
    return _NUMBERS.get(kind, f"UNKNOWN({kind})")


def trigger_event(kind: int) -> dict[str, Any]:
    if kind in _DATABASE_EVENTS:
        return {"timing": None, "events": [_DATABASE_EVENTS[kind]]}
    if kind & 0x4000:
        # Bit 0: AFTER; the others say which DDL statements fire it.
        return {"timing": "AFTER" if kind & 1 else "BEFORE", "events": [f"DDL {kind & ~1:#x}"]}
    value = kind + 1
    events = [_EVENTS[(value >> shift) & 3] for shift in (1, 3, 5) if (value >> shift) & 3]
    return {"timing": "AFTER" if value & 1 else "BEFORE", "events": events}


def _code(text: Any, keep: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    definition, details = _source(text.strip() if isinstance(text, str) else None)
    return definition, details if keep else {}


def discover_firebird(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor, database: str
) -> dict[str, Any]:
    keep = builder.options.include_source
    builder.scope = {"database": database}
    db = fetch(
        "select trim(d.rdb$character_set_name) as charset, m.mon$sql_dialect as dialect "
        "from rdb$database d cross join mon$database m"
    )[0]
    builder.add(
        "database",
        ["database"],
        definition={"character_set": db["charset"], "sql_dialect": db["dialect"]},
    )

    monitor.step(0.05, "Reading domains")
    for row in fetch(
        f"select trim(f.rdb$field_name) as name, {_TYPE}, f.rdb$null_flag as required, "
        "f.rdb$default_source as dflt, f.rdb$validation_source as chk, "
        f"f.rdb$description as descr from rdb$fields f {_JOIN} "
        f"where {_USER.format('f')} and f.rdb$field_name not starting with 'RDB$' order by 1"
    ):
        builder.add(
            "domain",
            [row["name"]],
            definition={
                "data_type": type_name(row),
                "nullable": not row["required"],
                "default": row["dflt"],
                "check": row["chk"],
            },
            details={"comment": row["descr"]},
        )

    monitor.step(0.15, "Reading tables and views")
    relations = {}
    kinds = {0: "PERMANENT", 2: "EXTERNAL", 4: "TEMPORARY PRESERVE", 5: "TEMPORARY DELETE"}
    for row in fetch(
        "select trim(r.rdb$relation_name) as name, r.rdb$relation_type as rtype, "
        "r.rdb$view_source as src, r.rdb$description as descr, "
        "trim(r.rdb$owner_name) as owner, r.rdb$sql_security as sec "
        f"from rdb$relations r where {_USER.format('r')} order by 1"
    ):
        definition: dict[str, Any] = {"sql_security_definer": row["sec"]}
        details = {"comment": row["descr"], "owner": row["owner"]}
        if row["src"] is not None:
            source, text = _code(row["src"], keep)
            definition |= source
            details |= text
        else:
            definition["persistence"] = kinds.get(row["rtype"] or 0, str(row["rtype"]))
        relations[row["name"]] = builder.add(
            "view" if row["src"] is not None else "table",
            [row["name"]],
            definition=definition,
            details=details,
        )

    monitor.step(0.3, "Reading columns")
    position: dict[str, int] = {}
    for row in fetch(
        "select trim(c.rdb$relation_name) as tbl, trim(c.rdb$field_name) as name, "
        f"trim(c.rdb$field_source) as domain_name, {_TYPE}, "
        "coalesce(c.rdb$null_flag, f.rdb$null_flag, 0) as required, "
        "coalesce(c.rdb$default_source, f.rdb$default_source) as dflt, "
        "f.rdb$computed_source as computed, c.rdb$identity_type as ident, "
        "c.rdb$description as descr "
        "from rdb$relation_fields c join rdb$fields f on f.rdb$field_name = c.rdb$field_source "
        f"{_JOIN} where {_USER.format('c')} order by c.rdb$relation_name, c.rdb$field_position"
    ):
        if (parent := relations.get(row["tbl"])) is None:
            continue
        position[row["tbl"]] = position.get(row["tbl"], 0) + 1
        own_domain = row["domain_name"].startswith("RDB$")
        builder.add(
            "column",
            [row["tbl"], row["name"]],
            parent=parent,
            definition={
                "position": position[row["tbl"]],
                "data_type": type_name(row),
                "domain": None if own_domain else row["domain_name"],
                "nullable": not row["required"],
                "default": row["dflt"],
                "computed": row["computed"],
                "identity": {0: "always", 1: "by default"}.get(row["ident"]),
            },
            details={"comment": row["descr"]},
        )

    monitor.step(0.45, "Reading indexes")
    columns: dict[str, list[str]] = {}
    for row in fetch(
        "select trim(rdb$index_name) as idx, trim(rdb$field_name) as col "
        "from rdb$index_segments order by rdb$index_name, rdb$field_position"
    ):
        columns.setdefault(row["idx"], []).append(row["col"])
    index_table: dict[str, str] = {}
    version = fetch("select rdb$get_context('SYSTEM', 'ENGINE_VERSION') as v from rdb$database")
    major = int(version[0]["v"].split(".")[0])
    partial = "i.rdb$condition_source" if major >= 5 else "cast(null as varchar(1))"
    for row in fetch(
        "select trim(i.rdb$index_name) as name, trim(i.rdb$relation_name) as tbl, "
        "i.rdb$unique_flag as uniq, i.rdb$index_type as descending, "
        f"i.rdb$index_inactive as inactive, i.rdb$expression_source as expr, {partial} as cond "
        f"from rdb$indices i where {_USER.format('i')} order by 2, 1"
    ):
        if (parent := relations.get(row["tbl"])) is None:
            continue
        index_table[row["name"]] = row["tbl"]
        builder.add(
            "index",
            [row["tbl"], row["name"]],
            parent=parent,
            definition={
                "columns": columns.get(row["name"], []),
                "expression": row["expr"],
                "condition": row["cond"],
                "unique": bool(row["uniq"]),
                "descending": bool(row["descending"]),
                "active": not row["inactive"],
            },
        )

    monitor.step(0.55, "Reading constraints")
    checks: dict[str, str] = {}
    for row in fetch(
        "select trim(c.rdb$constraint_name) as name, t.rdb$trigger_source as src "
        "from rdb$check_constraints c "
        "join rdb$triggers t on t.rdb$trigger_name = c.rdb$trigger_name "
        "where t.rdb$trigger_type = 1"
    ):
        checks[row["name"]] = (row["src"] or "").strip()
    for row in fetch(
        "select trim(c.rdb$constraint_name) as name, trim(c.rdb$constraint_type) as ctype, "
        "trim(c.rdb$relation_name) as tbl, trim(c.rdb$index_name) as idx, "
        "trim(u.rdb$index_name) as ref_idx, trim(r.rdb$update_rule) as upd, "
        "trim(r.rdb$delete_rule) as del from rdb$relation_constraints c "
        "left join rdb$ref_constraints r on r.rdb$constraint_name = c.rdb$constraint_name "
        "left join rdb$relation_constraints u on u.rdb$constraint_name = r.rdb$const_name_uq "
        "order by 3, 1"
    ):
        if (parent := relations.get(row["tbl"])) is None or row["ctype"] == "NOT NULL":
            continue  # NOT NULL is part of the column
        definition = {"columns": columns.get(row["idx"], [])}
        if row["ctype"] == "CHECK":
            definition = {"expression": checks.get(row["name"])}
        elif row["ctype"] == "FOREIGN KEY":
            definition["references"] = {
                "table": index_table.get(row["ref_idx"]),
                "columns": columns.get(row["ref_idx"], []),
            }
            definition["on_update"] = row["upd"]
            definition["on_delete"] = row["del"]
        kind = {
            "PRIMARY KEY": "primary_key", "UNIQUE": "unique_constraint",
            "FOREIGN KEY": "foreign_key", "CHECK": "check_constraint",
        }[row["ctype"]]  # fmt: skip
        builder.add(kind, [row["tbl"], row["name"]], parent=parent, definition=definition)

    monitor.step(0.7, "Reading triggers")
    for row in fetch(
        "select trim(t.rdb$trigger_name) as name, trim(t.rdb$relation_name) as tbl, "
        "t.rdb$trigger_type as ttype, t.rdb$trigger_sequence as seq, "
        "t.rdb$trigger_inactive as inactive, t.rdb$trigger_source as src "
        f"from rdb$triggers t where {_USER.format('t')} order by 1"
    ):
        source, text = _code(row["src"], keep)
        parent = relations.get(row["tbl"])
        builder.add(
            "trigger",
            [row["tbl"], row["name"]] if parent else [row["name"]],
            parent=parent,
            definition={
                **trigger_event(row["ttype"]),
                "position": row["seq"],
                "active": not row["inactive"],
                **source,
            },
            details=text,
        )

    monitor.step(0.8, "Reading routines")
    _routines(fetch, builder, keep)

    monitor.step(0.92, "Reading sequences, exceptions and roles")
    for row in fetch(
        "select trim(g.rdb$generator_name) as name, g.rdb$initial_value as initial, "
        f"g.rdb$generator_increment as step from rdb$generators g where {_USER.format('g')} "
        "and g.rdb$generator_name not starting with 'RDB$' order by 1"
    ):
        builder.add(
            "sequence",
            [row["name"]],
            definition={"start": row["initial"], "increment": row["step"]},
        )
    for row in fetch(
        "select trim(e.rdb$exception_name) as name, e.rdb$message as msg "
        f"from rdb$exceptions e where {_USER.format('e')} order by 1"
    ):
        builder.add("exception", [row["name"]], definition={"message": row["msg"]})
    for row in fetch(
        "select trim(r.rdb$role_name) as name, trim(r.rdb$owner_name) as owner "
        f"from rdb$roles r where {_USER.format('r')} order by 1"
    ):
        builder.add("role", [row["name"]], details={"owner": row["owner"]})
    builder.limitation(
        "The system tables are not read in one consistent snapshot; DDL during discovery can "
        "produce a mixed one."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _routines(fetch: Fetch, builder: SnapshotBuilder, keep: bool) -> None:
    """Procedures, functions and packages. Members of a package are part of its text."""
    parameters: dict[tuple[str, str], list[str]] = {}
    returns: dict[str, str] = {}
    for row in fetch(
        "select trim(p.rdb$procedure_name) as routine, trim(p.rdb$parameter_name) as name, "
        f"p.rdb$parameter_type as direction, {_TYPE} from rdb$procedure_parameters p "
        f"join rdb$fields f on f.rdb$field_name = p.rdb$field_source {_JOIN} "
        "where p.rdb$package_name is null order by p.rdb$procedure_name, p.rdb$parameter_type, "
        "p.rdb$parameter_number"
    ):
        parameter = f"{'OUT' if row['direction'] else 'IN'} {row['name']} {type_name(row)}"
        parameters.setdefault(("procedure", row["routine"]), []).append(parameter)
    for row in fetch(
        "select trim(a.rdb$function_name) as routine, trim(a.rdb$argument_name) as name, "
        f"a.rdb$argument_position as pos, fn.rdb$return_argument as ret, {_TYPE} "
        "from rdb$function_arguments a "
        "join rdb$functions fn on fn.rdb$function_name = a.rdb$function_name "
        f"join rdb$fields f on f.rdb$field_name = a.rdb$field_source {_JOIN} "
        "where a.rdb$package_name is null and fn.rdb$package_name is null "
        f"and {_USER.format('fn')} order by a.rdb$function_name, a.rdb$argument_position"
    ):
        if row["pos"] == row["ret"]:
            returns[row["routine"]] = type_name(row)
        else:
            parameters.setdefault(("function", row["routine"]), []).append(
                f"IN {row['name']} {type_name(row)}"
            )
    for row in fetch(
        "select trim(p.rdb$procedure_name) as name, p.rdb$procedure_source as src, "
        "p.rdb$procedure_type as ptype from rdb$procedures p "
        f"where p.rdb$package_name is null and {_USER.format('p')} order by 1"
    ):
        source, text = _code(row["src"], keep)
        builder.add(
            "procedure",
            [row["name"]],
            definition={
                "parameters": parameters.get(("procedure", row["name"]), []),
                "selectable": row["ptype"] == 1,
                **source,
            },
            details=text,
        )
    for row in fetch(
        "select trim(p.rdb$function_name) as name, p.rdb$function_source as src, "
        "p.rdb$deterministic_flag as det from rdb$functions p "
        f"where p.rdb$package_name is null and {_USER.format('p')} order by 1"
    ):
        source, text = _code(row["src"], keep)
        builder.add(
            "function",
            [row["name"]],
            definition={
                "parameters": parameters.get(("function", row["name"]), []),
                "returns": returns.get(row["name"]),
                "deterministic": bool(row["det"]),
                **source,
            },
            details=text,
        )
    for row in fetch(
        "select trim(p.rdb$package_name) as name, p.rdb$package_header_source as head, "
        "p.rdb$package_body_source as body "
        f"from rdb$packages p where {_USER.format('p')} order by 1"
    ):
        source, text = _code(f"{row['head']}\n{row['body'] or ''}", keep)
        builder.add("package", [row["name"]], definition=source, details=text)
