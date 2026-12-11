"""Graph resolution, certainty rules and traversals on small hand-built inputs."""

from __future__ import annotations

import pytest

from app.graph.builder import (
    CallIn,
    ComponentIn,
    FactIn,
    ScanIn,
    SnapshotIn,
    build_graph,
)
from app.graph.resolver import Match, Resolver, SnapshotObject, globs_overlap, split_name
from app.graph.traversal import GEdge, GNode, LoadedGraph, blast_radius, path_between

pytestmark = pytest.mark.unit


def obj(sid: str, engine: str, kind: str, *path: str, parent: str | None = None,
        origin: str = "catalog", **definition: object) -> SnapshotObject:  # fmt: skip
    return SnapshotObject(
        snapshot_id=sid, connection_id=f"c-{sid}", engine=engine,
        key=f"{kind}:{'/'.join(path)}", kind=kind, name=path[-1], path=tuple(path),
        parent_key=parent, origin=origin, definition=dict(definition),
    )  # fmt: skip


def pg_objects(sid: str = "s1", schema: str = "public") -> list[SnapshotObject]:
    t = f"table:{schema}/orders"
    return [
        obj(sid, "postgresql", "schema", schema),
        obj(sid, "postgresql", "table", schema, "orders", parent=f"schema:{schema}"),
        obj(sid, "postgresql", "column", schema, "orders", "id", parent=t),
        obj(sid, "postgresql", "column", schema, "orders", "status", parent=t),
        obj(sid, "postgresql", "index", schema, "orders", "ix_status", parent=t,
            columns=["status"]),
        obj(sid, "postgresql", "table", schema, "customers", parent=f"schema:{schema}"),
        obj(sid, "postgresql", "foreign_key", schema, "orders", "fk_customer", parent=t,
            columns=["id"], references={"schema": schema, "table": "customers", "columns": ["id"]}),
    ]  # fmt: skip


def test_names_and_glob_overlap() -> None:
    assert split_name('"shop"."Orders"') == ["shop", "Orders"]
    assert split_name("[dbo].[orders]") == ["dbo", "orders"]
    assert globs_overlap("order:*", "order:*")
    assert globs_overlap("checkout:*:status", "checkout:*")
    assert globs_overlap("*", "anything:here")
    assert not globs_overlap("cart:*", "order:*")


def test_relational_resolution_rules() -> None:
    r = Resolver([("s1", "postgresql", pg_objects())])
    assert r.resolve("table", "orders", "relational", None).match == Match.EXACT
    assert r.resolve("table", "public.orders", "relational", "postgresql").match == Match.EXACT
    assert r.resolve("table", "ORDERS", "relational", None).match == Match.NORMALIZED
    assert r.resolve("table", "orders", "relational", "mysql").match == Match.NOT_FOUND
    missing = r.resolve("table", "invoices", "relational", None)
    assert missing.match == Match.NOT_FOUND and "1" in missing.detail
    # Outside the default schema: the code does not say which schema, so not exact.
    shop = Resolver([("s1", "postgresql", pg_objects(schema="shop"))])
    assert shop.resolve("table", "orders", "relational", None).match == Match.NORMALIZED
    assert shop.resolve("table", "shop.orders", "relational", None).match == Match.EXACT
    # The same table in two databases of the project: ambiguous, never picked.
    two = Resolver([("s1", "postgresql", pg_objects("s1")), ("s2", "postgresql", pg_objects("s2"))])
    res = two.resolve("table", "orders", "relational", None)
    assert res.match == Match.AMBIGUOUS and len(res.candidates) == 2
    # No database of the family at all.
    none = Resolver([])
    assert "no snapshot" in none.resolve("collection", "x", "document", None).detail


def test_key_value_and_document_resolution() -> None:
    kv = [obj("r", "redis", "key_pattern", "db0", "order:*", origin="inferred"),
          obj("r", "redis", "key_pattern", "db0", "checkout:*:status", origin="inferred")]  # fmt: skip
    r = Resolver([("r", "redis", kv)])
    assert r.resolve("key_pattern", "order:*", "key_value", "redis").match == Match.NORMALIZED
    assert r.resolve("key_pattern", "checkout:*", "key_value", "redis").match == Match.OVERLAP
    nf = r.resolve("key_pattern", "cart:*", "key_value", "redis")
    assert nf.match == Match.NOT_FOUND and "sampling" in nf.detail
    docs = [obj("m", "mongodb", "collection", "shop", "reviews"),
            obj("m", "mongodb", "collection", "archive", "reviews")]  # fmt: skip
    m = Resolver([("m", "mongodb", docs)])
    assert m.resolve("collection", "reviews", "document", "mongodb").match == Match.AMBIGUOUS
    assert m.resolve("collection", "shop.reviews", "document", None).match == Match.EXACT


def _fact(fid: str, name: str, op: str, certainty: str, *, component: str | None = None,
          fields: tuple[str, ...] = (), sql: bool = False, kind: str = "table",
          family: str = "relational", symbol: str | None = None, path: str = "app/api.py") -> FactIn:  # fmt: skip
    return FactIn(
        id=fid, component_id=component, detector="python", target_kind=kind, target_name=name,
        target_family=family, target_engine=None, fields=fields, operation=op,
        certainty=certainty, reason="test", path=path, line=3, end_line=3, symbol=symbol,
        query_sha256="ab" * 32 if sql else None,
    )  # fmt: skip


def _scan(facts: list[FactIn], calls: list[CallIn] | None = None) -> ScanIn:
    comps = [
        ComponentIn(id="e1", analyzer_id="a1", kind="endpoint", name="GET /orders",
                    framework="fastapi", language="python", certainty="exact", path="app/api.py",
                    line=1, end_line=9, symbol="list_orders"),
        ComponentIn(id="j1", analyzer_id="a2", kind="job", name="nightly", framework="celery",
                    language="python", certainty="exact", path="app/jobs.py", line=1, end_line=9,
                    symbol="nightly"),
    ]  # fmt: skip
    return ScanIn(scan_id="scan", repository_id="repo", repository="acme/shop", commit_sha="f" * 40,
                  complete=True, file_paths=["pyproject.toml", "app/api.py", "app/jobs.py"],
                  components=comps, facts=facts, calls=calls or [])  # fmt: skip


def _snap() -> SnapshotIn:
    return SnapshotIn(snapshot_id="s1", connection_id="c-s1", connection_name="db",
                      engine="postgresql", version=1, complete=True, objects=pg_objects())  # fmt: skip


def _loaded(built):  # type: ignore[no-untyped-def]
    return LoadedGraph(
        [GNode(n.id, n.key, n.layer, n.kind, n.label, n.status, n.parent_id, n.attributes)
         for n in built.nodes],
        [GEdge(e.id, e.src, e.dst, e.kind, e.certainty, e.confidence, e.attributes)
         for e in built.edges],
    )  # fmt: skip


def test_certainty_and_confidence_rules() -> None:
    built = build_graph([_scan([
        _fact("f1", "orders", "read", "exact", component="e1", fields=("id", "status"), sql=True),
        _fact("f2", "Orders", "read", "exact", component="e1"),
        _fact("f3", "orders", "write", "inferred", component="j1"),
        _fact("f4", "(dynamic table name)", "unknown", "uncertain", component="j1"),
        _fact("f5", "invoices", "read", "exact", component="j1"),
    ])], [_snap()])  # fmt: skip
    nodes = {n.key: n for n in built.nodes}
    edges = {(built.nodes[e.src].label, built.nodes[e.dst].label, e.kind): e for e in built.edges}
    read = edges[("GET /orders", "orders", "reads")]
    # Two facts: an exact literal query (confirmed) and a case-folded match (inferred); the
    # edge keeps the strongest and lists both pieces of evidence.
    assert read.certainty == "confirmed" and read.confidence == 1.0
    assert len(read.evidence) == 2 and read.attributes["columns_known"] == ["id", "status"]
    assert read.attributes["columns_unknown"] is True  # the second fact names no columns
    assert edges[("GET /orders", "status", "references")].certainty == "confirmed"
    write = edges[("nightly", "orders", "writes")]
    assert write.certainty == "inferred" and write.confidence == pytest.approx(0.7)
    missing = nodes["missing:relational:table:invoices"]
    assert missing.status == "not_found"
    assert edges[("nightly", "invoices", "reads")].certainty == "uncertain"
    assert any(n.status == "unresolved" for n in built.nodes)
    # Catalog structure is confirmed; the index and foreign key reference their targets.
    assert edges[("ix_status", "status", "references")].certainty == "confirmed"
    assert ("fk_customer", "customers", "references") in edges
    # The service depends on the database (derived, as certain as its best access edge).
    dep = edges[("shop", "db", "depends_on")]
    assert dep.certainty == "confirmed" and dep.evidence[0]["type"] == "derived"
    stats = built.stats
    assert (
        stats["facts"] == 5 and stats["facts_not_found"] == 1 and stats["facts_unresolvable"] == 1
    )


def test_blast_radius_rules_on_a_column() -> None:
    calls = [CallIn(id="k1", kind="enqueues", caller_path="app/api.py", caller_symbol="list_orders",
                    caller_component_id="e1", callee_path="app/jobs.py", callee_symbol="nightly",
                    callee_component_id="j1", reason="test", path="app/api.py", line=5, end_line=5),
             CallIn(id="k2", kind="calls", caller_path="app/jobs.py", caller_symbol="helper",
                    caller_component_id=None, callee_path="app/jobs.py", callee_symbol="unused",
                    callee_component_id=None, reason="test", path="app/jobs.py", line=7, end_line=7)]  # fmt: skip
    built = build_graph([_scan([
        # Literal SQL naming only "id": does not use status, so not affected by it.
        _fact("f1", "orders", "read", "exact", component="e1", fields=("id",), sql=True),
        # ORM write with no column list: might use status (uncertain).
        _fact("f2", "orders", "write", "inferred", component="j1"),
    ], calls)], [_snap()])  # fmt: skip
    g = _loaded(built)
    by_label = {n.label: n.id for n in built.nodes}
    # Functions with no path to the database are not added to the graph.
    assert "unused" not in by_label and built.stats["functions_pruned"] == 2
    status = next(n.id for n in built.nodes if n.key.endswith("column:public/orders/status"))
    res = blast_radius(g, status)
    got = {g.nodes[r.node_id].label: r.certainty.value for r in res.reached}
    assert got["ix_status"] == "confirmed"  # the index on the column
    assert got["nightly"] == "uncertain"  # table-level ORM write, columns unknown
    # GET /orders reads orders with a complete column list without status, but it
    # enqueues the job that may use status: reached through the job, not directly.
    reached = {g.nodes[r.node_id].label: r for r in res.reached}
    assert [s.relation for s in reached["GET /orders"].path][-1] == "enqueued_by"
    assert got["shop"] == "uncertain"
    assert res.notes

    # Removing the table affects its columns, index, the foreign key and both components.
    orders = by_label["orders"]
    table = {g.nodes[r.node_id].label: r.certainty.value for r in blast_radius(g, orders).reached}
    assert {"id", "status", "ix_status", "fk_customer", "GET /orders", "nightly"} <= set(table)
    assert table["GET /orders"] == "confirmed"
    customers = by_label["customers"]
    via_fk = {g.nodes[r.node_id].label for r in blast_radius(g, customers).reached}
    assert "fk_customer" in via_fk
    # No recorded dependency of GET /orders on the status column (reading the table with
    # other columns is not one); its dependency on the table is confirmed.
    assert path_between(g, by_label["GET /orders"], status) is None
    to_table = path_between(g, by_label["GET /orders"], orders)
    assert to_table is not None and to_table.certainty.value == "confirmed"
    via_job = path_between(g, by_label["shop"], orders)
    assert via_job is not None
