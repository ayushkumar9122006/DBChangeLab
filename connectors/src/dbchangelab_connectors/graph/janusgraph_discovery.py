"""JanusGraph metadata, read through its management interface."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dbchangelab_connectors.sdk.metadata import DiscoveryMonitor, SnapshotBuilder

CANONICALIZATION = (
    "Labels, property keys and indexes are those the management interface lists; data is not "
    "looked at.",
)

# One fixed script. The management transaction is rolled back: nothing is committed.
_SCHEMA = """
def m = %s.openManagement()
try {
  def keys = m.getRelationTypes(org.janusgraph.core.PropertyKey.class).collect {
    [name: it.name(), type: it.dataType().getSimpleName(), cardinality: it.cardinality().name()]
  }
  def edges = m.getRelationTypes(org.janusgraph.core.EdgeLabel.class).collect {
    [name: it.name(), multiplicity: it.multiplicity().name(), directed: it.isDirected()]
  }
  def labels = m.getVertexLabels().collect {
    [name: it.name(), partitioned: it.isPartitioned(), static: it.isStatic()]
  }
  def indexes = [org.apache.tinkerpop.gremlin.structure.Vertex.class,
                 org.apache.tinkerpop.gremlin.structure.Edge.class].collectMany { element ->
    m.getGraphIndexes(element).collect { i ->
      [name: i.name(), element: element.getSimpleName(), unique: i.isUnique(),
       composite: i.isCompositeIndex(), backing: i.getBackingIndex(),
       keys: i.getFieldKeys().collect { it.name() },
       status: i.getFieldKeys().collect { i.getIndexStatus(it).name() }.unique().sort()]
    }
  }
  groovy.json.JsonOutput.toJson([keys: keys, edges: edges, labels: labels, indexes: indexes])
} finally {
  m.rollback()
}
"""


def discover_janusgraph(
    report: Callable[[str], Any], graph: str, builder: SnapshotBuilder, monitor: DiscoveryMonitor
) -> dict[str, Any]:
    builder.scope = {"database": graph}
    if not builder.options.wants_namespace(graph, system=False):
        builder.limitation(f"Only the graph {graph} can be read.")
        return builder.scope
    monitor.step(0.2, "Reading the schema")
    schema = report(_SCHEMA % graph)
    root = builder.add("database", [graph])
    for kind, listed in (
        ("label", schema["labels"]),
        ("relationship_type", schema["edges"]),
        ("property", schema["keys"]),
        ("index", schema["indexes"]),
    ):
        for entry in sorted(listed, key=lambda e: (e["name"], str(e.get("element")))):
            definition = {k: v for k, v in entry.items() if k != "name"}
            name = [graph, entry["name"]]
            builder.add(kind, name, parent=root, definition=definition)
    monitor.step(0.98, "Finalising snapshot")
    return builder.scope
