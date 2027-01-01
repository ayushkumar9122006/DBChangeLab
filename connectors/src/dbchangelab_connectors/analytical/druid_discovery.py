"""Druid metadata: INFORMATION_SCHEMA and the coordinator's and overlord's settings."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
    to_json_value,
)

Fetch = Callable[[str], list[dict[str, Any]]]
Get = Callable[[str], Any]

CANONICALIZATION = (
    "Column types are as INFORMATION_SCHEMA gives them.",
    "Supervisor input and tuning settings can hold credentials; only their hash is kept.",
)
_COORDINATOR = "/proxy/coordinator/druid/coordinator/v1"
_SCHEMAS = ("druid", "lookup")


def _canonical(value: Any) -> str:
    import json

    return json.dumps(value, sort_keys=True, default=str)


def discover_druid(
    fetch: Fetch, get: Get, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    options = builder.options
    builder.scope = {"catalog": "druid"}
    wanted = options.namespaces
    schemas = {
        name: builder.add("schema", [name]) for name in _SCHEMAS if wanted is None or name in wanted
    }

    def optional(what: str, path: str) -> Any:
        try:
            return get(path)
        except AdapterError:
            builder.limitation(f"{what} could not be read with this account.")
            return None

    monitor.step(0.2, "Reading datasources")
    statistics: dict[str, dict[str, Any]] = {}
    if options.include_statistics:
        try:
            for row in fetch(
                'SELECT "datasource" AS d, COUNT(*) AS segments, SUM("num_rows") AS "rows", '
                'SUM("size") AS "bytes" FROM sys.segments WHERE is_active = 1 GROUP BY 1'
            ):
                statistics[row["d"]] = {
                    "segments": row["segments"],
                    "row_count": row["rows"],
                    "bytes": row["bytes"],
                }
        except AdapterError:
            builder.limitation("Row counts could not be read with this account.")
    tables: dict[tuple[str, str], SchemaObject] = {}
    for row in fetch(
        "SELECT TABLE_SCHEMA AS s, TABLE_NAME AS t, TABLE_TYPE AS y "
        "FROM INFORMATION_SCHEMA.TABLES WHERE TABLE_SCHEMA IN ('druid', 'lookup') ORDER BY 1, 2"
    ):
        if parent := schemas.get(row["s"]):
            kind = "table" if row["s"] == "druid" else "lookup"
            tables[row["s"], row["t"]] = builder.add(
                kind,
                [row["s"], row["t"]],
                parent=parent,
                statistics=statistics.get(row["t"], {}) if kind == "table" else {},
            )

    monitor.step(0.4, "Reading columns")
    for row in fetch(
        "SELECT TABLE_SCHEMA AS s, TABLE_NAME AS t, COLUMN_NAME AS c, ORDINAL_POSITION AS p, "
        "DATA_TYPE AS y, IS_NULLABLE AS n FROM INFORMATION_SCHEMA.COLUMNS "
        "WHERE TABLE_SCHEMA IN ('druid', 'lookup') ORDER BY 1, 2, 4"
    ):
        if table := tables.get((row["s"], row["t"])):
            builder.add(
                "column",
                [row["s"], row["t"], row["c"]],
                parent=table,
                definition={
                    "position": row["p"],
                    "data_type": row["y"],
                    "nullable": row["n"] == "YES",
                },
            )

    monitor.step(0.6, "Reading retention and compaction")

    def settings(kind: str, name: str, datasource: str | None, value: Any) -> None:
        parent = tables.get(("druid", datasource)) if datasource else None
        builder.add(
            kind,
            ["druid", name],
            parent=parent or schemas.get("druid"),
            definition=to_json_value(value),
        )

    if "druid" in schemas:
        rules = optional("Retention rules", f"{_COORDINATOR}/rules") or {}
        for datasource, listed in sorted(rules.items()):
            if listed:
                settings("retention_rules", datasource, datasource, {"rules": listed})
        compaction = optional("Compaction settings", f"{_COORDINATOR}/config/compaction") or {}
        for entry in sorted(compaction.get("compactionConfigs", []), key=_canonical):
            name = str(entry.get("dataSource"))
            settings("compaction_config", name, name, entry)
        monitor.step(0.8, "Reading supervisors")
        listing = optional("Supervisors", "/druid/indexer/v1/supervisor?full") or []
        for entry in sorted(listing, key=lambda e: str(e.get("id"))):
            spec = entry.get("spec") or {}
            schema = spec.get("dataSchema") or (spec.get("spec") or {}).get("dataSchema") or {}
            source, _ = _source(_canonical(spec))
            settings(
                "supervisor",
                str(entry.get("id")),
                schema.get("dataSource"),
                {
                    "type": spec.get("type"),
                    "dimensions": schema.get("dimensionsSpec"),
                    "metrics": schema.get("metricsSpec"),
                    "granularity": schema.get("granularitySpec"),
                    "suspended": spec.get("suspended"),
                    **source,
                },
            )
    builder.limitation("A datasource without loaded data is not listed.")
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
