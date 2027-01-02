import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import pytest

from dbchangelab_connectors.relational.mysql_experiment import check_grants
from dbchangelab_connectors.relational.sqlite import SQLiteAdapter
from dbchangelab_connectors.sdk.experiment import (
    ExperimentCancelled,
    ExperimentRefused,
    ExperimentSpec,
    QueryMeasure,
    check_statement,
    compare_query,
    overall,
    split_statements,
    validate,
)
from dbchangelab_connectors.sdk.policy import AdapterContext, FilesystemPolicy, HostPolicy


def spec(change: str, *queries: str) -> ExperimentSpec:
    return ExperimentSpec(change=change, queries=list(queries) or ["SELECT 1"], iterations=5)


@pytest.mark.parametrize(
    "change",
    [
        "DROP DATABASE other",
        "CREATE ROLE intruder",
        "ALTER SYSTEM SET work_mem = '1GB'",
        "COPY t TO PROGRAM 'sh'",
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS 'select 1'",
        "SET ROLE postgres",
        "GRANT ALL ON t TO public",
        "UPDATE t SET a = pg_read_file('/etc/passwd')",
        "DELETE FROM other_db.public.t",
        "DROP TABLE pg_catalog.pg_class",
        "ATTACH DATABASE '/tmp/x' AS x",
        "VACUUM INTO '/tmp/x'",
        "CREATE INDEX i ON t(a); DROP SCHEMA public CASCADE",
        "DO $$ BEGIN END $$",
        "",
        "-- only a comment",
    ],
)
def test_dangerous_statements_are_refused(change: str) -> None:
    with pytest.raises((ExperimentRefused, ValueError)):
        validate(spec(change), "postgres")


@pytest.mark.parametrize(
    "query", ["DELETE FROM t", "SELECT pg_sleep(60)", "SELECT 1; SELECT 2", "SELECT dblink('a')"]
)
def test_workload_queries_must_be_harmless_selects(query: str) -> None:
    with pytest.raises(ExperimentRefused):
        validate(spec("DROP INDEX i", query), "postgres")


def test_statements_keep_their_text() -> None:
    sql = "CREATE INDEX i ON t (a);\nUPDATE t SET b = 'x;y' WHERE a = 1; -- done"
    statements = split_statements(sql, "postgres")
    assert statements == ["CREATE INDEX i ON t (a)", "UPDATE t SET b = 'x;y' WHERE a = 1"]
    assert validate(spec("ALTER TABLE t ADD COLUMN c int"), "postgres")


def _database(path: Path) -> None:
    with sqlite3.connect(path) as conn:
        conn.executescript(
            "create table t (id integer primary key, a int, note text);create index t_a on t(a);"
        )
        conn.executemany("insert into t(a, note) values (?, 'x')", [(i,) for i in range(50000)])


def _run(path: Path, work: ExperimentSpec, monitor=lambda stage, fraction: None):  # type: ignore[no-untyped-def]
    adapter = SQLiteAdapter()
    context = AdapterContext(
        host_policy=HostPolicy(), filesystem_policy=FilesystemPolicy((str(path.parent),))
    )
    return adapter.run_experiment(
        adapter.parse_config({"path": str(path)}, {}), context, work, monitor,
        sandbox_name="dbcl_exp_" + "0" * 32, leftovers=[], max_bytes=10**8,
    )[0]  # fmt: skip


def _leftover_directories() -> set[Path]:
    return set(Path(tempfile.gettempdir()).glob("dbcl-experiment-*"))


def test_sqlite_experiment_runs_on_a_copy(tmp_path: Path) -> None:
    path = tmp_path / "shop.db"
    _database(path)
    before = path.read_bytes()
    already = _leftover_directories()
    result = _run(path, spec("DROP INDEX t_a", "SELECT id FROM t WHERE a = 7"))
    assert result.cleaned and _leftover_directories() == already
    assert path.read_bytes() == before  # the source is untouched
    query = result.queries[0]
    assert query.after and query.before.runs == query.after.runs == 5
    # How much slower depends on the machine; the plan change does not.
    assert not query.before.plan.warnings  # type: ignore[union-attr]
    assert any("Full table scan" in w for w in query.after.plan.warnings)  # type: ignore[union-attr]

    broke = _run(path, spec("ALTER TABLE t DROP COLUMN note", "SELECT note FROM t WHERE id = 1"))
    assert broke.outcome == "queries_broke" and broke.cleaned

    failed = _run(path, spec("DROP INDEX missing", "SELECT 1"))
    assert failed.outcome == "change_failed" and failed.queries[0].outcome == "not_measured"


@pytest.mark.parametrize(
    ("before", "after", "outcome"),
    [(2.0, 4.0, "slower"), (4.0, 2.0, "faster"), (0.1, 0.5, "similar"), (10.0, 14.0, "similar")],
)
def test_comparison_needs_both_a_ratio_and_a_difference(
    before: float, after: float, outcome: str
) -> None:
    compared = compare_query(
        "q", QueryMeasure(p50_ms=before, rows=1), QueryMeasure(p50_ms=after, rows=1)
    )
    assert compared.outcome == outcome and overall([], [compared]) == (
        "no_difference_observed" if outcome == "similar" else outcome
    )


def test_cancel_still_removes_the_copy(tmp_path: Path) -> None:
    path = tmp_path / "shop.db"
    _database(path)
    already = _leftover_directories()

    def cancel(stage: str, fraction: float) -> None:
        if stage == "Measuring":
            raise ExperimentCancelled("cancelled")

    with pytest.raises(ExperimentCancelled):
        _run(path, spec("DROP INDEX t_a"), cancel)
    assert _leftover_directories() == already


def test_drop_falls_back_when_force_is_refused() -> None:
    """PostgreSQL 13 refuses FORCE while an autovacuum worker is inside the copy."""
    from psycopg import errors

    from dbchangelab_connectors.relational.postgresql_experiment import _drop

    statements: list[str] = []

    class Admin:
        def execute(self, statement: Any) -> None:
            statements.append(statement.as_string(None))
            if "FORCE" in statements[-1]:
                raise errors.InsufficientPrivilege("must be a member of pg_signal_backend")

    name = "dbcl_exp_" + "a" * 32
    assert _drop(Admin(), name)
    assert statements == [
        f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)',
        f'DROP DATABASE IF EXISTS "{name}"',
    ]


MYSQL_ACCOUNT = [
    "GRANT USAGE ON *.* TO `exp`@`%`",
    "GRANT SELECT, SHOW VIEW ON `shop`.* TO `exp`@`%`",
    "GRANT ALL PRIVILEGES ON `dbcl\\_exp\\_%`.* TO `exp`@`%`",
]


def test_mysql_account_that_can_only_change_copies() -> None:
    check_grants(MYSQL_ACCOUNT)
    check_grants([*MYSQL_ACCOUNT, "REVOKE SELECT ON `mysql`.* FROM `exp`@`%`"])


@pytest.mark.parametrize(
    "line",
    [
        "GRANT ALL PRIVILEGES ON *.* TO `exp`@`%`",
        "GRANT INSERT (`a`), SELECT (`a`, `b`) ON `shop`.`t` TO `exp`@`%`",
        "GRANT ALL PRIVILEGES ON `shop`.* TO `exp`@`%`",
        "GRANT ALL PRIVILEGES ON `dbcl%`.* TO `exp`@`%`",
        "GRANT SELECT ON `shop`.* TO `exp`@`%` WITH GRANT OPTION",
        "GRANT FILE ON *.* TO `exp`@`%`",
        "GRANT EXECUTE ON `shop`.* TO `exp`@`%`",
        "GRANT SYSTEM_VARIABLES_ADMIN ON *.* TO `exp`@`%`",
        "GRANT PROXY ON ``@`` TO `exp`@`%`",
        "GRANT `writer`@`%` TO `exp`@`%`",
    ],
)
def test_mysql_account_that_could_change_more_is_refused(line: str) -> None:
    with pytest.raises(ExperimentRefused):
        check_grants([*MYSQL_ACCOUNT, line])


def test_mysql_account_without_rights_on_copies_is_refused() -> None:
    with pytest.raises(ExperimentRefused, match="cannot create"):
        check_grants(MYSQL_ACCOUNT[:2])


@pytest.mark.parametrize(
    "statement",
    ["ALTER TABLE shop.orders ADD c INT", "DROP TABLE t /*! , u */", "DROP TABLE t /*M! , u */",
     "CREATE DATABASE other",
     "GRANT ALL ON *.* TO x", "SET GLOBAL read_only = 0", "UPDATE t SET a = LOAD_FILE('/x')"],
)  # fmt: skip
def test_mysql_statements_that_leave_the_copy_are_refused(statement: str) -> None:
    with pytest.raises(ExperimentRefused):
        check_statement(statement, "mysql")


def test_made_up_rows_are_added_to_the_copy_only(tmp_path: Path) -> None:
    path = tmp_path / "shop.db"
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE customers (id INTEGER PRIMARY KEY, email VARCHAR(8) NOT NULL UNIQUE);"
        "INSERT INTO customers VALUES (1, 'a'), (2, 'b');"
        "CREATE TABLE orders (id INTEGER PRIMARY KEY, who INT NOT NULL REFERENCES customers(id),"
        " total NUMERIC NOT NULL, state TEXT NOT NULL DEFAULT 'new', made DATE NOT NULL,"
        " code CHAR(6) NOT NULL UNIQUE);"
    )
    db.commit()
    db.close()
    adapter = SQLiteAdapter()
    context = AdapterContext(
        host_policy=HostPolicy(()), filesystem_policy=FilesystemPolicy((str(tmp_path),))
    )
    config = adapter.parse_config({"path": str(path)}, {})

    def experiment(*generate: dict[str, Any]) -> Any:
        asked = ExperimentSpec(
            change="DELETE FROM orders WHERE id < 0",
            queries=["SELECT * FROM orders", "SELECT * FROM customers"],
            iterations=5,
            generate=list(generate),  # type: ignore[arg-type]
        )
        return adapter.run_experiment(
            config, context, asked, lambda *_: None,
            sandbox_name="dbcl_exp_" + "0" * 32, leftovers=[], max_bytes=10**9,
        )[0]  # fmt: skip

    result = experiment({"table": "customers", "rows": 50}, {"table": "orders", "rows": 2500})
    assert [q.before.rows for q in result.queries] == [2500, 52], result
    assert "made-up rows" in " ".join(result.notes)
    with sqlite3.connect(path) as after:
        assert after.execute("SELECT count(*) FROM orders").fetchone() == (0,)
    with pytest.raises(ExperimentRefused, match="no such table"):
        experiment({"table": "nowhere", "rows": 1})
    with pytest.raises(ValueError, match="at most"):
        experiment({"table": "orders", "rows": 900_000}, {"table": "orders", "rows": 900_000})
