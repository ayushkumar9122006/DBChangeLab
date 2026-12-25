"""Workload statistics, query fingerprints and query plans.

Only normalised query text (literals replaced by ``?``) leaves this module, so captured
statements hold no data values. Counters are cumulative since ``stats_since``. Plans come
from ``EXPLAIN`` without ``ANALYZE``: the statement is planned, never executed.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

import sqlglot
from pydantic import BaseModel
from sqlglot import expressions as exp
from sqlglot.errors import SqlglotError

from .errors import AdapterError, ReadOnlyViolation
from .sql_guard import assert_read_only_sql

MAX_QUERIES = 200
MAX_TEXT = 4000
SYSTEM_SCHEMAS = {"pg_catalog", "information_schema", "performance_schema", "mysql", "sys"}
_KINDS: dict[type[exp.Expr], str] = {
    exp.Select: "select",
    exp.Insert: "insert",
    exp.Update: "update",
    exp.Delete: "delete",
    exp.Union: "select",
}


class Fingerprint(BaseModel):
    fingerprint: str
    text: str
    kind: str  # select | insert | update | delete


class QueryStat(Fingerprint):
    calls: int
    total_ms: float
    mean_ms: float
    min_ms: float | None = None
    max_ms: float | None = None
    stddev_ms: float | None = None
    p95_ms: float | None = None
    p99_ms: float | None = None
    rows_returned: int = 0
    rows_examined: int | None = None
    cache_hit_blocks: int | None = None
    read_blocks: int | None = None
    temp_disk: int | None = None
    no_index_used: int | None = None


class TableStat(BaseModel):
    table: str  # schema.table, or table where the engine has no schemas
    rows: int | None = None
    full_scans: int | None = None
    full_scan_rows: int | None = None


class IndexStat(BaseModel):
    table: str
    name: str
    columns: list[str]
    unique: bool = False
    primary: bool = False
    partial: bool = False
    method: str = "btree"
    scans: int | None = None  # None: usage is not known
    size_bytes: int | None = None


class WorkloadData(BaseModel):
    queries: list[QueryStat] = []
    tables: list[TableStat] = []
    indexes: list[IndexStat] = []
    stats_since: str | None = None
    limitations: list[str] = []


class PlanNode(BaseModel):
    depth: int
    operation: str
    relation: str | None = None
    index: str | None = None
    rows: float | None = None
    cost: float | None = None


class PlanReport(BaseModel):
    nodes: list[PlanNode]
    warnings: list[str]
    analyzed: Literal[False] = False


def fingerprint(sql: str, dialect: str) -> Fingerprint | None:
    """The statement with literals removed. None for anything but a single
    SELECT/INSERT/UPDATE/DELETE, and for statements on system catalogs."""
    cleaned = sql.replace("(...)", "(?)")  # MySQL digest text abbreviates lists
    try:
        parsed = [s for s in sqlglot.parse(cleaned, read=dialect) if s is not None]
    except (SqlglotError, RecursionError):
        return None
    if len(parsed) != 1 or type(parsed[0]) not in _KINDS:
        return None
    statement = parsed[0]
    for table in statement.find_all(exp.Table):
        if table.db.lower() in SYSTEM_SCHEMAS or table.name.lower().startswith(("pg_", "sqlite_")):
            return None
    for call in statement.find_all(exp.Anonymous):
        if call.name.lower().startswith("pg_"):  # administration and introspection
            return None

    def strip(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Literal | exp.Parameter | exp.Placeholder | exp.Boolean):
            return exp.var("?")
        return node

    statement = statement.transform(strip)
    for found in statement.find_all(exp.In):
        items = found.expressions
        if items and all(isinstance(i, exp.Var) and i.name == "?" for i in items):
            found.set("expressions", [exp.var("?")])
    for node in statement.walk():
        node.comments = None
    text = statement.sql(dialect=dialect)[:MAX_TEXT]
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    return Fingerprint(fingerprint=digest, text=text, kind=_KINDS[type(parsed[0])])


def merge_queries(
    rows: list[tuple[str, dict[str, Any]]], dialect: str
) -> tuple[list[QueryStat], int]:
    """Fingerprint engine statistics rows and add up those with the same shape. Returns the
    costliest queries and how many rows were left out."""
    found: dict[str, QueryStat] = {}
    skipped = 0
    for sql, stats in rows:
        shape = fingerprint(sql, dialect)
        if shape is None:
            skipped += 1
            continue
        new = QueryStat(**shape.model_dump(), **stats)
        old = found.get(shape.fingerprint)
        if old is None:
            found[shape.fingerprint] = new
            continue
        old.calls += new.calls
        old.total_ms += new.total_ms
        old.mean_ms = old.total_ms / max(old.calls, 1)
        old.rows_returned += new.rows_returned
        for name in ("rows_examined", "cache_hit_blocks", "read_blocks", "temp_disk",
                     "no_index_used"):  # fmt: skip
            a, b = getattr(old, name), getattr(new, name)
            if a is not None or b is not None:
                setattr(old, name, (a or 0) + (b or 0))
        # Spread and percentiles of two entries cannot be combined.
        old.stddev_ms = old.p95_ms = old.p99_ms = None
        old.min_ms = min((v for v in (old.min_ms, new.min_ms) if v is not None), default=None)
        old.max_ms = max((v for v in (old.max_ms, new.max_ms) if v is not None), default=None)
    ordered = sorted(found.values(), key=lambda q: -q.total_ms)
    return ordered[:MAX_QUERIES], skipped


def check_explainable(sql: str, dialect: str) -> str:
    """Only a single read query may be planned."""
    assert_read_only_sql(sql, dialect)
    statement = sql.strip().rstrip(";").strip()
    parsed = sqlglot.parse_one(statement, read=dialect)
    if not isinstance(parsed, exp.Select | exp.SetOperation):
        raise ReadOnlyViolation("only SELECT statements can be explained")
    return statement


def postgres_plan(document: Any) -> PlanReport:
    nodes: list[PlanNode] = []

    def walk(node: dict[str, Any], depth: int) -> None:
        nodes.append(
            PlanNode(
                depth=depth,
                operation=str(node.get("Node Type", "?")),
                relation=node.get("Relation Name"),
                index=node.get("Index Name"),
                rows=node.get("Plan Rows"),
                cost=node.get("Total Cost"),
            )
        )
        for child in node.get("Plans") or []:
            walk(child, depth + 1)

    parsed = json.loads(document) if isinstance(document, str) else document
    walk(parsed[0]["Plan"], 0)
    warnings = [
        f"Sequential scan of {n.relation} (about {n.rows:g} rows returned)."
        for n in nodes
        if n.operation in ("Seq Scan", "Parallel Seq Scan")
    ]
    warnings += ["The plan sorts rows." for n in nodes if n.operation == "Sort"]
    return PlanReport(nodes=nodes, warnings=warnings)


def mysql_plan(document: str) -> PlanReport:
    nodes: list[PlanNode] = []
    warnings: list[str] = []

    def walk(node: Any, depth: int) -> None:
        if isinstance(node, list):
            for child in node:
                walk(child, depth)
            return
        if not isinstance(node, dict):
            return
        if "table_name" in node:
            access = str(node.get("access_type", "?"))
            cost = (node.get("cost_info") or {}).get("prefix_cost")
            nodes.append(
                PlanNode(
                    depth=depth, operation=access, relation=node["table_name"],
                    index=node.get("key"), rows=node.get("rows_examined_per_scan"),
                    cost=float(cost) if cost else None,
                )
            )  # fmt: skip
            if access == "ALL":
                warnings.append(f"Full table scan of {node['table_name']}.")
        if node.get("using_filesort"):
            warnings.append("The plan sorts rows (filesort).")
        if node.get("using_temporary_table"):
            warnings.append("The plan builds a temporary table.")
        for child in node.values():
            walk(child, depth + 1)

    walk(json.loads(document), 0)
    if nodes:
        top = min(n.depth for n in nodes)
        nodes = [n.model_copy(update={"depth": n.depth - top}) for n in nodes]
    return PlanReport(nodes=nodes, warnings=warnings)


def sqlite_plan(rows: list[list[Any]]) -> PlanReport:
    depth: dict[int, int] = {0: -1}
    nodes, warnings = [], []
    for node_id, parent, _, detail in rows:
        depth[node_id] = depth.get(parent, -1) + 1
        match = re.match(r"(SCAN|SEARCH)\s+(\S+)", str(detail))
        index = re.search(r"INDEX\s+(\S+)", str(detail))
        nodes.append(
            PlanNode(
                depth=depth[node_id],
                operation=str(detail),
                relation=match.group(2) if match else None,
                index=index.group(1) if index else None,
            )
        )
        if match and match.group(1) == "SCAN" and not index:
            warnings.append(f"Full table scan of {match.group(2)}.")
        if "TEMP B-TREE" in str(detail):
            warnings.append("The plan builds a temporary B-tree (sorting or grouping).")
    return PlanReport(nodes=nodes, warnings=warnings)


def limitation(what: str, exc: AdapterError) -> str:
    message = re.sub(r"'[^']*'|\"[^\"]*\"", "…", exc.message)
    return f"{what} not available ({exc.category}: {message})"
