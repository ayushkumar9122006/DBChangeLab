"""SQLite metadata discovery from ``sqlite_schema`` and the read-only pragma functions.

SQLite keeps CHECK constraints, collations and some table options only in the stored
``CREATE`` statement, so the statement (whitespace-normalised) is part of the definition.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

Fetch = Callable[[str, tuple[Any, ...] | None], list[dict[str, Any]]]

CANONICALIZATION = (
    "Only the main database is discovered; names are kept as stored.",
    "Stored CREATE statements are fingerprinted after collapsing whitespace (SQLite keeps "
    "CHECK constraints and collations only in that text); the text is kept in details.",
    "Foreign keys have no names in SQLite; their identity is derived from their columns "
    "and referenced table.",
    "Internal sqlite_* tables are system objects; PRAGMA user_version and application_id "
    "are details, not structure.",
)

_WS = re.compile(r"\s+")
GENERATED = {2: "virtual", 3: "stored"}


def _normalise(sql: str | None) -> str | None:
    return _WS.sub(" ", sql).strip() if sql else None


def _sql_parts(sql: str | None, keep: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    normalised = _normalise(sql)
    definition = {
        "sql_sha256": hashlib.sha256(normalised.encode()).hexdigest() if normalised else None
    }
    if not keep or sql is None:
        return definition, {}
    clipped, extra = clip_text(sql)
    extra.pop("source_sha256", None)
    return definition, {"sql": clipped, **extra}


def discover_sqlite(
    fetch: Fetch, builder: SnapshotBuilder, monitor: DiscoveryMonitor, *, file_size: int
) -> dict[str, Any]:
    opts = builder.options
    builder.scope = {"database": "main"}
    pragmas = {
        name: fetch(f"select * from pragma_{name}", None)[0]
        for name in ("encoding", "user_version", "application_id", "page_size", "auto_vacuum")
    }
    builder.add(
        "database",
        ["database"],
        definition={"encoding": next(iter(pragmas["encoding"].values()))},
        details={k: next(iter(v.values())) for k, v in pragmas.items() if k != "encoding"},
        statistics={"file_size_bytes": file_size},
    )

    monitor.step(0.1, "Reading schema")
    table_list = {
        r["name"]: r
        for r in fetch(
            "select name, type, ncol, wr, strict from pragma_table_list where schema = 'main'",
            None,
        )
    }
    schema_rows = fetch(
        "select type, name, tbl_name, sql from sqlite_schema order by type, name", None
    )
    tables: dict[str, SchemaObject] = {}
    for row in schema_rows:
        if row["type"] not in ("table", "view"):
            continue
        name = row["name"]
        info = table_list.get(name, {})
        system = name.startswith("sqlite_") or info.get("type") == "shadow"
        if system and not opts.include_system:
            continue
        sql_def, sql_details = _sql_parts(row["sql"], opts.include_source)
        if row["type"] == "view":
            kind = "view"
            definition: dict[str, Any] = sql_def
        else:
            kind = {"virtual": "virtual_table", "shadow": "shadow_table"}.get(
                info.get("type", ""), "table"
            )
            definition = {
                **sql_def,
                "without_rowid": bool(info.get("wr")),
                "strict": bool(info.get("strict")),
            }
        tables[name] = builder.add(kind, [name], definition=definition, details=sql_details)

    monitor.step(0.4, "Reading columns, indexes and foreign keys")
    index_sql = {r["name"]: r["sql"] for r in schema_rows if r["type"] == "index"}
    for name, parent in tables.items():
        for col in fetch("select * from pragma_table_xinfo(?)", (name,)):
            if col["hidden"] == 1:
                continue  # hidden columns of virtual tables
            builder.add(
                "column",
                [name, col["name"]],
                parent=parent,
                definition={
                    "position": col["cid"] + 1,
                    "declared_type": col["type"],
                    "nullable": not col["notnull"],
                    "default": col["dflt_value"],
                    "primary_key_position": col["pk"] or None,
                    "generated": GENERATED.get(col["hidden"]),
                },
            )
        if parent.kind == "view":
            continue
        for idx in fetch("select * from pragma_index_list(?) order by name", (name,)):
            parts = [
                {
                    "column": p["name"],
                    "expression": p["cid"] == -2,
                    "order": "desc" if p["desc"] else "asc",
                    "collation": p["coll"],
                }
                for p in fetch(
                    "select * from pragma_index_xinfo(?) where key = 1 order by seqno",
                    (idx["name"],),
                )
            ]
            sql_def, sql_details = _sql_parts(index_sql.get(idx["name"]), opts.include_source)
            builder.add(
                "index",
                [name, idx["name"]],
                parent=parent,
                definition={
                    "unique": bool(idx["unique"]),
                    "origin": {
                        "c": "create_index",
                        "u": "unique_constraint",
                        "pk": "primary_key",
                    }.get(idx["origin"], idx["origin"]),
                    "partial": bool(idx["partial"]),
                    "columns": parts,
                    **sql_def,
                },
                details=sql_details,
            )
        fks: dict[int, list[dict[str, Any]]] = {}
        for fk in fetch("select * from pragma_foreign_key_list(?) order by id, seq", (name,)):
            fks.setdefault(fk["id"], []).append(fk)
        for rows in fks.values():
            first = rows[0]
            cols = [r["from"] for r in rows]
            ref_cols = [r["to"] for r in rows]
            ident = f"fk({','.join(cols)})->{first['table']}({','.join(c or '' for c in ref_cols)})"
            builder.add(
                "foreign_key",
                [name, ident],
                parent=parent,
                definition={
                    "columns": cols,
                    "references": {"table": first["table"], "columns": ref_cols},
                    "on_update": first["on_update"].lower(),
                    "on_delete": first["on_delete"].lower(),
                    "match": first["match"].lower(),
                },
            )

    monitor.step(0.85, "Reading triggers")
    for row in schema_rows:
        if row["type"] != "trigger":
            continue
        table = tables.get(row["tbl_name"])
        if table is None:
            continue
        sql_def, sql_details = _sql_parts(row["sql"], opts.include_source)
        builder.add(
            "trigger",
            [row["tbl_name"], row["name"]],
            parent=table,
            definition=sql_def,
            details=sql_details,
        )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
