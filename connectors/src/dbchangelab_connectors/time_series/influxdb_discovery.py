"""InfluxDB 2 metadata of one bucket; measurements, tags and fields come from recent data."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.document.couchdb_discovery import _source
from dbchangelab_connectors.sdk.errors import QueryError
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SnapshotBuilder,
    clip_text,
)

CANONICALIZATION = (
    "Measurements, tags and fields exist only as data. They are inferred from the chosen period, "
    "marked as inferred and never part of the fingerprint.",
    "Identifiers and times are not structure. Tasks are compared by SHA-256 of their Flux text.",
)
MAX_MEASUREMENTS = 1000
# As InfluxDB names them.
_TYPES = {"double": "float", "long": "integer", "unsignedLong": "unsigned integer"}


def flux_string(text: str) -> str:
    for char, escaped in (("\\", "\\\\"), ('"', '\\"'), ("${", "\\${")):
        text = text.replace(char, escaped)
    return '"' + text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t") + '"'


def discover_influxdb(
    get: Callable[..., Any],
    flux: Callable[[str], list[dict[str, tuple[str, str]]]],
    builder: SnapshotBuilder,
    monitor: DiscoveryMonitor,
    *,
    organization: str,
    bucket: dict[str, Any],
    days: int,
) -> dict[str, Any]:
    options = builder.options
    name = bucket["name"]
    builder.scope = {"organization": organization, "bucket": name}
    root = builder.add(
        "bucket",
        [name],
        definition={
            "schema_type": bucket.get("schemaType", "implicit"),
            "retention": [
                {
                    "type": r.get("type"),
                    "seconds": r.get("everySeconds"),
                    "shard_group_seconds": r.get("shardGroupDurationSeconds"),
                }
                for r in bucket.get("retentionRules", [])
            ],
        },
        details={"description": bucket.get("description") or None},
    )

    monitor.step(0.1, "Reading mappings and tasks")
    for mapping in get("/dbrps", {"org": organization, "bucketID": bucket["id"]})["content"]:
        builder.add(
            "dbrp_mapping",
            [name, mapping["database"], mapping["retention_policy"]],
            parent=root,
            definition={"default": mapping["default"], "virtual": mapping.get("virtual", False)},
        )
    after: str | None = None
    while True:
        page = {"org": organization, "limit": 100} | ({"after": after} if after else {})
        tasks = get("/tasks", page)["tasks"]
        for task in tasks:
            digest, source = _source(task.get("flux", ""))
            builder.add(
                "task",
                [task["name"]],
                definition={
                    "source_sha256": digest,
                    "every": task.get("every"),
                    "cron": task.get("cron"),
                    "offset": task.get("offset"),
                    "status": task.get("status"),
                },
                details={"source": clip_text(source)[0]} if options.include_source else {},
            )
        if len(tasks) < 100:
            break
        after = tasks[-1]["id"]
    builder.limitation(
        "Tasks appear only if the token may read them; the server does not say that any are hidden."
    )

    if options.sample_documents > 0:
        monitor.step(0.4, "Reading measurements")
        where, start = flux_string(name), f"start: -{days}d"
        schema = 'import "influxdata/influxdb/schema"\n'
        measurements = {}
        found = flux(f"{schema}schema.measurements(bucket: {where}, {start})")
        for row in found[:MAX_MEASUREMENTS]:
            measurement = row["_value"][1]
            measurements[measurement] = builder.add(
                "measurement", [name, measurement], parent=root, origin=ObjectOrigin.INFERRED
            )
        if len(found) > MAX_MEASUREMENTS:
            builder.limitation(f"Only the first {MAX_MEASUREMENTS} measurements are kept.")
        for n, (measurement, parent) in enumerate(measurements.items()):
            monitor.step(0.4 + 0.5 * n / len(measurements), "Reading tags and fields")
            chosen = f"r._measurement == {flux_string(measurement)}"
            for row in flux(
                f"{schema}schema.tagKeys(bucket: {where}, predicate: (r) => {chosen}, {start})"
            ):
                tag = row["_value"][1]
                if not tag.startswith("_"):
                    builder.add(
                        "tag", [name, measurement, tag], parent=parent, origin=ObjectOrigin.INFERRED
                    )
            types: dict[str, set[str]] = {}
            try:
                # The last value of each field, for its type: the value itself is dropped.
                for row in flux(
                    f"from(bucket: {where}) |> range({start}) |> filter(fn: (r) => {chosen}) "
                    '|> last() |> keep(columns: ["_field", "_value"]) |> group(columns: ["_field"])'
                ):
                    kind = row["_value"][0]
                    types.setdefault(row["_field"][1], set()).add(_TYPES.get(kind, kind))
            except QueryError:
                builder.limitation(
                    "The fields of some measurements could not be read: one field has different "
                    "types in different series."
                )
            for field, kinds in sorted(types.items()):
                builder.add(
                    "field",
                    [name, measurement, field],
                    parent=parent,
                    definition={"types": sorted(kinds)},
                    origin=ObjectOrigin.INFERRED,
                )
        builder.limitation(
            f"Measurements, tags and fields are those with data in the last {days} days."
        )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
