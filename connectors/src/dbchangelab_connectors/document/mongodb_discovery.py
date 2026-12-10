"""MongoDB metadata discovery.

Catalog objects: databases, collections (including time-series and capped), views,
indexes and validation rules. Document structure is *inferred* from a bounded
``$sample``: only field paths, BSON type names and frequencies are kept, never values.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import Any

from dbchangelab_connectors.sdk.errors import PermissionDenied
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
)

MAX_FIELD_PATHS = 500
MAX_DEPTH = 12

CANONICALIZATION = (
    "Collection options and validators are converted to relaxed Extended JSON; object key "
    "order is not significant there.",
    "Index keys and view pipelines keep their order (it is significant in MongoDB): keys "
    "are stored as ordered [field, direction] pairs, pipelines as ordered JSON text.",
    "Index format version (v) and collection UUIDs are details, not structure. The _id "
    "index is recorded as unique (MongoDB enforces it but does not flag it).",
    "Document fields are inferred from a random sample; they are marked as inferred and "
    "never part of the fingerprint. Field names that look like data (numbers, UUIDs, "
    "e-mail addresses, long hex strings) are generalised to '*'.",
)

_DYNAMIC_KEY = re.compile(
    r"^(\d+|[0-9a-f]{16,}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$|[@\s]",
    re.IGNORECASE,
)


def to_relaxed(value: Any) -> Any:
    from bson import json_util

    return json.loads(json_util.dumps(value, json_options=json_util.RELAXED_JSON_OPTIONS))


def ordered_json(value: Any) -> str:
    """Order-preserving JSON text (for pipelines, where key order can be significant)."""
    from bson import json_util

    return json_util.dumps(value, json_options=json_util.RELAXED_JSON_OPTIONS)


def bson_type(value: Any) -> str:
    import bson

    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, bson.int64.Int64):
        return "long"
    if isinstance(value, int):
        return "int" if -(2**31) <= value < 2**31 else "long"
    if isinstance(value, float):
        return "double"
    if isinstance(value, str):
        return "string"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, dt.datetime):
        return "date"
    if isinstance(value, bson.ObjectId):
        return "objectId"
    if isinstance(value, bson.Decimal128):
        return "decimal"
    if isinstance(value, (bytes, bson.Binary, uuid.UUID)):
        return "binData"
    if isinstance(value, (bson.Regex, re.Pattern)):
        return "regex"
    if isinstance(value, bson.Timestamp):
        return "timestamp"
    if isinstance(value, (bson.MinKey, bson.MaxKey)):
        return type(value).__name__[0].lower() + type(value).__name__[1:]
    if isinstance(value, bson.Code):
        return "javascript"
    return type(value).__name__


class FieldStats:
    def __init__(self) -> None:
        self.paths: dict[str, dict[str, int]] = {}
        self.documents_with: dict[str, int] = {}
        self.truncated = False

    def add_document(self, doc: Mapping[str, Any]) -> None:
        seen: set[str] = set()
        self._walk(doc, "", 0, seen)
        for p in seen:
            self.documents_with[p] = self.documents_with.get(p, 0) + 1

    def _record(self, path: str, value: Any, seen: set[str]) -> bool:
        if path not in self.paths:
            if len(self.paths) >= MAX_FIELD_PATHS:
                self.truncated = True
                return False
            self.paths[path] = {}
        t = bson_type(value)
        self.paths[path][t] = self.paths[path].get(t, 0) + 1
        seen.add(path)
        return True

    def _walk(self, value: Mapping[str, Any], prefix: str, depth: int, seen: set[str]) -> None:
        for key, child in value.items():
            name = "*" if _DYNAMIC_KEY.search(str(key)) else str(key)
            path = f"{prefix}.{name}" if prefix else name
            self._value(path, child, depth, seen)

    def _value(self, path: str, child: Any, depth: int, seen: set[str]) -> None:
        if not self._record(path, child, seen) or depth >= MAX_DEPTH:
            return
        if isinstance(child, Mapping):
            self._walk(child, path, depth + 1, seen)
        elif isinstance(child, (list, tuple)):
            for item in child:
                self._value(f"{path}[]", item, depth + 1, seen)


def _index_definition(spec: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    definition: dict[str, Any] = {
        "keys": [[k, to_relaxed(v)] for k, v in spec["key"].items()],
        # The _id index is unique although MongoDB does not flag it.
        "unique": bool(spec.get("unique", spec.get("name") == "_id_")),
        "sparse": bool(spec.get("sparse", False)),
        "hidden": bool(spec.get("hidden", False)),
    }
    for opt in (
        "partialFilterExpression",
        "expireAfterSeconds",
        "collation",
        "weights",
        "default_language",
        "language_override",
        "textIndexVersion",
        "2dsphereIndexVersion",
        "wildcardProjection",
        "bits",
        "min",
        "max",
    ):
        if opt in spec:
            definition[opt] = to_relaxed(spec[opt])
    return definition, {"index_version": spec.get("v")}


def discover_mongodb(
    session: Any,
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    *,
    default_database: str,
) -> dict[str, Any]:
    opts = builder.options
    wanted = opts.namespaces if opts.namespaces is not None else [default_database]
    builder.scope = {"databases": wanted}
    databases = list(dict.fromkeys(wanted))  # explicitly chosen, so system databases too
    total = max(1, len(databases))
    for n, db_name in enumerate(databases):
        base = n / total
        monitor.step(base, f"Reading database {db_name}")
        try:
            listing = session._command(
                "listCollections", db=db_name, authorizedCollections=True, nameOnly=False
            )
        except PermissionDenied:
            builder.limitation(
                f"The account cannot list collections in database '{db_name}' "
                "(listCollections action needed); it was skipped."
            )
            continue
        stats: dict[str, Any] = {}
        if opts.include_statistics:
            try:
                raw = session._command("dbStats", db=db_name)
                stats = {
                    "collections": raw.get("collections"),
                    "views": raw.get("views"),
                    "objects": raw.get("objects"),
                    "data_bytes": raw.get("dataSize"),
                    "storage_bytes": raw.get("storageSize"),
                    "index_bytes": raw.get("indexSize"),
                }
            except PermissionDenied:
                builder.limitation("dbStats is not permitted; database statistics are missing.")
        db_obj = builder.add("database", [db_name], statistics=stats)
        collections = _collections(session, listing, db_name)
        count = max(1, len(collections))
        for i, info in enumerate(collections):
            monitor.step(base + (i / count) / total, f"Reading {db_name}.{info['name']}")
            name = info["name"]
            if name.startswith("system.") and not opts.include_system:
                continue
            _collection(session, builder, db_obj, db_name, info)
    monitor.step(0.98, "Finalising snapshot")
    builder.limitation(
        "MongoDB catalogs are not read in one consistent snapshot; DDL running during "
        "discovery can produce a mixed snapshot."
    )
    return builder.scope


def _collections(session: Any, listing: Mapping[str, Any], db_name: str) -> list[dict[str, Any]]:
    cursor = listing.get("cursor", {})
    items = list(cursor.get("firstBatch", []))
    cursor_id = cursor.get("id", 0)
    while cursor_id:
        more = session._command("getMore", cursor_id, db=db_name, collection="$cmd.listCollections")
        items.extend(more["cursor"]["nextBatch"])
        cursor_id = more["cursor"]["id"]
    return sorted(items, key=lambda c: c["name"])


def _collection(
    session: Any,
    builder: SnapshotBuilder,
    db_obj: SchemaObject,
    db_name: str,
    info: Mapping[str, Any],
) -> None:
    opts = builder.options
    name = info["name"]
    ctype = info.get("type", "collection")
    options = dict(info.get("options", {}))
    definition: dict[str, Any] = {}
    if ctype == "view":
        kind = "view"
        definition = {
            "view_on": options.get("viewOn"),
            "pipeline": ordered_json(options.get("pipeline", [])),
        }
        if "collation" in options:
            definition["collation"] = to_relaxed(options["collation"])
    else:
        kind = "time_series_collection" if ctype == "timeseries" else "collection"
        if options.get("capped"):
            kind = "capped_collection"
        for key in (
            "validator",
            "validationLevel",
            "validationAction",
            "capped",
            "size",
            "max",
            "timeseries",
            "expireAfterSeconds",
            "collation",
            "clusteredIndex",
            "changeStreamPreAndPostImages",
            "encryptedFields",
        ):
            if key in options:
                definition[key] = to_relaxed(options[key])
    raw_uuid = info.get("info", {}).get("uuid")
    if isinstance(raw_uuid, bytes) and len(raw_uuid) == 16:
        raw_uuid = uuid.UUID(bytes=bytes(raw_uuid))
    details = {
        "uuid": str(raw_uuid) if raw_uuid is not None else None,
        "read_only": info.get("info", {}).get("readOnly"),
    }
    statistics: dict[str, Any] = {}
    if opts.include_statistics and kind != "view":
        statistics = _coll_stats(session, builder, db_name, name)
    coll = builder.add(
        kind,
        [db_name, name],
        parent=db_obj,
        definition=definition,
        details=details,
        statistics=statistics,
    )
    if kind == "view":
        return
    try:
        result = session._command("listIndexes", name, db=db_name)
        specs = list(result.get("cursor", {}).get("firstBatch", []))
    except PermissionDenied:
        builder.limitation("listIndexes is not permitted; indexes are missing.")
        specs = []
    for spec in sorted(specs, key=lambda s: s["name"]):
        idx_def, idx_details = _index_definition(spec)
        builder.add(
            "index",
            [db_name, name, spec["name"]],
            parent=coll,
            definition=idx_def,
            details=idx_details,
        )
    if opts.sample_documents and kind != "view":
        _sample(session, builder, coll, db_name, name, opts.sample_documents)


def _coll_stats(session: Any, builder: SnapshotBuilder, db_name: str, name: str) -> dict[str, Any]:
    from pymongo import errors as e

    try:
        docs = list(
            session._client[db_name][name].aggregate(
                [{"$collStats": {"storageStats": {"scale": 1}}}],
                maxTimeMS=session._timeout_ms,
            )
        )
    except e.OperationFailure as exc:
        if exc.code == 13:  # Unauthorized
            builder.limitation("collStats is not permitted; collection statistics are missing.")
        else:
            builder.warn(f"Statistics unavailable for {db_name}.{name}: {exc.code}")
        return {}
    except e.PyMongoError:
        builder.warn(f"Statistics unavailable for {db_name}.{name}")
        return {}
    storage = docs[0].get("storageStats", {}) if docs else {}
    return {
        "documents": storage.get("count"),
        "data_bytes": storage.get("size"),
        "storage_bytes": storage.get("storageSize"),
        "index_bytes": storage.get("totalIndexSize"),
        "average_document_bytes": storage.get("avgObjSize"),
    }


def _sample(
    session: Any,
    builder: SnapshotBuilder,
    coll: SchemaObject,
    db_name: str,
    name: str,
    size: int,
) -> None:
    from pymongo import errors as e

    stats = FieldStats()
    sampled = 0
    try:
        docs: Iterable[Mapping[str, Any]] = session._client[db_name][name].aggregate(
            [{"$sample": {"size": size}}], maxTimeMS=session._timeout_ms
        )
        for doc in docs:
            stats.add_document(doc)
            sampled += 1
    except e.PyMongoError as exc:
        builder.warn(f"Sampling failed for {db_name}.{name}: {type(exc).__name__}")
        return
    if stats.truncated:
        builder.warn(
            f"{db_name}.{name}: more than {MAX_FIELD_PATHS} field paths; the rest was skipped."
        )
    for path in sorted(stats.paths):
        types = stats.paths[path]
        builder.add(
            "field",
            [db_name, name, path],
            parent=coll,
            origin=ObjectOrigin.INFERRED,
            definition={"types": sorted(types)},
            statistics={
                "sampled_documents": sampled,
                "documents_with_field": stats.documents_with.get(path, 0),
                "type_counts": dict(sorted(types.items())),
            },
        )
