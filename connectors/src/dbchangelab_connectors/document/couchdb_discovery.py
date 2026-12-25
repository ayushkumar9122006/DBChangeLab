"""CouchDB metadata: design documents, Mango indexes, access lists and sampled fields."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.document.mongodb_discovery import _DYNAMIC_KEY
from dbchangelab_connectors.sdk.errors import PermissionDenied
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
    clip_text,
)

Read = Callable[..., Any]
MAX_FIELD_PATHS = 500
MAX_DEPTH = 12
PAGE = 200
# Design-document members that hold functions, by the kind of object they become.
FUNCTIONS = {"filters": "filter", "updates": "update_function", "shows": "show", "lists": "list"}

CANONICALIZATION = (
    "Functions are compared by SHA-256 of their text; the text is kept in details.",
    "Document fields are inferred from a sample, marked as inferred and never part of the "
    "fingerprint. Field names that look like data are generalised to '*'.",
    "Revisions, document counts and sizes are not structure.",
)


def _source(text: Any) -> tuple[str, str]:
    source = text if isinstance(text, str) else json.dumps(text, sort_keys=True)
    return hashlib.sha256(source.encode()).hexdigest(), source


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    for kind, name in ((bool, "boolean"), (int, "number"), (float, "number"), (str, "string"),
                       (list, "array"), (dict, "object")):  # fmt: skip
        if isinstance(value, kind):
            return name
    return "unknown"


def _walk(value: Any, path: str, depth: int, seen: dict[str, set[str]]) -> None:
    if path:
        seen.setdefault(path, set()).add(_json_type(value))
    if depth >= MAX_DEPTH:
        return
    if isinstance(value, dict):
        for key, inner in value.items():
            if not path and key.startswith("_"):
                continue  # _id, _rev, _attachments
            name = "*" if _DYNAMIC_KEY.search(key) else key
            _walk(inner, f"{path}.{name}" if path else name, depth + 1, seen)
    elif isinstance(value, list):
        for inner in value[:50]:
            _walk(inner, f"{path}[]", depth + 1, seen)


def infer_fields(
    builder: SnapshotBuilder, parent: SchemaObject, path: list[str], documents: list[dict[str, Any]]
) -> None:
    """Add the field paths and JSON types found in ``documents``; no values are kept."""
    found: dict[str, set[str]] = {}
    counts: Counter[str] = Counter()
    for document in documents:
        seen: dict[str, set[str]] = {}
        _walk(document, "", 0, seen)
        counts.update(seen.keys())
        for name, types in seen.items():
            found.setdefault(name, set()).update(types)
    for name in sorted(found)[:MAX_FIELD_PATHS]:
        builder.add(
            "field",
            [*path, name],
            parent=parent,
            definition={"types": sorted(found[name])},
            statistics={"presence": round(counts[name] / len(documents), 3)},
            origin=ObjectOrigin.INFERRED,
        )
    if len(found) > MAX_FIELD_PATHS:
        builder.limitation(f"Only the first {MAX_FIELD_PATHS} sampled field paths are kept.")


def discover_couchdb(
    read: Read, builder: SnapshotBuilder, monitor: DiscoveryMonitor, database: str
) -> dict[str, Any]:
    options = builder.options
    builder.scope = {"database": database}
    info = read("")
    monitor.step(0.1, "Reading the database")
    try:
        security: Any = read("/_security")
    except PermissionDenied:
        security = None
        builder.limitation("The members and admins of the database are hidden from this account.")
    access = {
        who: {k: sorted((security or {}).get(who, {}).get(k, [])) for k in ("names", "roles")}
        for who in ("admins", "members")
    }
    root = builder.add(
        "collection",
        [database],
        definition={
            "partitioned": bool(info.get("props", {}).get("partitioned")),
            "shards": info.get("cluster", {}).get("q"),
            "replicas": info.get("cluster", {}).get("n"),
            "security": access if security is not None else None,
        },
        statistics={
            "documents": info.get("doc_count"),
            "bytes": info.get("sizes", {}).get("active"),
        },
    )

    monitor.step(0.3, "Reading design documents")
    start, more = "_design/", True
    while more:
        monitor.step(0.3, "Reading design documents")
        rows = read(
            "/_all_docs",
            {
                "startkey": json.dumps(start),
                "endkey": '"_design0"',
                "include_docs": "true",
                "limit": PAGE + 1,
            },
        )["rows"]
        more = len(rows) > PAGE
        for row in rows[:PAGE]:
            _design(builder, root, database, row["doc"], options.include_source)
        if more:
            start = rows[PAGE]["id"]

    monitor.step(0.6, "Reading Mango indexes")
    for index in read("/_index", {"limit": 10000})["indexes"]:
        if index["type"] == "special":
            continue  # _all_docs
        builder.add(
            "index",
            [database, index["ddoc"].removeprefix("_design/"), index["name"]],
            parent=root,
            definition={"type": index["type"], "definition": index["def"]},
        )

    if options.sample_documents > 0:
        monitor.step(0.8, "Sampling documents")
        # "A"-"~" by id would skip others: read from the start and drop design documents.
        rows = read(
            "/_all_docs", {"include_docs": "true", "limit": min(options.sample_documents, 1000)}
        )["rows"]
        documents = [r["doc"] for r in rows if not r["id"].startswith("_design/")]
        infer_fields(builder, root, [database], documents)
    builder.limitation(
        "CouchDB is not read in one consistent snapshot; changes during discovery can produce a "
        "mixed one. Fields come from the first documents by id, so rare ones can be missing."
    )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope


def _design(
    builder: SnapshotBuilder, root: Any, database: str, doc: dict[str, Any], keep: bool
) -> None:
    name = doc["_id"].removeprefix("_design/")
    if doc.get("language") == "query":
        return  # a Mango index, listed as such
    design = builder.add(
        "design_document",
        [database, name],
        parent=root,
        definition={
            "language": doc.get("language", "javascript"),
            "options": doc.get("options"),
            "autoupdate": doc.get("autoupdate", True),
        },
    )

    def function(kind: str, member: str, text: Any, **extra: Any) -> None:
        digest, source = _source(text)
        details = {"source": clip_text(source)[0]} if keep else {}
        builder.add(
            kind,
            [database, name, member],
            parent=design,
            definition={"source_sha256": digest, **extra},
            details=details,
        )

    for view, body in sorted((doc.get("views") or {}).items()):
        if view == "lib":
            continue  # shared CommonJS code, not a view
        reduce = body.get("reduce")
        builtin = isinstance(reduce, str) and reduce.startswith("_")
        function(
            "view",
            view,
            body.get("map", ""),
            reduce=reduce if builtin or reduce is None else _source(reduce)[0],
        )
    for member, kind in FUNCTIONS.items():
        for key, text in sorted((doc.get(member) or {}).items()):
            function(kind, key, text)
    if "validate_doc_update" in doc:
        function("validation_function", "validate_doc_update", doc["validate_doc_update"])
