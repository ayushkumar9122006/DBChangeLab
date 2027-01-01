"""Pinot metadata: the controller's tables, their configuration and their schemas."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.errors import AdapterError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SnapshotBuilder,
    to_json_value,
)

Get = Callable[[str], Any]

CANONICALIZATION = (
    "Tables are listed under one schema, 'default'.",
    "Stream, ingestion, task and custom settings can hold credentials; only their hash is kept.",
    "Segments and sizes are statistics, not structure.",
)
_FIELDS = ("dimensionFieldSpecs", "metricFieldSpecs", "dateTimeFieldSpecs", "complexFieldSpecs")
_INDEXES = (
    ("inverted", "invertedIndexColumns"),
    ("range", "rangeIndexColumns"),
    ("sorted", "sortedColumn"),
    ("bloom_filter", "bloomFilterColumns"),
    ("json", "jsonIndexColumns"),
    ("on_heap_dictionary", "onHeapDictionaryColumns"),
    ("no_dictionary", "noDictionaryColumns"),
)
_PLAIN = ("segmentsConfig", "tenants", "routing", "quota", "upsertConfig", "dedupConfig",
          "fieldConfigList", "isDimTable")  # fmt: skip
_HASHED = ("ingestionConfig", "task", "metadata", "tierConfigs")


def _digest(value: Any) -> Any:
    return _source(json.dumps(value, sort_keys=True, default=str))[0]


def _settings(config: dict[str, Any]) -> dict[str, Any]:
    found = {key: config[key] for key in _PLAIN if config.get(key) not in (None, [], {})}
    indexing = dict(config.get("tableIndexConfig") or {})
    for _, key in _INDEXES:
        indexing.pop(key, None)
    if streams := indexing.pop("streamConfigs", None):
        found["streamConfigs_sha256"] = _digest(streams)
    found["tableIndexConfig"] = indexing
    for key in _HASHED:
        if config.get(key):
            found[f"{key}_sha256"] = _digest(config[key])
    return found


def discover_pinot(get: Get, builder: SnapshotBuilder, monitor: DiscoveryMonitor) -> dict[str, Any]:
    builder.scope = {"database": "default"}
    wanted = builder.options.namespaces
    if wanted is not None and "default" not in wanted:
        return builder.scope
    schema = builder.add("schema", ["default"])
    names = sorted(get("/tables")["tables"])
    for n, name in enumerate(names):
        monitor.step(0.05 + 0.9 * n / max(len(names), 1), "Reading tables")
        at = quote(name, safe="")
        configs = get(f"/tables/{at}")
        statistics: dict[str, Any] = {}
        if builder.options.include_statistics:
            try:
                size = get(f"/tables/{at}/size")
                segments = get(f"/segments/{at}")
                if size["reportedSizeInBytes"] >= 0:
                    statistics["bytes"] = size["reportedSizeInBytes"]
                statistics["segments"] = sum(len(v) for entry in segments for v in entry.values())
            except AdapterError:
                builder.limitation("Table sizes could not be read with this account.")
        table = builder.add(
            "table",
            ["default", name],
            parent=schema,
            definition=to_json_value({kind: _settings(c) for kind, c in sorted(configs.items())}),
            statistics=statistics,
        )
        indexes: set[tuple[str, str]] = set()
        for config in configs.values():
            indexing = config.get("tableIndexConfig") or {}
            for kind, key in _INDEXES:
                indexes.update((column, kind) for column in indexing.get(key) or [])
        for column, kind in sorted(indexes):
            builder.add(
                "index",
                ["default", name, f"{column}:{kind}"],
                parent=table,
                definition={"type": kind, "columns": [column]},
            )
        declared = next(
            (c.get("segmentsConfig", {}).get("schemaName") for c in configs.values()), None
        )
        try:
            fields = get(f"/schemas/{quote(declared or name, safe='')}")
        except AdapterError:
            builder.limitation("Some tables have no schema that could be read.")
            continue
        keys = fields.get("primaryKeyColumns") or []
        for role in _FIELDS:
            for field in fields.get(role) or []:
                builder.add(
                    "column",
                    ["default", name, field["name"]],
                    parent=table,
                    definition={
                        "data_type": field.get("dataType"),
                        "role": role.removesuffix("FieldSpecs"),
                        "single_value": field.get("singleValueField", True),
                        "nullable": not field.get("notNull", False),
                        "primary_key": field["name"] in keys,
                    },
                )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
