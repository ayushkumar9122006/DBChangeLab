"""Apache Solr metadata: collections or cores, their schema and their configuration."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from dbchangelab_connectors.document.couchdb_discovery import _source
from dbchangelab_connectors.sdk.errors import PermissionDenied, QueryError
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SchemaObject, SnapshotBuilder

CANONICALIZATION = (
    "Schemas are as the server returns them: a property that only repeats the field type's "
    "default is not shown by Solr and not by this snapshot.",
    "Request handlers are compared by SHA-256, as their parameters can hold addresses and "
    "credentials. Handlers that Solr adds by itself are left out.",
    "Replicas, leaders, health, versions and document counts are not structure.",
)


def _rest(spec: dict[str, Any], *without: str) -> dict[str, Any]:
    return {k: v for k, v in spec.items() if k not in without}


def _schema(
    builder: SnapshotBuilder, name: str, parent: SchemaObject, schema: dict[str, Any]
) -> None:
    for kind, key in (("field_type", "fieldTypes"), ("field", "fields")):
        for spec in schema.get(key, []):
            builder.add(kind, [name, spec["name"]], parent=parent, definition=_rest(spec, "name"))
    for spec in schema.get("dynamicFields", []):
        builder.add(
            "dynamic_field", [name, spec["name"]], parent=parent, definition=_rest(spec, "name")
        )
    for spec in schema.get("copyFields", []):
        builder.add(
            "copy_field",
            [name, spec["source"], spec["dest"]],
            parent=parent,
            definition=_rest(spec, "source", "dest"),
        )


def _configuration(
    builder: SnapshotBuilder, name: str, parent: SchemaObject, config: dict[str, Any]
) -> None:
    for path, handler in sorted((config.get("requestHandler") or {}).items()):
        if str(handler.get("useParams", "")).startswith("_") or path == "/admin/plugins":
            continue  # implicit
        builder.add(
            "request_handler",
            [name, path],
            parent=parent,
            definition={
                "class": handler.get("class"),
                "configuration_sha256": _source(handler)[0],
            },
        )
    for n, chain in enumerate(config.get("updateRequestProcessorChain") or []):
        builder.add(
            "update_chain",
            [name, chain.get("name") or f"#{n + 1}"],
            parent=parent,
            definition={
                "default": str(chain.get("default", "false")) == "true",
                "configuration_sha256": _source(chain)[0],
            },
        )


def discover_solr(
    get: Callable[..., Any],
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    *,
    cloud: bool,
    collections: dict[str, Any],
    aliases: dict[str, str],
) -> dict[str, Any]:
    wanted = builder.options.namespaces
    builder.scope = {"mode": "solrcloud" if cloud else "standalone", "collections": wanted}
    names = sorted(n for n in collections if wanted is None or n in wanted)
    for i, name in enumerate(names):
        monitor.step(0.1 + 0.8 * i / len(names), "Reading schemas and configuration")
        about = collections[name]
        base = f"/{quote(name, safe='')}"
        schema: dict[str, Any] = {}
        config: dict[str, Any] = {}
        statistics: dict[str, Any] = {}
        try:
            schema = get(f"{base}/schema")["schema"]
        except PermissionDenied:
            builder.limitation("Schemas are hidden: the account lacks schema-read.")
        try:
            config = get(f"{base}/config")["config"]
        except PermissionDenied:
            builder.limitation("Request handlers are hidden: the account lacks config-read.")
        if builder.options.include_statistics:
            try:
                answer = get(f"{base}/select", {"q": "*:*", "rows": 0})
                statistics["documents"] = answer["response"]["numFound"]
            except (PermissionDenied, QueryError):
                builder.limitation("Some collections could not be counted.")
        definition: dict[str, Any] = {
            "schema_name": schema.get("name"),
            "schema_version": schema.get("version"),
            "unique_key": schema.get("uniqueKey"),
            "similarity": schema.get("similarity"),
        }
        if cloud:
            definition |= {
                "config_set": about.get("configName"),
                "router": (about.get("router") or {}).get("name"),
                "replication_factor": about.get("replicationFactor"),
                "shards": {s: v.get("range") for s, v in (about.get("shards") or {}).items()},
            }
        parent = builder.add(
            "collection" if cloud else "core", [name], definition=definition, statistics=statistics
        )
        _schema(builder, name, parent, schema)
        _configuration(builder, name, parent, config)
    for alias, targets in sorted(aliases.items()):
        members = targets.split(",")
        if wanted is None or set(members) & set(wanted):
            builder.add("alias", [alias], definition={"collections": members})
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
