"""Traversals over a loaded graph: blast radius, dependencies, paths, neighbourhoods.

Every result carries the path that justifies it. A path is only as certain as its weakest
edge; among the paths to a node the most certain wins, then the shortest. Graphs are
immutable, so a loaded graph can be reused for any number of queries.
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from app.graph.builder import ACCESS_EDGES, RANK, Certainty, weaker

CALL_EDGES = frozenset({"calls", "enqueues"})
FORWARD = CALL_EDGES | ACCESS_EDGES | {"references"}
CODE_RELATIONS = {"calls": "called_by", "enqueues": "enqueued_by", "contains": "contained_in"}
COLUMN_KINDS = frozenset({"column", "field"})
COMPONENT_KINDS = frozenset({"endpoint", "job", "orm_model", "migration", "connection"})
CODE_KINDS = frozenset({"function", "file"})
MAX_AFFECTED = 5000


@dataclass(frozen=True)
class GNode:
    id: int
    key: str
    layer: str
    kind: str
    label: str
    status: str
    parent_id: int | None
    attributes: dict[str, Any] = field(hash=False, compare=False)


@dataclass(frozen=True)
class GEdge:
    id: int
    src: int
    dst: int
    kind: str
    certainty: Certainty
    confidence: float
    attributes: dict[str, Any] = field(hash=False, compare=False)


class LoadedGraph:
    def __init__(self, nodes: list[GNode], edges: list[GEdge]) -> None:
        self.nodes = {n.id: n for n in nodes}
        self.edges = {e.id: e for e in edges}
        self.out: dict[int, list[GEdge]] = {}
        self.inc: dict[int, list[GEdge]] = {}
        for e in edges:
            self.out.setdefault(e.src, []).append(e)
            self.inc.setdefault(e.dst, []).append(e)


@dataclass(frozen=True)
class Step:
    edge_id: int
    src: int
    dst: int
    relation: str  # why the next node is affected / depended on
    certainty: Certainty  # of this hop (an edge can count for less than its own certainty)


@dataclass
class Reached:
    node_id: int
    certainty: Certainty
    depth: int
    path: list[Step]


@dataclass
class TraversalResult:
    start: int
    reached: list[Reached]
    truncated: bool
    notes: list[str]


def _search(
    graph: LoadedGraph,
    start: int,
    neighbours: Any,
    max_depth: int,
    limit: int = MAX_AFFECTED,
) -> tuple[dict[int, Reached], bool]:
    """Best-first search: most certain path first, then shortest. ``neighbours(node, depth)``
    yields (next node, edge, relation, certainty of that hop)."""
    best: dict[int, Reached] = {}
    counter = 0
    heap: list[tuple[int, int, int, int, Certainty, list[Step]]] = [
        (-RANK[Certainty.CONFIRMED], 0, counter, start, Certainty.CONFIRMED, [])
    ]
    truncated = False
    while heap:
        _, depth, _, node_id, certainty, path = heapq.heappop(heap)
        if node_id in best:
            continue
        best[node_id] = Reached(node_id, certainty, depth, path)
        if len(best) > limit:
            truncated = True
            break
        if depth >= max_depth:
            continue
        for nxt, edge, relation, hop in neighbours(node_id, depth):
            if nxt in best:
                continue
            cert = weaker(certainty, hop)
            counter += 1
            step = Step(edge.id, node_id, nxt, relation, hop)
            heapq.heappush(heap, (-RANK[cert], depth + 1, counter, nxt, cert, [*path, step]))
    best.pop(start, None)
    return best, truncated


def blast_radius(graph: LoadedGraph, start: int, max_depth: int = 12) -> TraversalResult:
    """What may break if ``start`` changes or is removed.

    From a database object: its parts (columns, indexes, constraints), database objects that
    reference it (foreign keys, indexes covering a column), code that accesses any of these,
    the callers and enqueuers of that code, and the services that contain it. For a column,
    code that accesses its table without saying which columns it uses is included as
    'uncertain'. From code: its callers and services.
    """
    origin = graph.nodes[start]
    notes: list[str] = []
    parent_table = origin.parent_id if origin.kind in COLUMN_KINDS else None

    def database_side(node_id: int) -> Iterator[tuple[int, GEdge, str, Certainty]]:
        for e in graph.out.get(node_id, []):
            if e.kind == "contains" and graph.nodes[e.dst].layer == "database":
                yield e.dst, e, "part_of", e.certainty
        for e in graph.inc.get(node_id, []):
            layer = graph.nodes[e.src].layer
            if layer == "database" and e.kind == "references":
                yield e.src, e, "references", e.certainty
            elif layer == "application" and (e.kind in ACCESS_EDGES or e.kind == "references"):
                yield e.src, e, "accessed_by", e.certainty

    def table_level(table: int) -> Iterator[tuple[int, GEdge, str, Certainty]]:
        for e in graph.inc.get(table, []):
            if graph.nodes[e.src].layer != "application" or e.kind not in ACCESS_EDGES:
                continue
            if origin.label in e.attributes.get("columns_known", []):
                continue  # covered by its column-level edge
            if e.attributes.get("columns_unknown"):
                yield e.src, e, "accesses_table", Certainty.UNCERTAIN

    def neighbours(node_id: int, depth: int) -> Iterator[tuple[int, GEdge, str, Certainty]]:
        if graph.nodes[node_id].layer == "database":
            yield from database_side(node_id)
            if node_id == start and parent_table is not None:
                yield from table_level(parent_table)
            return
        for e in graph.inc.get(node_id, []):
            relation = CODE_RELATIONS.get(e.kind)
            if relation is not None and (
                e.kind != "contains" or graph.nodes[e.src].kind == "service"
            ):
                yield e.src, e, relation, e.certainty

    reached, truncated = _search(graph, start, neighbours, max_depth)
    if parent_table is not None:
        notes.append(
            "Code that accesses the table without a known column list (ORM calls, SELECT *, "
            "queries built at runtime) is included as 'uncertain'."
        )
    if origin.status != "present":
        notes.append(
            "This object was not found in any snapshot; only the code that names it is shown."
        )
    if origin.layer == "database" and origin.kind == "view":
        notes.append("Which tables this view reads is not known (view definitions are hashed).")
    unresolved = sum(1 for n in graph.nodes.values() if n.status == "unresolved")
    if unresolved:
        notes.append(
            f"{unresolved} code target(s) in this graph could not be determined statically and "
            "are not part of this result."
        )
    return TraversalResult(start, list(reached.values()), truncated, notes)


def dependencies(graph: LoadedGraph, start: int, max_depth: int = 12) -> TraversalResult:
    """What ``start`` depends on: database objects it reaches through its own access edges
    (direct) or through the functions and jobs it calls or enqueues (indirect)."""

    def neighbours(node_id: int, depth: int) -> Iterator[tuple[int, GEdge, str, Certainty]]:
        node = graph.nodes[node_id]
        if node.layer == "database":
            return
        for e in graph.out.get(node_id, []):
            if e.kind in FORWARD or (e.kind == "contains" and node.kind == "service"):
                yield e.dst, e, e.kind, e.certainty

    reached, truncated = _search(graph, start, neighbours, max_depth)
    return TraversalResult(start, list(reached.values()), truncated, [])


def path_between(graph: LoadedGraph, src: int, dst: int, max_depth: int = 16) -> Reached | None:
    """The most certain, then shortest, dependency path from ``src`` to ``dst``: through
    calls and enqueues, code-to-database edges, foreign keys and indexes, and from a service
    to its code. Database containment is not followed: code that reads a table does not
    thereby depend on each of its columns."""

    def neighbours(node_id: int, depth: int) -> Iterator[tuple[int, GEdge, str, Certainty]]:
        node = graph.nodes[node_id]
        for e in graph.out.get(node_id, []):
            if (
                e.kind in FORWARD
                or e.kind == "depends_on"
                or (e.kind == "contains" and node.kind == "service")
            ):
                yield e.dst, e, e.kind, e.certainty

    reached, _ = _search(graph, src, neighbours, max_depth, limit=len(graph.nodes))
    return reached.get(dst)


def neighbourhood(
    graph: LoadedGraph, centre: int, depth: int = 1, limit: int = 150
) -> tuple[list[int], list[int], bool]:
    """Nodes within ``depth`` edges of ``centre`` (either direction) and the edges among
    them, nearest first, at most ``limit`` nodes."""
    seen = {centre: 0}
    queue = deque([centre])
    truncated = False
    while queue:
        node_id = queue.popleft()
        d = seen[node_id]
        if d >= depth:
            continue
        nearby = [(e.dst, e) for e in graph.out.get(node_id, [])] + [
            (e.src, e) for e in graph.inc.get(node_id, [])
        ]
        # Code-to-database and call edges first, structure last, stronger evidence first.
        nearby.sort(key=lambda p: (p[1].kind == "contains", -RANK[p[1].certainty], p[0]))
        for other, _ in nearby:
            if other in seen:
                continue
            if len(seen) >= limit:
                truncated = True
                break
            seen[other] = d + 1
            queue.append(other)
    ids = set(seen)
    edges = [e.id for n in ids for e in graph.out.get(n, []) if e.dst in ids]
    return sorted(ids, key=lambda n: (seen[n], n)), sorted(edges), truncated
