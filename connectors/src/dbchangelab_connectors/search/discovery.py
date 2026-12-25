"""Metadata discovery for Elasticsearch and OpenSearch (the same REST catalogs)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from dbchangelab_connectors.sdk.errors import PermissionDenied, QueryError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    SchemaObject,
    SnapshotBuilder,
)

Read = Callable[..., Any]

# Index settings that describe structure and behaviour; everything else is operational.
_SETTINGS = (
    "number_of_shards",
    "number_of_replicas",
    "analysis",
    "default_pipeline",
    "final_pipeline",
    "mode",
    "lifecycle",
    "sort",
    "codec",
)


def _optional(read: Read, builder: SnapshotBuilder, path: str, what: str) -> Any:
    try:
        return read(path)
    except PermissionDenied:
        builder.limitation(f"{what} are hidden: the account may not read them.")
    except QueryError as exc:
        if exc.native_code != "404":  # OpenSearch answers 404 when none exist
            raise
    return None


def _fields(
    builder: SnapshotBuilder, index: str, parent: SchemaObject, properties: dict[str, Any],
    prefix: str = "",
) -> None:  # fmt: skip
    for name, spec in sorted(properties.items()):
        path = f"{prefix}{name}"
        definition = {k: v for k, v in spec.items() if k not in ("properties", "fields")}
        definition.setdefault("type", "object")
        builder.add("field", [index, path], parent=parent, definition=definition)
        _fields(builder, index, parent, spec.get("properties", {}), f"{path}.")
        _fields(builder, index, parent, spec.get("fields", {}), f"{path}.")


def discover_search(
    read: Read, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"indices": wanted}

    def included(name: str) -> bool:
        return not name.startswith(".") and (wanted is None or name in wanted)

    monitor.step(0.1, "Reading mappings and settings")
    # Naming the indices lets an account that may only read some of them discover those.
    pattern = ",".join(quote(n, safe="*") for n in wanted) if wanted else "*"
    try:
        mappings = read(f"/{pattern}/_mapping")
    except PermissionDenied as exc:
        raise PermissionDenied(
            "The account may not read mappings of all indices: limit discovery to the indices "
            "it can read."
        ) from exc
    settings = _optional(read, builder, f"/{pattern}/_settings", "Index settings") or {}
    indices: dict[str, SchemaObject] = {}
    for name in sorted(mappings):
        if not included(name):
            continue
        mapping = mappings[name].get("mappings", {})
        index_settings = settings.get(name, {}).get("settings", {}).get("index", {})
        indices[name] = builder.add(
            "index",
            [name],
            definition={
                "settings": {k: index_settings[k] for k in _SETTINGS if k in index_settings},
                "mapping_options": {k: v for k, v in mapping.items() if k != "properties"},
            },
        )
        _fields(builder, name, indices[name], mapping.get("properties", {}))

    monitor.step(0.5, "Reading aliases and data streams")
    aliases = _optional(read, builder, "/_alias", "Aliases") or {}
    for index, data in sorted(aliases.items()):
        if index in indices:
            for alias, options in sorted(data.get("aliases", {}).items()):
                builder.add(
                    "alias", [index, alias], parent=indices[index], definition=dict(options)
                )
    streams = _optional(read, builder, "/_data_stream", "Data streams") or {}
    for stream in streams.get("data_streams", []):
        if included(stream["name"]):
            builder.add(
                "data_stream",
                [stream["name"]],
                definition={"template": stream.get("template")},
            )

    monitor.step(0.7, "Reading index templates and ingest pipelines")
    templates = _optional(read, builder, "/_index_template", "Index templates") or {}
    for item in templates.get("index_templates", []):
        if included(item["name"]):
            builder.add("index_template", [item["name"]], definition=item["index_template"])
    pipelines = _optional(read, builder, "/_ingest/pipeline", "Ingest pipelines") or {}
    for name, definition in sorted(pipelines.items()):
        if included(name) and not definition.get("_meta", {}).get("managed"):
            builder.add("ingest_pipeline", [name], definition=definition)

    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
