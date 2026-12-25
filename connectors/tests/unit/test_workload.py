import sqlite3
from pathlib import Path

import pytest

from dbchangelab_connectors.relational.sqlite import SQLiteAdapter
from dbchangelab_connectors.sdk.errors import ReadOnlyViolation
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy
from dbchangelab_connectors.sdk.workload import (
    check_explainable,
    fingerprint,
    merge_queries,
    mysql_plan,
    postgres_plan,
)


@pytest.mark.parametrize("dialect", ["postgres", "mysql", "sqlite"])
def test_fingerprints_remove_every_literal(dialect: str) -> None:
    a = fingerprint("SELECT * FROM t WHERE email = 'a@b.test' AND n IN (1, 2) -- x@y", dialect)
    b = fingerprint("select * from t where email = 'other' and n in (3)", dialect)
    assert a and b and a.fingerprint == b.fingerprint
    assert "a@b" not in a.text and "x@y" not in a.text and "1" not in a.text


def test_fingerprint_forms_and_exclusions() -> None:
    pg = fingerprint("SELECT a FROM t WHERE b = $1", "postgres")
    assert pg and pg.kind == "select" and pg.text == "SELECT a FROM t WHERE b = ?"
    my = fingerprint("SELECT `a` FROM `t` WHERE `b` IN (...)", "mysql")
    assert my and "?" in my.text
    for sql in ("CREATE ROLE x PASSWORD 'secret'", "SET a = 1", "SELECT 1; SELECT 2",
                "SELECT * FROM pg_catalog.pg_class", "SELECT pg_stat_reset()",
                "not sql ("):  # fmt: skip
        assert fingerprint(sql, "postgres") is None


def test_merge_adds_entries_with_the_same_shape() -> None:
    stats = {"calls": 2, "total_ms": 4.0, "mean_ms": 2.0, "p95_ms": 3.0}
    queries, skipped = merge_queries(
        [("SELECT a FROM t WHERE b = 1", stats), ("select a from t where b = 2", stats),
         ("BEGIN", stats)], "postgres",
    )  # fmt: skip
    assert skipped == 1 and len(queries) == 1
    assert (queries[0].calls, queries[0].total_ms, queries[0].p95_ms) == (4, 8.0, None)


def test_only_a_single_select_can_be_explained() -> None:
    assert check_explainable("SELECT 1;", "postgres") == "SELECT 1"
    for sql in ("DELETE FROM t", "SELECT 1; DROP TABLE t", "EXPLAIN ANALYZE SELECT 1"):
        with pytest.raises(ReadOnlyViolation):
            check_explainable(sql, "postgres")


def test_plan_parsing() -> None:
    pg = postgres_plan(
        [
            {
                "Plan": {
                    "Node Type": "Sort",
                    "Plans": [
                        {
                            "Node Type": "Seq Scan",
                            "Relation Name": "t",
                            "Plan Rows": 9,
                            "Filter": "x = 'v'",
                        }
                    ],
                }
            }
        ]
    )
    assert [n.depth for n in pg.nodes] == [0, 1] and not pg.analyzed
    assert any("Sequential scan of t" in w for w in pg.warnings)
    assert "'v'" not in pg.model_dump_json()
    my = mysql_plan('{"query_block": {"ordering_operation": {"using_filesort": true, "table":'
                    ' {"table_name": "t", "access_type": "ALL"}}}}')  # fmt: skip
    assert my.nodes[0].depth == 0 and len(my.warnings) == 2


def test_sqlite_workload_and_plan(tmp_path: Path) -> None:
    path = tmp_path / "w.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "create table t (id integer primary key, a int, b int);"
            "create index t_a on t(a); create index t_ab on t(a, b);"
        )
    adapter = SQLiteAdapter()
    context = AdapterContext(
        host_policy=HostPolicy(), filesystem_policy=FilesystemPolicy((str(tmp_path),))
    )
    with adapter.open(adapter.parse_config({"path": str(path)}, {}), context=context) as session:
        data = session.collect_workload()
        assert {i.name: i.columns for i in data.indexes} == {"t_a": ["a"], "t_ab": ["a", "b"]}
        assert data.queries == [] and data.limitations
        assert session.explain("SELECT * FROM t").warnings == ["Full table scan of t."]
