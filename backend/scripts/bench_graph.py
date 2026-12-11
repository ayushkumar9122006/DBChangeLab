"""Measure graph build and traversal time on a synthetic project.

SYNTHETIC DATA: the inputs are generated (tables, columns, endpoints, functions,
facts and calls with a fixed random seed); they are not from a real application.
This measures the in-memory builder and traversals only: loading inputs from and
storing the graph in PostgreSQL is not included.

    uv run python scripts/bench_graph.py --tables 2000 --components 5000
"""

from __future__ import annotations

import argparse
import platform
import random
import statistics
import time
from collections.abc import Callable
from typing import Any

from app.graph.builder import CallIn, ComponentIn, FactIn, ScanIn, SnapshotIn, build_graph
from app.graph.resolver import SnapshotObject
from app.graph.traversal import GEdge, GNode, LoadedGraph, blast_radius, dependencies, neighbourhood


def snapshot(tables: int, columns: int) -> SnapshotIn:
    objs = [
        SnapshotObject(
            "s",
            "c",
            "postgresql",
            "schema:public",
            "schema",
            "public",
            ("public",),
            None,
            "catalog",
        )
    ]
    for t in range(tables):
        name = f"t{t}"
        tkey = f"table:public/{name}"
        objs.append(
            SnapshotObject(
                "s",
                "c",
                "postgresql",
                tkey,
                "table",
                name,
                ("public", name),
                "schema:public",
                "catalog",
            )
        )
        for c in range(columns):
            objs.append(
                SnapshotObject(
                    "s",
                    "c",
                    "postgresql",
                    f"column:public/{name}/c{c}",
                    "column",
                    f"c{c}",
                    ("public", name, f"c{c}"),
                    tkey,
                    "catalog",
                )
            )
        if t:
            ref = f"t{t - 1}"
            objs.append(
                SnapshotObject(
                    "s",
                    "c",
                    "postgresql",
                    f"foreign_key:public/{name}/fk",
                    "foreign_key",
                    "fk",
                    ("public", name, "fk"),
                    tkey,
                    "catalog",
                    {
                        "columns": ["c0"],
                        "references": {"schema": "public", "table": ref, "columns": ["c0"]},
                    },
                )
            )
    return SnapshotIn("s", "c", "synthetic", "postgresql", 1, True, objs)


def scan(rng: random.Random, tables: int, columns: int, components: int, facts: int) -> ScanIn:
    comps, fs, calls = [], [], []
    for i in range(components):
        path = f"app/m{i % 200}.py"
        kind = "endpoint" if i % 3 else "job"
        comps.append(
            ComponentIn(
                f"k{i}",
                f"a{i}",
                kind,
                f"{kind} {i}",
                "fastapi",
                "python",
                "exact",
                path,
                10,
                20,
                f"f{i}",
            )
        )
        for j in range(facts):
            t = rng.randrange(tables)
            fields = tuple(f"c{rng.randrange(columns)}" for _ in range(2)) if j % 2 else ()
            fs.append(
                FactIn(
                    f"f{i}-{j}",
                    f"k{i}",
                    "python.sql",
                    "table",
                    f"t{t}",
                    "relational",
                    "postgresql",
                    fields,
                    rng.choice(["read", "write"]),
                    rng.choice(["exact", "inferred", "uncertain"]),
                    "synthetic",
                    path,
                    12 + j,
                    12 + j,
                    f"f{i}",
                    "0" * 64 if fields else None,
                )
            )
        if i and i % 4 == 0:
            callee = rng.randrange(components)
            calls.append(
                CallIn(
                    f"call{i}",
                    "calls",
                    path,
                    f"f{i}",
                    f"k{i}",
                    f"app/m{callee % 200}.py",
                    f"f{callee}",
                    f"k{callee}",
                    "synthetic",
                    path,
                    15,
                    15,
                )
            )
    files = sorted({c.path for c in comps})
    return ScanIn("scan", "repo", "synthetic/app", "0" * 40, True, files, comps, fs, calls)


def timed(fn: Callable[[], Any], runs: int) -> tuple[list[float], Any]:
    out, result = [], None
    for _ in range(runs):
        t0 = time.perf_counter()
        result = fn()
        out.append((time.perf_counter() - t0) * 1000)
    return out, result


def fmt(ms: list[float]) -> str:
    return (
        f"median {statistics.median(ms):.1f} ms, min {min(ms):.1f}, max {max(ms):.1f} (n={len(ms)})"
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tables", type=int, default=2000)
    p.add_argument("--columns", type=int, default=10)
    p.add_argument("--components", type=int, default=5000)
    p.add_argument("--facts", type=int, default=4, help="facts per component")
    p.add_argument("--runs", type=int, default=5)
    a = p.parse_args()
    rng = random.Random(42)  # noqa: S311 - reproducible synthetic data, not security
    snap = snapshot(a.tables, a.columns)
    sc = scan(rng, a.tables, a.columns, a.components, a.facts)

    build_ms, built = timed(lambda: build_graph([sc], [snap]), a.runs)
    nodes = [
        GNode(n.id, n.key, n.layer, n.kind, n.label, n.status, n.parent_id, n.attributes)
        for n in built.nodes
    ]
    edges = [
        GEdge(e.id, e.src, e.dst, e.kind, e.certainty, e.confidence, e.attributes)
        for e in built.edges
    ]
    load_ms, graph = timed(lambda: LoadedGraph(nodes, edges), a.runs)

    by_key = {n.key: n.id for n in nodes}
    hot = max((n for n in nodes if n.kind == "table"), key=lambda n: len(graph.inc.get(n.id, [])))
    column = by_key.get(f"{hot.key}/c0".replace(":table:", ":column:"))
    endpoint = next(n for n in nodes if n.kind == "endpoint")

    print("SYNTHETIC benchmark (generated inputs, in-memory only)")
    print(f"python {platform.python_version()} on {platform.machine()}, {platform.system()}")
    print(
        f"inputs: {a.tables} tables x {a.columns} columns, {a.components} components, "
        f"{len(sc.facts)} facts, {len(sc.calls)} calls"
    )
    print(f"graph: {len(nodes)} nodes, {len(edges)} edges")
    print(f"build_graph:        {fmt(build_ms)}")
    print(f"index (LoadedGraph): {fmt(load_ms)}")
    br_ms, br = timed(lambda: blast_radius(graph, hot.id), a.runs)
    print(
        f"blast radius, busiest table ({len(graph.inc.get(hot.id, []))} incoming edges, "
        f"{len(br.reached)} reached{' , truncated' if br.truncated else ''}): {fmt(br_ms)}"
    )
    if column is not None:
        col_ms, col = timed(lambda: blast_radius(graph, column), a.runs)
        print(f"blast radius, a column of it ({len(col.reached)} reached): {fmt(col_ms)}")
    dep_ms, dep = timed(lambda: dependencies(graph, endpoint.id), a.runs)
    print(f"dependencies, an endpoint ({len(dep.reached)} reached): {fmt(dep_ms)}")
    nb_ms, _ = timed(lambda: neighbourhood(graph, hot.id, depth=2, limit=120), a.runs)
    print(f"neighbourhood depth 2, limit 120: {fmt(nb_ms)}")


if __name__ == "__main__":
    main()
