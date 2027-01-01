"""Trino metadata of one catalog, from information_schema and the system catalog."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder

Fetch = Callable[[str], list[dict[str, Any]]]

CANONICALIZATION = (
    "Types, defaults and view texts are as Trino prints them; compare servers of one version.",
    "Table properties are the WITH clause of SHOW CREATE TABLE.",
)
_PROPERTIES = re.compile(r"\nWITH \(\n(.*)\n\)\s*$", re.DOTALL)


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _s(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def discover_trino(
    fetch: Fetch,
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    catalog: str,
    *,
    product: str = "Trino",
    extended: bool = True,
) -> dict[str, Any]:
    options = builder.options
    info = f"{_q(catalog)}.information_schema"
    where = f"catalog_name = {_s(catalog)}"
    connector = fetch(f"SELECT connector_name FROM system.metadata.catalogs WHERE {where}")
    builder.scope = {"catalog": catalog}
    root = builder.add(
        "catalog", [catalog], definition={"connector": connector[0]["connector_name"]}
    )

    monitor.step(0.1, "Reading schemas")
    wanted = options.namespaces
    schemas = {}
    for row in fetch(f"SELECT schema_name AS s FROM {info}.schemata ORDER BY 1"):
        name = row["s"]
        if (name == "information_schema" and not options.include_system) or (
            wanted is not None and name not in wanted
        ):
            continue
        schemas[name] = builder.add("schema", [name], parent=root)

    monitor.step(0.2, "Reading tables and views")
    comments = (
        {
            (r["s"], r["t"]): r["comment"]
            for r in fetch(
                "SELECT schema_name AS s, table_name AS t, comment "
                f"FROM system.metadata.table_comments WHERE {where}"
            )
        }
        if extended
        else {}
    )
    materialized = (
        {
            (r["s"], r["t"]): r["definition"]
            for r in fetch(
                "SELECT schema_name AS s, name AS t, definition "
                f"FROM system.metadata.materialized_views WHERE {where}"
            )
        }
        if extended
        else {}
    )
    views = {
        (r["s"], r["t"]): r["d"]
        for r in fetch(
            f"SELECT table_schema AS s, table_name AS t, view_definition AS d FROM {info}.views"
        )
    }
    relations = {}
    tables = fetch(f"SELECT table_schema AS s, table_name AS t FROM {info}.tables ORDER BY 1, 2")
    unread = 0
    for n, row in enumerate(tables):
        key = (row["s"], row["t"])
        if key[0] not in schemas:
            continue
        monitor.step(0.2 + 0.5 * n / len(tables), "Reading tables and views")
        definition: dict[str, Any] = {}
        details: dict[str, Any] = {"comment": comments.get(key)}
        kind = "materialized_view" if key in materialized else "view" if key in views else "table"
        if kind == "table":
            try:
                ddl = fetch(f"SHOW CREATE TABLE {_q(catalog)}.{_q(key[0])}.{_q(key[1])}")
                found = _PROPERTIES.search(str(next(iter(ddl[0].values()))))
                definition["properties"] = (
                    sorted(p.strip().rstrip(",") for p in found[1].splitlines()) if found else []
                )
            except AdapterError:
                unread += 1
        else:
            source, text = _source(materialized.get(key) or views.get(key))
            definition |= source
            if options.include_source:
                details |= text
        relations[key] = builder.add(
            kind, key, parent=schemas[key[0]], definition=definition, details=details
        )
    if unread:
        builder.limitation(
            f"The properties of {unread} table(s) are unknown: {product} shows them to owners only."
        )

    monitor.step(0.75, "Reading columns")
    column_comments = {}
    for schema in sorted({s for s, _ in relations}):
        monitor.step(0.75, "Reading columns")
        for row in fetch(
            "SELECT table_name AS t, column_name AS c, remarks AS comment "
            f"FROM system.jdbc.columns WHERE table_cat = {_s(catalog)} "
            f"AND table_schem = {_s(schema)}"
        ):
            column_comments[(schema, row["t"], row["c"])] = row["comment"]
    for row in fetch(
        "SELECT table_schema AS s, table_name AS t, column_name AS c, ordinal_position AS p, "
        "column_default AS d, is_nullable AS n, data_type AS y "
        f"FROM {info}.columns ORDER BY 1, 2, 4"
    ):
        if parent := relations.get((row["s"], row["t"])):
            builder.add(
                "column",
                [row["s"], row["t"], row["c"]],
                parent=parent,
                definition={
                    "position": row["p"],
                    "data_type": row["y"],
                    "nullable": row["n"] == "YES",
                    "default": row["d"],
                },
                details={"comment": column_comments.get((row["s"], row["t"], row["c"]))},
            )
    builder.limitation(
        f"Only what the catalog's connector reports to {product} is known; keys, indexes and "
        "constraints of the source system are not."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
