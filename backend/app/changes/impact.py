"""Application impact: the blast radius of every existing object a migration touches."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from dbchangelab_analysis.migrations import OpKind

from app.changes.analyzer import Analysed, Finding, Severity, describe
from app.graph import traversal

MAX_ITEMS = 100
# Changes after which code that uses the old object stops working.
BREAKING = {
    OpKind.DROP_TABLE, OpKind.RENAME_TABLE, OpKind.DROP_COLUMN, OpKind.RENAME_COLUMN,
}  # fmt: skip
# Changes that can make code that worked before fail or behave differently.
AFFECTING = {
    OpKind.TRUNCATE_TABLE, OpKind.ALTER_COLUMN_TYPE, OpKind.ALTER_COLUMN, OpKind.SET_NOT_NULL,
    OpKind.ADD_COLUMN, OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT, OpKind.DROP_INDEX,
    OpKind.DATA_UPDATE, OpKind.DATA_DELETE,
}  # fmt: skip


@dataclass
class Target:
    node_id: int
    label: str


def _node_for(
    graph: traversal.LoadedGraph, by_key: dict[str, int], connection_id: str, a: Analysed
) -> Target | None:
    """The graph node of what the operation changes: the column when it is one, otherwise the
    table."""
    for key in (a.column_key, a.table_key):
        if key and (node_id := by_key.get(f"db:{connection_id}:{key}")) is not None:
            return Target(node_id, graph.nodes[node_id].label)
    return None


def _relevant(a: Analysed) -> bool:
    if a.status in ("already_applied", "conflict", "new_object"):
        return False
    if a.op.kind in BREAKING:
        return True
    if a.op.kind is OpKind.ADD_COLUMN:  # only writers break, and only if it is required
        return a.op.nullable is False and a.op.default in (None, "null") and not a.op.generated
    return a.op.kind in AFFECTING


def application_impact(
    graph: traversal.LoadedGraph,
    connection_id: str,
    analysed: list[Analysed],
    migration_path: str | None,
) -> tuple[list[dict[str, Any]], list[Finding], int]:
    """(impact per operation, findings, operations whose object is not in the graph)."""
    by_key = {n.key: n.id for n in graph.nodes.values()}
    impacts: list[dict[str, Any]] = []
    findings: list[Finding] = []
    missing = 0
    for a in analysed:
        if not _relevant(a):
            continue
        target = _node_for(graph, by_key, connection_id, a)
        if target is None:
            missing += 1
            continue
        result = traversal.blast_radius(graph, target.node_id)
        items = []
        for reached in result.reached:
            node = graph.nodes[reached.node_id]
            if node.layer != "application":
                continue
            # Migrations are history, not running code.
            if node.kind == "migration" or (
                migration_path and node.attributes.get("path") == migration_path
            ):
                continue
            if a.op.kind is OpKind.ADD_COLUMN and not any(
                graph.edges[s.edge_id].kind in ("writes", "maps_to") for s in reached.path
            ):
                continue
            items.append({
                "node_id": node.id, "kind": node.kind, "label": node.label,
                "certainty": reached.certainty.value,
                "direct": not any(s.relation in ("called_by", "enqueued_by") for s in reached.path),
                "path": node.attributes.get("path"), "line": node.attributes.get("line"),
                "repository": node.attributes.get("repository"),
                "commit_sha": node.attributes.get("commit_sha"),
                "edge_id": reached.path[-1].edge_id if reached.path else None,
            })  # fmt: skip
        if not items:
            continue
        rank = {"confirmed": 0, "inferred": 1, "uncertain": 2}
        items.sort(key=lambda i: (rank[str(i["certainty"])], str(i["kind"]), str(i["label"])))
        counts: dict[str, int] = {c: sum(1 for i in items if i["certainty"] == c) for c in rank}
        impacts.append({
            "operation": a.index, "object": target.label, "node_id": target.node_id,
            "counts": counts, "total": len(items), "items": items[:MAX_ITEMS],
        })  # fmt: skip
        findings.append(_finding(a, counts, items))
    return impacts, findings, missing


def _finding(a: Analysed, counts: dict[str, int], items: list[dict[str, Any]]) -> Finding:
    confirmed, inferred = counts["confirmed"], counts["inferred"]
    if a.op.kind in BREAKING:
        severity = (
            Severity.CRITICAL if confirmed else Severity.HIGH if inferred else Severity.MEDIUM
        )
        title = f"Code depends on what '{describe(a.op)}' removes or renames"
        advice = "Change and deploy this code before the migration runs."
    else:
        severity = Severity.MEDIUM if confirmed or inferred else Severity.LOW
        title = f"Code uses what '{describe(a.op)}' changes"
        advice = "Check these call sites against the new definition."
    named = [f"{i['kind']} {i['label']} ({i['certainty']})" for i in items[:10]]
    return Finding(
        "application_impact", severity, title,
        f"{len(items)} application component(s): {confirmed} confirmed, {inferred} inferred, "
        f"{counts['uncertain']} uncertain.", advice, a.index,
        "high" if confirmed else "medium" if inferred else "low", named,
    )  # fmt: skip
