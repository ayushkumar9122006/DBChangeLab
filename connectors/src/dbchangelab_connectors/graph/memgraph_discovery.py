"""Metadata discovery for Memgraph."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.relational.postgresql_discovery import _source
from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
)

Run = Callable[..., tuple[list[str], list[list[Any]]]]
# Memgraph keeps no list of labels, so this many nodes and relationships are looked at.
SCANNED = 100_000


def _q(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def discover_memgraph(
    run: Run, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    options = builder.options
    database = "memgraph"
    builder.scope = {"database": database}
    if not options.wants_namespace(database, system=False):
        builder.limitation(f"Only the database {database} can be read.")
        return builder.scope
    root = builder.add("database", [database])
    entities: dict[tuple[str, str], SchemaObject] = {}

    monitor.step(0.1, "Reading labels and relationship types")
    _, indexes = run("SHOW INDEX INFO")
    _, constraints = run("SHOW CONSTRAINT INFO")
    _, found = run(
        "MATCH (n) WITH n LIMIT $n UNWIND labels(n) AS l RETURN DISTINCT l", {"n": SCANNED}
    )
    labels = {r[0] for r in found} | {r[1] for r in indexes if r[1]}
    labels |= {r[1] for r in constraints}
    _, found = run("MATCH ()-[r]->() WITH r LIMIT $n RETURN DISTINCT type(r)", {"n": SCANNED})
    types = {r[0] for r in found}
    nodes = run("MATCH (n) WITH n LIMIT $n RETURN count(n)", {"n": SCANNED + 1})[1][0][0]
    if nodes > SCANNED:
        builder.limitation(
            f"Labels and relationship types are those of the first {SCANNED} nodes and "
            "relationships, and of the indexes and constraints."
        )

    for kind, names, pattern in (
        ("label", labels, "(:{})"),
        ("relationship_type", types, "()-[:{}]->()"),
    ):
        for name in sorted(names):
            statistics = {}
            if options.include_statistics:
                count = f"MATCH {pattern.format(_q(name))} RETURN count(*)"
                statistics["count"] = run(count)[1][0][0]
            entities[kind, name] = builder.add(
                kind, [database, name], parent=root, statistics=statistics
            )

    monitor.step(0.4, "Reading constraints, indexes and triggers")
    for kind, label, properties, data_type in constraints:
        columns = [properties] if isinstance(properties, str) else list(properties)
        builder.add(
            "constraint",
            [database, kind, label, ",".join(columns)],
            parent=entities.get(("label", label), root),
            definition={
                "type": kind,
                "on": [label],
                "properties": columns,
                "property_type": data_type or None,
            },
        )
    for row in indexes:
        kind, on, properties = row[0], row[1], row[2]
        columns = [properties] if isinstance(properties, str) else list(properties or [])
        parent = entities.get(("label", on)) or entities.get(("relationship_type", on)) or root
        builder.add(
            "index",
            [database, kind, str(on), ",".join(columns)],
            parent=parent,
            definition={"type": kind, "on": [on], "properties": columns},
        )
    for name, statement, event, phase, _owner in run("SHOW TRIGGERS")[1]:
        source, text = _source(statement)
        builder.add(
            "trigger",
            [database, name],
            parent=root,
            definition={"event": event, "phase": phase, **source},
            details=text if options.include_source else {},
        )

    if options.sample_documents:
        limit = {"n": options.sample_documents}
        for i, ((kind, name), parent) in enumerate(sorted(entities.items())):
            monitor.step(0.5 + 0.45 * i / len(entities), f"Sampling {name}")
            match = f"MATCH (x:{_q(name)})" if kind == "label" else f"MATCH (a)-[x:{_q(name)}]->(b)"
            _, rows = run(
                f"{match} WITH x LIMIT $n UNWIND keys(x) AS k "
                "RETURN k, collect(DISTINCT valueType(x[k])) ORDER BY k",
                limit,
            )
            for prop, value_types in rows:
                builder.add(
                    "property",
                    [database, kind, name, prop],
                    parent=parent,
                    origin=ObjectOrigin.INFERRED,
                    definition={"types": sorted(value_types)},
                )
            if kind == "label":
                continue
            _, rows = run(
                f"{match} WITH labels(a) AS f, labels(b) AS t LIMIT $n RETURN DISTINCT f, t", limit
            )
            ends = {(":".join(sorted(f)), ":".join(sorted(t))) for f, t in rows}
            for start, end in sorted(ends):
                builder.add(
                    "relationship_pattern",
                    [database, name, start, end],
                    parent=parent,
                    origin=ObjectOrigin.INFERRED,
                    definition={"from": start, "to": end},
                )
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
