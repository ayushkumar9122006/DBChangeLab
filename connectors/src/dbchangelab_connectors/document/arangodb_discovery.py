"""ArangoDB metadata of one database, from the HTTP API's read endpoints."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from dbchangelab_connectors.document.couchdb_discovery import _source, infer_fields
from dbchangelab_connectors.sdk.errors import PermissionDenied
from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder, clip_text

CANONICALIZATION = (
    "Identifiers, counters, selectivity estimates and document counts are not structure.",
    "Code is compared by SHA-256 of its text; the text is kept in details.",
    "Document fields are inferred from a few documents, marked as inferred and never part of the "
    "fingerprint. Field names that look like data are generalised to '*'.",
)
# Collection properties that are the user's choice; clusters report the second row.
_PROPERTIES = (
    "waitForSync", "cacheEnabled", "schema", "computedValues",
    "numberOfShards", "shardKeys", "replicationFactor", "writeConcern", "shardingStrategy",
    "distributeShardsLike", "smartGraphAttribute", "isSmart",
)  # fmt: skip
_VOLATILE = {"id", "selectivityEstimate", "name", "globallyUniqueId", "figures", "isNewlyCreated"}


def discover_arangodb(
    get: Callable[..., Any],
    aql: Callable[..., list[Any]],
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    database: str,
) -> dict[str, Any]:
    options = builder.options
    builder.scope = {"database": database}
    current = get("/_api/database/current")["result"]
    root = builder.add(
        "database",
        [database],
        definition={k: current.get(k) for k in ("sharding", "replicationFactor", "writeConcern")},
    )
    monitor.step(0.1, "Reading collections")
    system = "false" if options.include_system else "true"
    collections = sorted(
        get("/_api/collection", {"excludeSystem": system})["result"], key=lambda c: c["name"]
    )
    for n, item in enumerate(collections):
        name = item["name"]
        path = "/_api/collection/" + quote(name, safe="")
        monitor.step(0.1 + 0.6 * n / len(collections), f"Reading collection {name}")
        try:
            data = get(path + "/count")
            indexes = get("/_api/index", {"collection": name})["indexes"]
        except PermissionDenied:
            builder.limitation("Some collections are hidden from this account.")
            continue
        keys = data.get("keyOptions") or {}
        collection = builder.add(
            "collection",
            [name],
            parent=root,
            definition={
                "type": {2: "document", 3: "edge"}.get(data["type"], data["type"]),
                "key_options": {k: v for k, v in keys.items() if k != "lastValue"},
                **{k: data[k] for k in _PROPERTIES if k in data},
            },
            statistics={"documents": data.get("count")},
        )
        for index in indexes:
            if index["type"] in ("primary", "edge"):
                continue  # every (edge) collection has them
            builder.add(
                "index",
                [name, index["name"]],
                parent=collection,
                definition={k: v for k, v in index.items() if k not in _VOLATILE},
            )
        if options.sample_documents > 0:
            documents = aql(
                "FOR d IN @@collection LIMIT @n RETURN d",
                {"@collection": name, "n": options.sample_documents},
                options.sample_documents,
            )
            infer_fields(builder, collection, [name], documents)

    monitor.step(0.75, "Reading views and graphs")
    for view in get("/_api/view")["result"]:
        properties = get(f"/_api/view/{quote(view['name'], safe='')}/properties")
        builder.add(
            "view",
            [view["name"]],
            parent=root,
            definition={
                k: v for k, v in properties.items() if k not in (*_VOLATILE, "error", "code")
            },
        )
    for graph in get("/_api/gharial")["graphs"]:
        builder.add(
            "graph",
            [graph["name"]],
            parent=root,
            definition={
                "edge_definitions": sorted(
                    graph["edgeDefinitions"], key=lambda e: str(e["collection"])
                ),
                "orphan_collections": sorted(graph.get("orphanCollections", [])),
            },
        )
    for analyzer in get("/_api/analyzer")["result"]:
        owner, separator, short = analyzer["name"].rpartition("::")
        if separator and owner == database:  # the others are built in
            builder.add(
                "analyzer",
                [short],
                parent=root,
                definition={
                    "type": analyzer["type"],
                    "properties": analyzer["properties"],
                    "features": sorted(analyzer["features"]),
                },
            )

    monitor.step(0.9, "Reading functions and services")
    for function in get("/_api/aqlfunction")["result"]:
        digest, source = _source(function["code"])
        builder.add(
            "function",
            [function["name"]],
            parent=root,
            definition={
                "source_sha256": digest,
                "deterministic": bool(function.get("isDeterministic")),
            },
            details={"source": clip_text(source)[0]} if options.include_source else {},
        )
    try:
        for service in get("/_api/foxx", {"excludeSystem": "true"}):
            if not service["mount"].startswith("/_"):
                builder.add(
                    "service",
                    [service["mount"]],
                    parent=root,
                    definition={k: service.get(k) for k in ("name", "version")},
                )
    except PermissionDenied:
        builder.limitation("Foxx services are hidden from this account.")
    builder.limitation(
        "ArangoDB is not read in one consistent snapshot; changes during discovery can produce a "
        "mixed one."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
