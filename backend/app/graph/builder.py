"""Build a dependency graph from source scans and schema snapshots (pure; no I/O).

Certainty and confidence are computed by fixed, documented rules (see
``docs/dependency-graph.md``):

- Edge certainty is the weaker of the evidence's certainty (a fact: exact -> confirmed,
  inferred -> inferred, uncertain -> uncertain) and what name resolution allows (an exact,
  unique match allows confirmed; a normalized match or sampled key pattern at most inferred;
  ambiguous, overlapping or not found: uncertain). An edge with several pieces of evidence
  takes the strongest.
- Confidence is a ranking aid, not a probability: fact factor (1.0 / 0.7 / 0.4) times
  resolution factor (1.0 exact, 0.8 normalized, 0.5 ambiguous or overlapping, 0.3 not
  found). Catalog metadata scores 1.0; sampled metadata 0.8; static calls 0.7.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from app.graph.resolver import (
    Match,
    Resolution,
    Resolver,
    SnapshotObject,
    family_of,
)

BUILDER_VERSION = "1.0.0"
MAX_EVIDENCE_PER_EDGE = 50


class Certainty(StrEnum):
    CONFIRMED = "confirmed"
    INFERRED = "inferred"
    UNCERTAIN = "uncertain"


RANK = {Certainty.CONFIRMED: 3, Certainty.INFERRED: 2, Certainty.UNCERTAIN: 1}
FACT_CERTAINTY = {
    "exact": Certainty.CONFIRMED,
    "inferred": Certainty.INFERRED,
    "uncertain": Certainty.UNCERTAIN,
}
FACT_FACTOR = {"exact": 1.0, "inferred": 0.7, "uncertain": 0.4}
MATCH_CAP = {
    Match.EXACT: Certainty.CONFIRMED,
    Match.NORMALIZED: Certainty.INFERRED,
    Match.AMBIGUOUS: Certainty.UNCERTAIN,
    Match.OVERLAP: Certainty.UNCERTAIN,
    Match.NOT_FOUND: Certainty.UNCERTAIN,
}
MATCH_FACTOR = {
    Match.EXACT: 1.0,
    Match.NORMALIZED: 0.8,
    Match.AMBIGUOUS: 0.5,
    Match.OVERLAP: 0.5,
    Match.NOT_FOUND: 0.3,
}
CALL_CONFIDENCE = 0.7
SERVICE_CONFIDENCE = 0.8
OPERATION_EDGE = {
    "read": "reads",
    "write": "writes",
    "delete": "deletes",
    "ddl": "changes",
    "maps": "maps_to",
    "unknown": "accesses",
}
ACCESS_EDGES = frozenset(OPERATION_EDGE.values())
CHILD_KIND = {"relational": "column", "document": "field"}
MANIFEST_NAMES = {
    "package.json",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "requirements.txt",
    "Pipfile",
}

LIMITATIONS = [
    "Code-to-database edges come from static analysis of the code (Phase 4) and are matched "
    "to snapshot objects by name; the deployed application may use other databases.",
    "Function-to-function edges are resolved by name (same file, enclosing scopes, "
    "self/this methods, one level of local import) and are at most 'inferred'.",
    "Services are inferred from the directories that hold a package manifest "
    "(package.json, pyproject.toml, requirements.txt, ...).",
    "View definitions are stored as hashes; which tables a view reads is not known, so "
    "views are not linked to their base tables.",
    "Redis key patterns and MongoDB fields come from sampling and are at most 'inferred'.",
    "Confidence scores rank edges by the strength of their evidence; they are not probabilities.",
]


def weaker(a: Certainty, b: Certainty) -> Certainty:
    return a if RANK[a] <= RANK[b] else b


def stronger(a: Certainty, b: Certainty) -> Certainty:
    return a if RANK[a] >= RANK[b] else b


# -- inputs ---------------------------------------------------------------------------------
@dataclass(frozen=True)
class ComponentIn:
    id: str  # stored row id (source_components.id)
    analyzer_id: str
    kind: str
    name: str
    framework: str
    language: str
    certainty: str
    path: str
    line: int
    end_line: int
    symbol: str | None
    attributes: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)


@dataclass(frozen=True)
class FactIn:
    id: str
    component_id: str | None  # stored row id
    detector: str
    target_kind: str
    target_name: str
    target_family: str
    target_engine: str | None
    fields: tuple[str, ...]
    operation: str
    certainty: str
    reason: str
    path: str
    line: int
    end_line: int
    symbol: str | None
    query_sha256: str | None


@dataclass(frozen=True)
class CallIn:
    id: str
    kind: str
    caller_path: str
    caller_symbol: str | None
    caller_component_id: str | None
    callee_path: str
    callee_symbol: str | None
    callee_component_id: str | None
    reason: str
    path: str
    line: int
    end_line: int


@dataclass
class ScanIn:
    scan_id: str
    repository_id: str
    repository: str  # owner/name
    commit_sha: str
    complete: bool
    file_paths: list[str]
    components: list[ComponentIn]
    facts: list[FactIn]
    calls: list[CallIn]


@dataclass
class SnapshotIn:
    snapshot_id: str
    connection_id: str
    connection_name: str
    engine: str
    version: int
    complete: bool
    objects: list[SnapshotObject]


# -- output ---------------------------------------------------------------------------------
@dataclass
class Node:
    id: int
    key: str
    layer: str
    kind: str
    label: str
    status: str
    parent_id: int | None
    attributes: dict[str, Any]


@dataclass
class Edge:
    id: int
    src: int
    dst: int
    kind: str
    certainty: Certainty
    confidence: float
    attributes: dict[str, Any]
    evidence: list[dict[str, Any]]


@dataclass
class BuiltGraph:
    nodes: list[Node]
    edges: list[Edge]
    stats: dict[str, Any]
    warnings: list[str]
    limitations: list[str]


class GraphBuilder:
    def __init__(self) -> None:
        self.nodes: list[Node] = []
        self.by_key: dict[str, int] = {}
        self.edges: dict[tuple[int, int, str], Edge] = {}
        self.warnings: list[str] = []
        self.counts: dict[str, int] = {
            "facts": 0,
            "facts_resolved": 0,
            "facts_ambiguous": 0,
            "facts_not_found": 0,
            "facts_unresolvable": 0,
            "calls": 0,
            "calls_kept": 0,
            "functions_pruned": 0,
        }

    # -- primitives --------------------------------------------------------------------
    def node(
        self,
        key: str,
        layer: str,
        kind: str,
        label: str,
        *,
        status: str = "present",
        parent: int | None = None,
        **attributes: Any,
    ) -> int:
        existing = self.by_key.get(key)
        if existing is not None:
            return existing
        node_id = len(self.nodes)
        self.nodes.append(
            Node(
                node_id,
                key,
                layer,
                kind,
                label[:500],
                status,
                parent,
                {k: v for k, v in attributes.items() if v is not None},
            )
        )
        self.by_key[key] = node_id
        return node_id

    def edge(
        self,
        src: int,
        dst: int,
        kind: str,
        certainty: Certainty,
        confidence: float,
        evidence: dict[str, Any],
        **attributes: Any,
    ) -> Edge:
        key = (src, dst, kind)
        edge = self.edges.get(key)
        if edge is None:
            edge = Edge(
                len(self.edges),
                src,
                dst,
                kind,
                certainty,
                round(confidence, 3),
                {"evidence_total": 0},
                [],
            )
            self.edges[key] = edge
        else:
            edge.certainty = stronger(edge.certainty, certainty)
            edge.confidence = max(edge.confidence, round(confidence, 3))
        edge.attributes["evidence_total"] += 1
        if len(edge.evidence) < MAX_EVIDENCE_PER_EDGE:
            edge.evidence.append({**evidence, "certainty": certainty.value})
        for name, value in attributes.items():
            if isinstance(value, (list, set, tuple)):
                merged = set(edge.attributes.get(name, [])) | set(value)
                edge.attributes[name] = sorted(merged)
            elif isinstance(value, bool):
                edge.attributes[name] = bool(edge.attributes.get(name)) or value
            elif value is not None:
                edge.attributes.setdefault(name, value)
        return edge

    # -- database side -----------------------------------------------------------------
    def add_snapshot(self, snap: SnapshotIn) -> dict[str, int]:
        family = family_of(snap.engine)
        instance = self.node(
            f"db:{snap.connection_id}",
            "database",
            "database_instance",
            snap.connection_name,
            engine=snap.engine,
            family=family,
            connection_id=snap.connection_id,
            snapshot_id=snap.snapshot_id,
            snapshot_version=snap.version,
            snapshot_complete=snap.complete,
        )
        if not snap.complete:
            self.warnings.append(
                f"The snapshot of '{snap.connection_name}' is incomplete; objects it missed "
                "are not in the graph."
            )
        ids: dict[str, int] = {}
        objects = {o.key: o for o in snap.objects}
        for obj in snap.objects:
            ids[obj.key] = self.node(
                f"db:{snap.connection_id}:{obj.key}",
                "database",
                obj.kind,
                obj.name,
                connection_id=snap.connection_id,
                snapshot_id=snap.snapshot_id,
                object_key=obj.key,
                qualified_name=".".join(obj.path),
                engine=snap.engine,
                family=family,
                origin=obj.origin,
            )
        for obj in snap.objects:
            node_id = ids[obj.key]
            parent = ids.get(obj.parent_key or "", instance)
            self.nodes[node_id].parent_id = parent
            sampled = obj.origin != "catalog"
            self.edge(
                parent,
                node_id,
                "contains",
                Certainty.INFERRED if sampled else Certainty.CONFIRMED,
                SERVICE_CONFIDENCE if sampled else 1.0,
                {
                    "type": "schema",
                    "snapshot_id": snap.snapshot_id,
                    "connection_id": snap.connection_id,
                    "object_key": obj.key,
                    "detail": "sampled from the database" if sampled else "database catalog",
                },
            )
            self._structural_references(snap, obj, objects, ids)
        return ids

    def _structural_references(
        self,
        snap: SnapshotIn,
        obj: SnapshotObject,
        objects: dict[str, SnapshotObject],
        ids: dict[str, int],
    ) -> None:
        """Indexes and constraints reference the columns they cover; foreign keys reference
        the table and columns they point to."""
        definition = obj.definition or {}
        parent = objects.get(obj.parent_key or "")
        evidence = {
            "type": "schema",
            "snapshot_id": snap.snapshot_id,
            "connection_id": snap.connection_id,
            "object_key": obj.key,
        }
        columns = definition.get("columns")
        if parent is not None and isinstance(columns, list):
            for col in columns:
                if not isinstance(col, str):
                    continue
                target = ids.get("column:" + "/".join([*parent.path, col]))
                if target is not None:
                    self.edge(
                        ids[obj.key],
                        target,
                        "references",
                        Certainty.CONFIRMED,
                        1.0,
                        {**evidence, "detail": f"{obj.kind} covers column {col}"},
                    )
        refs = definition.get("references")
        if obj.kind == "foreign_key" and isinstance(refs, dict) and parent is not None:
            table = refs.get("table")
            schema = refs.get("schema") or (parent.path[0] if len(parent.path) > 1 else None)
            path = [schema, table] if schema else [table]
            if isinstance(table, str):
                target = ids.get("table:" + "/".join(str(p) for p in path))
                if target is not None:
                    self.edge(
                        ids[obj.key],
                        target,
                        "references",
                        Certainty.CONFIRMED,
                        1.0,
                        {**evidence, "detail": f"foreign key references {table}"},
                    )
                for col in refs.get("columns") or []:
                    target = ids.get("column:" + "/".join(str(p) for p in [*path, col]))
                    if target is not None:
                        self.edge(
                            ids[obj.key],
                            target,
                            "references",
                            Certainty.CONFIRMED,
                            1.0,
                            {**evidence, "detail": f"foreign key references {table}.{col}"},
                        )

    # -- application side --------------------------------------------------------------
    def add_scan(self, scan: ScanIn, resolver: Resolver) -> None:
        repo_key = f"repo:{scan.repository_id}"
        repo = self.node(
            repo_key,
            "application",
            "repository",
            scan.repository,
            repository_id=scan.repository_id,
            scan_id=scan.scan_id,
            commit_sha=scan.commit_sha,
        )
        if not scan.complete:
            self.warnings.append(
                f"The scan of {scan.repository} is incomplete; code it did not analyse is not "
                "in the graph."
            )
        base = {
            "scan_id": scan.scan_id,
            "repository": scan.repository,
            "commit_sha": scan.commit_sha,
        }
        services = self._services(scan, repo)
        comp_nodes: dict[str, int] = {}
        for comp in scan.components:
            comp_nodes[comp.id] = self.node(
                f"code:{scan.repository_id}:component:{comp.analyzer_id}",
                "application",
                comp.kind,
                comp.name,
                parent=services(comp.path),
                framework=comp.framework,
                language=comp.language,
                path=comp.path,
                line=comp.line,
                end_line=comp.end_line,
                symbol=comp.symbol,
                analyzer_certainty=comp.certainty,
                component_id=comp.id,
                details=comp.attributes or None,
                **base,
            )
            self._contains_code(services(comp.path), comp_nodes[comp.id], comp.path, scan)

        def holder_key(component_id: str | None, path: str, symbol: str | None) -> str | int:
            if component_id is not None and component_id in comp_nodes:
                return comp_nodes[component_id]
            if symbol:
                return f"function:{path}::{symbol}"
            return f"file:{path}"

        # Which functions matter: those with database facts, and their callers (transitively).
        relevant: set[str | int] = {
            holder_key(f.component_id, f.path, f.symbol) for f in scan.facts
        }
        self.counts["calls"] += len(scan.calls)
        changed = True
        while changed:
            changed = False
            for call in scan.calls:
                callee = holder_key(call.callee_component_id, call.callee_path, call.callee_symbol)
                caller = holder_key(call.caller_component_id, call.caller_path, call.caller_symbol)
                if (callee in relevant or isinstance(callee, int)) and caller not in relevant:
                    relevant.add(caller)
                    changed = True

        def code_node(holder: str | int) -> int:
            if isinstance(holder, int):
                return holder
            kind, _, rest = holder.partition(":")
            path, _, symbol = rest.partition("::")
            node_id = self.node(
                f"code:{scan.repository_id}:{holder}",
                "application",
                kind,
                symbol or posixpath.basename(path),
                parent=services(path),
                path=path,
                symbol=symbol or None,
                **base,
            )
            self._contains_code(services(path), node_id, path, scan)
            return node_id

        for call in scan.calls:
            callee = holder_key(call.callee_component_id, call.callee_path, call.callee_symbol)
            caller = holder_key(call.caller_component_id, call.caller_path, call.caller_symbol)
            if not (isinstance(callee, int) or callee in relevant) or caller not in relevant:
                continue
            self.counts["calls_kept"] += 1
            self.edge(
                code_node(caller),
                code_node(callee),
                call.kind,
                Certainty.INFERRED,
                CALL_CONFIDENCE,
                {
                    "type": "call",
                    "call_id": call.id,
                    "path": call.path,
                    "line": call.line,
                    "end_line": call.end_line,
                    "reason": call.reason,
                    **base,
                },
            )
        self.counts["functions_pruned"] += len(
            {
                key
                for c in scan.calls
                for key in (
                    holder_key(c.callee_component_id, c.callee_path, c.callee_symbol),
                    holder_key(c.caller_component_id, c.caller_path, c.caller_symbol),
                )
                if isinstance(key, str) and key not in relevant
            }
        )

        for fact in scan.facts:
            self.counts["facts"] += 1
            holder = code_node(holder_key(fact.component_id, fact.path, fact.symbol))
            self._fact(scan, holder, fact, resolver, base)

    def _services(self, scan: ScanIn, repo: int) -> Any:
        dirs = sorted(
            {
                posixpath.dirname(p)
                for p in scan.file_paths
                if posixpath.basename(p) in MANIFEST_NAMES
            },
            key=len,
            reverse=True,
        )
        cache: dict[str, int] = {}

        def service_for(path: str) -> int:
            directory = next((d for d in dirs if d in ("", path) or path.startswith(d + "/")), "")
            if directory in cache:
                return cache[directory]
            label = posixpath.basename(directory) or scan.repository.rsplit("/", 1)[-1]
            manifests = sorted(
                p
                for p in scan.file_paths
                if posixpath.dirname(p) == directory and posixpath.basename(p) in MANIFEST_NAMES
            )
            node_id = self.node(
                f"svc:{scan.repository_id}:{directory}",
                "application",
                "service",
                label,
                parent=repo,
                path=directory or ".",
                manifests=manifests or None,
                repository=scan.repository,
                scan_id=scan.scan_id,
            )
            detail = (
                f"directory with {', '.join(manifests)}"
                if manifests
                else "repository root (no package manifest found)"
            )
            self.edge(
                repo,
                node_id,
                "contains",
                Certainty.INFERRED,
                SERVICE_CONFIDENCE,
                {
                    "type": "manifest",
                    "scan_id": scan.scan_id,
                    "path": directory or ".",
                    "detail": f"service inferred from {detail}",
                },
            )
            cache[directory] = node_id
            return node_id

        return service_for

    def _contains_code(self, service: int, node_id: int, path: str, scan: ScanIn) -> None:
        if (service, node_id, "contains") in self.edges:
            return
        self.edge(
            service,
            node_id,
            "contains",
            Certainty.INFERRED,
            SERVICE_CONFIDENCE,
            {
                "type": "manifest",
                "scan_id": scan.scan_id,
                "path": path,
                "detail": "file is inside the service's directory",
            },
        )

    def _fact(
        self, scan: ScanIn, holder: int, fact: FactIn, resolver: Resolver, base: dict[str, Any]
    ) -> None:
        edge_kind = OPERATION_EDGE.get(fact.operation, "accesses")
        fact_cert = FACT_CERTAINTY.get(fact.certainty, Certainty.UNCERTAIN)
        factor = FACT_FACTOR.get(fact.certainty, 0.4)
        fields_complete = bool(fact.query_sha256 and fact.fields and "*" not in fact.fields)
        evidence = {
            "type": "source_fact",
            "fact_id": fact.id,
            "path": fact.path,
            "line": fact.line,
            "end_line": fact.end_line,
            "symbol": fact.symbol,
            "detector": fact.detector,
            "operation": fact.operation,
            "fact_certainty": fact.certainty,
            "reason": fact.reason,
            "target": fact.target_name,
            "fields": list(fact.fields),
            "fields_complete": fields_complete,
            "query_sha256": fact.query_sha256,
            **base,
        }
        if fact.target_name.startswith("(") or fact.target_kind == "model":
            # Built at runtime, unparsed, or an ORM model whose definition was not found.
            self.counts["facts_unresolvable"] += 1
            label = (
                f"ORM model {fact.target_name} (definition not found)"
                if fact.target_kind == "model"
                else f"Unresolved {fact.target_family.replace('_', '-')} target {fact.target_name}"
            )
            target = self.node(
                f"unresolved:{scan.repository_id}:{fact.target_kind}:{fact.target_name}",
                "database",
                fact.target_kind,
                label,
                status="unresolved",
                family=fact.target_family,
                reason="the code does not name the object statically",
            )
            self.edge(
                holder,
                target,
                edge_kind,
                Certainty.UNCERTAIN,
                factor * MATCH_FACTOR[Match.NOT_FOUND],
                {**evidence, "resolution": "target could not be determined statically"},
                operations=[fact.operation],
            )
            return
        res = resolver.resolve(
            fact.target_kind, fact.target_name, fact.target_family, fact.target_engine
        )
        certainty = weaker(fact_cert, MATCH_CAP[res.match])
        confidence = factor * MATCH_FACTOR[res.match]
        ev = {**evidence, "resolution": res.match.value, "resolution_detail": res.detail}
        if res.match == Match.NOT_FOUND:
            self.counts["facts_not_found"] += 1
            target = self.node(
                f"missing:{fact.target_family}:{fact.target_kind}:{fact.target_name.lower()}",
                "database",
                fact.target_kind,
                fact.target_name,
                status="not_found",
                family=fact.target_family,
                engine=fact.target_engine,
                reason=res.detail,
                snapshots_searched=res.searched,
            )
            self.edge(
                holder, target, edge_kind, certainty, confidence, ev, operations=[fact.operation]
            )
            return
        if res.match in (Match.AMBIGUOUS, Match.OVERLAP):
            self.counts["facts_ambiguous"] += 1
        else:
            self.counts["facts_resolved"] += 1
        for obj in res.candidates:
            target = self.by_key[f"db:{obj.connection_id}:{obj.key}"]
            # What the evidence says about which columns are used: a parsed literal query
            # lists them completely; anything else (ORM calls, SELECT *) may use any column.
            self.edge(
                holder, target, edge_kind, certainty, confidence, ev,
                operations=[fact.operation],
                columns_known=list(fact.fields) if fields_complete else [],
                columns_unknown=not fields_complete,
            )  # fmt: skip
            self._fields(holder, obj, fact, resolver, certainty, confidence, ev, res)

    def _fields(
        self,
        holder: int,
        obj: SnapshotObject,
        fact: FactIn,
        resolver: Resolver,
        certainty: Certainty,
        confidence: float,
        evidence: dict[str, Any],
        res: Resolution,
    ) -> None:
        kind = CHILD_KIND.get(family_of(obj.engine))
        if kind is None:
            return
        for name in fact.fields:
            if name == "*":
                continue
            col = resolver.child(obj, kind, name)
            if col is None:
                continue
            col_cert = certainty
            if col.name != name or col.origin != "catalog":
                col_cert = weaker(col_cert, Certainty.INFERRED)
            self.edge(
                holder,
                self.by_key[f"db:{col.connection_id}:{col.key}"],
                "references",
                col_cert,
                confidence,
                {**evidence, "detail": f"{kind} {col.name} is used by the {fact.operation}"},
                operations=[fact.operation],
            )

    # -- derived -----------------------------------------------------------------------
    def add_derived(self) -> None:
        """Connection definitions -> the project's database of that engine (when there is
        exactly one); services -> the databases their code accesses."""
        instances: dict[str, list[int]] = {}
        for n in self.nodes:
            if n.kind == "database_instance":
                instances.setdefault(n.attributes.get("engine", ""), []).append(n.id)
        for n in list(self.nodes):
            if n.kind != "connection" or n.layer != "application":
                continue
            engine = (n.attributes.get("details") or {}).get("engine")
            matches = instances.get(engine or "", [])
            if engine and len(matches) == 1:
                self.edge(
                    n.id,
                    matches[0],
                    "connects_to",
                    Certainty.INFERRED,
                    0.6,
                    {
                        "type": "derived",
                        "detail": f"the only {engine} connection in the project; the client's "
                        "configuration is not read, so this is a match by engine",
                    },
                )
        derived: dict[tuple[int, int], list[Edge]] = {}
        for e in list(self.edges.values()):
            if e.kind not in ACCESS_EDGES:
                continue
            service = self._ancestor(e.src, "service")
            instance = self._ancestor(e.dst, "database_instance")
            if service is not None and instance is not None:
                derived.setdefault((service, instance), []).append(e)
        for (service, instance), edges in derived.items():
            best = max(edges, key=lambda e: (RANK[e.certainty], e.confidence))
            self.edge(
                service,
                instance,
                "depends_on",
                best.certainty,
                best.confidence,
                {
                    "type": "derived",
                    "detail": f"derived from {len(edges)} access edge(s) from code in this service",
                },
            )

    def _ancestor(self, node_id: int, kind: str) -> int | None:
        seen = 0
        current: int | None = node_id
        while current is not None and seen < 64:
            if self.nodes[current].kind == kind:
                return current
            current = self.nodes[current].parent_id
            seen += 1
        return None

    def result(self) -> BuiltGraph:
        edges = sorted(self.edges.values(), key=lambda e: e.id)
        by_kind: dict[str, int] = {}
        for n in self.nodes:
            by_kind[n.kind] = by_kind.get(n.kind, 0) + 1
        edge_kinds: dict[str, int] = {}
        certainty: dict[str, int] = {}
        for e in edges:
            edge_kinds[e.kind] = edge_kinds.get(e.kind, 0) + 1
            certainty[e.certainty.value] = certainty.get(e.certainty.value, 0) + 1
        stats = {
            "nodes": len(self.nodes),
            "edges": len(edges),
            "nodes_by_kind": dict(sorted(by_kind.items())),
            "edges_by_kind": dict(sorted(edge_kinds.items())),
            "edges_by_certainty": certainty,
            "not_found_nodes": sum(1 for n in self.nodes if n.status == "not_found"),
            "unresolved_nodes": sum(1 for n in self.nodes if n.status == "unresolved"),
            **self.counts,
        }
        return BuiltGraph(self.nodes, edges, stats, self.warnings, list(LIMITATIONS))


def build_graph(scans: Iterable[ScanIn], snapshots: Iterable[SnapshotIn]) -> BuiltGraph:
    scans = list(scans)
    snapshots = list(snapshots)
    builder = GraphBuilder()
    for snap in snapshots:
        builder.add_snapshot(snap)
    resolver = Resolver([(s.snapshot_id, s.engine, s.objects) for s in snapshots])
    for scan in scans:
        builder.add_scan(scan, resolver)
    builder.add_derived()
    if not scans:
        builder.warnings.append("No source scan in the project: the graph has no application side.")
    if not snapshots:
        builder.warnings.append(
            "No schema snapshot in the project: every code target is shown as not found."
        )
    return builder.result()
