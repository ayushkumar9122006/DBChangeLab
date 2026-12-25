"""Metadata discovery for Neo4j."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import (
    DiscoveryMonitor,
    ObjectOrigin,
    SchemaObject,
    SnapshotBuilder,
)

Run = Callable[..., tuple[list[str], list[list[Any]]]]


def _q(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def discover_neo4j(
    run: Run, database: str, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    options = builder.options
    builder.scope = {"database": database}
    if not options.wants_namespace(database, system=False):
        builder.limitation(f"Only the database of the connection, {database}, can be read.")
        return builder.scope
    root = builder.add("database", [database])
    entities: dict[tuple[str, str], SchemaObject] = {}

    def entity(kind: str, name: str, pattern: str) -> None:
        statistics = {}
        if options.include_statistics:  # answered from the count store
            statistics["count"] = run(f"MATCH {pattern} RETURN count(*)")[1][0][0]
        entities[kind, name] = builder.add(
            kind, [database, name], parent=root, statistics=statistics
        )

    monitor.step(0.1, "Reading labels and relationship types")
    labels = sorted(r[0] for r in run("CALL db.labels() YIELD label RETURN label")[1])
    types = sorted(
        r[0] for r in run("CALL db.relationshipTypes() YIELD relationshipType AS t RETURN t")[1]
    )
    for name in labels:
        entity("label", name, f"(:{_q(name)})")
    for name in types:
        entity("relationship_type", name, f"()-[:{_q(name)}]->()")

    def owner(entity_type: str, names: list[str] | None) -> SchemaObject:
        kind = "label" if entity_type == "NODE" else "relationship_type"
        single = names[0] if names and len(names) == 1 else ""
        return entities.get((kind, single), root)

    monitor.step(0.4, "Reading constraints and indexes")
    _, rows = run(
        "SHOW CONSTRAINTS YIELD name, type, entityType, labelsOrTypes, properties, propertyType "
        "RETURN name, type, entityType, labelsOrTypes, properties, propertyType ORDER BY name"
    )
    for name, kind, entity_type, on, properties, property_type in rows:
        builder.add(
            "constraint",
            [database, name],
            parent=owner(entity_type, on),
            definition={
                "type": kind,
                "entity": entity_type,
                "on": on,
                "properties": properties,
                "property_type": property_type,
            },
        )
    _, rows = run(
        "SHOW INDEXES YIELD name, type, entityType, labelsOrTypes, properties, "
        "owningConstraint, options, state "
        "RETURN name, type, entityType, labelsOrTypes, properties, owningConstraint, options, "
        "state ORDER BY name"
    )
    for name, kind, entity_type, on, properties, constraint, settings, state in rows:
        builder.add(
            "index",
            [database, name],
            parent=owner(entity_type, on),
            definition={
                "type": kind,
                "entity": entity_type,
                "on": on,
                "properties": properties,
                "owning_constraint": constraint,
                "options": settings,
            },
            details={"state": state},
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
                    definition={"types": sorted(t.removesuffix(" NOT NULL") for t in value_types)},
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
