"""The lock, rewrite, algorithm and failure rules of ``app.changes.behaviour`` compared with
what real servers do with the same statements.

PostgreSQL is the test server. MySQL and MariaDB run when ``DBCL_TEST_MYSQL_URL`` and
``DBCL_TEST_MARIADB_URL`` are set (CI sets them; without them those cases are skipped,
not passed). SQLite is the interpreter's library.

PostgreSQL: each statement runs in a transaction that is rolled back; the strongest lock on
the table is read from ``pg_locks``, a rewrite shows as a new relfilenode, and a scan of the
table in the transaction's statistics. MySQL: the predicted ``ALGORITHM`` must be accepted
and a cheaper one refused; ``LOCK=NONE`` must be accepted exactly when writes are said to
continue.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from typing import Any

import psycopg
import pymysql
import pytest
from dbchangelab_analysis.migrations import MigrationOperation, parse_sql_script
from sqlalchemy.engine import make_url

from app.changes.analyzer import analyse
from app.changes.behaviour import Behaviour, Context, behaviour, parse_version, sqlite_rejects
from app.changes.types import parse_type
from tests.conftest import TEST_DB_URL

MYSQL_URL = os.environ.get("DBCL_TEST_MYSQL_URL")
MARIADB_URL = os.environ.get("DBCL_TEST_MARIADB_URL")
STRENGTH = [
    "AccessShareLock", "RowShareLock", "RowExclusiveLock", "ShareUpdateExclusiveLock",
    "ShareLock", "ShareRowExclusiveLock", "ExclusiveLock", "AccessExclusiveLock",
]  # fmt: skip


def one_op(sql: str) -> MigrationOperation:
    ops = parse_sql_script(sql).operations
    assert len(ops) == 1, ops
    return ops[0]


# -- PostgreSQL -----------------------------------------------------------------------------
PG_SETUP = """
DROP SCHEMA IF EXISTS change_rules CASCADE;
CREATE SCHEMA change_rules;
SET search_path = change_rules;
CREATE TABLE parent (id int PRIMARY KEY);
CREATE TABLE t (id int NOT NULL, ref int, name varchar(20), note text, amount numeric(10,2),
                code int NOT NULL DEFAULT 0);
CREATE INDEX t_note ON t (note);
ALTER TABLE t ADD CONSTRAINT t_code_check CHECK (code >= 0);
INSERT INTO parent SELECT g FROM generate_series(1, 100) g;
INSERT INTO t SELECT g, g, 'n' || g, 'x', 1.5, g FROM generate_series(1, 100) g;
"""

# (statement, current type of the changed column)
PG_CASES = [
    ("ALTER TABLE t ADD COLUMN c int", None),
    ("ALTER TABLE t ADD COLUMN c int NOT NULL DEFAULT 7", None),
    ("ALTER TABLE t ADD COLUMN c timestamptz DEFAULT now()", None),
    ("ALTER TABLE t ADD COLUMN c uuid DEFAULT gen_random_uuid()", None),
    ("ALTER TABLE t ADD COLUMN c bigserial", None),
    ("ALTER TABLE t ADD COLUMN c int GENERATED ALWAYS AS (id * 2) STORED", None),
    ("ALTER TABLE t DROP COLUMN note", None),
    ("ALTER TABLE t RENAME COLUMN note TO body", None),
    ("ALTER TABLE t ALTER COLUMN name TYPE varchar(40)", "character varying(20)"),
    ("ALTER TABLE t ALTER COLUMN name TYPE text", "character varying(20)"),
    ("ALTER TABLE t ALTER COLUMN name TYPE varchar(10)", "character varying(20)"),
    ("ALTER TABLE t ALTER COLUMN amount TYPE numeric(12,2)", "numeric(10,2)"),
    ("ALTER TABLE t ALTER COLUMN amount TYPE numeric(12,4)", "numeric(10,2)"),
    ("ALTER TABLE t ALTER COLUMN code TYPE bigint", "integer"),
    ("ALTER TABLE t ALTER COLUMN ref SET NOT NULL", "integer"),
    ("ALTER TABLE t ALTER COLUMN code DROP NOT NULL", "integer"),
    ("ALTER TABLE t ALTER COLUMN code SET DEFAULT 5", "integer"),
    ("CREATE INDEX t_ref ON t (ref)", None),
    ("ALTER TABLE t ADD CONSTRAINT u UNIQUE (name)", None),
    ("ALTER TABLE t ADD CONSTRAINT p PRIMARY KEY (id)", None),
    ("ALTER TABLE t ADD CONSTRAINT c CHECK (id > 0)", None),
    ("ALTER TABLE t ADD CONSTRAINT c CHECK (id > 0) NOT VALID", None),
    ("ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (ref) REFERENCES parent (id)", None),
    ("ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (ref) REFERENCES parent (id) NOT VALID", None),
    ("ALTER TABLE t DROP CONSTRAINT t_code_check", None),
    ("ALTER TABLE t RENAME TO t2", None),
    ("TRUNCATE t", None),
    ("UPDATE t SET code = 1", None),
]


@pytest.fixture(scope="module")
def pg(migrated_database: str) -> Iterator[psycopg.Connection[Any]]:
    url = make_url(TEST_DB_URL).set(drivername="postgresql")
    with psycopg.connect(url.render_as_string(hide_password=False), autocommit=True) as conn:
        conn.execute(PG_SETUP)
        yield conn
        conn.execute("DROP SCHEMA change_rules CASCADE")


def _scalar(conn: psycopg.Connection[Any], query: str, *args: Any) -> Any:
    row = conn.execute(query, args).fetchone()
    assert row is not None
    return row[0]


@pytest.mark.parametrize(("sql", "old_type"), PG_CASES, ids=[c[0] for c in PG_CASES])
def test_postgresql_locks_rewrites_and_scans(
    pg: psycopg.Connection[Any], sql: str, old_type: str | None
) -> None:
    version = parse_version(str(_scalar(pg, "SHOW server_version")))
    how = behaviour(one_op(sql), Context("postgresql", version, old_type=parse_type(old_type)))
    assert how is not None
    with pg.transaction(force_rollback=True):
        oid = _scalar(pg, "SELECT 't'::regclass::oid")
        filenode = _scalar(pg, "SELECT pg_relation_filenode(%s::oid)", oid)
        scans = "SELECT coalesce(pg_stat_get_xact_numscans(%s::oid), 0)"
        before = _scalar(pg, scans, oid)
        pg.execute(sql.encode())
        after = _scalar(pg, scans, oid)
        held = [
            r[0]
            for r in pg.execute(
                "SELECT mode FROM pg_locks WHERE pid = pg_backend_pid() AND relation = %s",
                (oid,),
            )
        ]
        rewritten = _scalar(pg, "SELECT pg_relation_filenode(%s::oid)", oid) != filenode
    strongest = max(held, key=STRENGTH.index)
    observed = "".join(w.capitalize() for w in str(how.lock).split()) + "Lock"
    assert strongest == observed, f"{sql}: said {how.lock}, held {held}"
    if how.work == "rewrite":
        assert rewritten, f"{sql}: said the table is rewritten"
    elif sql != "TRUNCATE t":  # truncation swaps the file without reading rows
        assert not rewritten, f"{sql}: the table was rewritten"
    if how.work in ("scan", "index_build"):
        assert after > before, f"{sql}: said the table is read"
    elif how.work == "metadata" and sql != "TRUNCATE t":
        assert after == before, f"{sql}: the table was read"


def test_postgresql_refusals(pg: psycopg.Connection[Any]) -> None:
    for sql in (
        "ALTER TABLE t ADD COLUMN c int NOT NULL",  # rows exist
        "CREATE INDEX CONCURRENTLY i ON t (ref)",  # inside a transaction
    ):
        with pytest.raises(psycopg.Error), pg.transaction(force_rollback=True):
            pg.execute(sql.encode())


# -- MySQL ----------------------------------------------------------------------------------
MYSQL_SETUP = [
    "DROP TABLE IF EXISTS t, parent",
    "CREATE TABLE parent (id int PRIMARY KEY)",
    "CREATE TABLE t (id int NOT NULL, ref int, name varchar(20), note varchar(100), "
    "code int NOT NULL DEFAULT 0, short varchar(40), parent int, KEY t_note (note), "
    "CONSTRAINT t_short_parent FOREIGN KEY (parent) REFERENCES parent (id)) "
    "DEFAULT CHARSET=utf8mb4",
    "INSERT INTO parent VALUES (1), (2)",
    "INSERT INTO t VALUES (1, 1, 'a', 'x', 1, 's', 1), (2, 2, 'b', 'y', 2, 's', 2)",
]
MYSQL_CASES = [
    ("ALTER TABLE t ADD COLUMN c int", None, None),
    ("ALTER TABLE t ADD COLUMN c int NOT NULL DEFAULT 7", None, None),
    ("ALTER TABLE t ADD COLUMN c int GENERATED ALWAYS AS (id * 2) STORED", None, None),
    ("ALTER TABLE t DROP COLUMN ref", None, None),
    ("ALTER TABLE t RENAME COLUMN note TO body", None, None),
    ("ALTER TABLE t ALTER COLUMN code SET DEFAULT 5", "int", False),
    ("ALTER TABLE t MODIFY name varchar(40)", "varchar(20)", True),
    ("ALTER TABLE t MODIFY name varchar(100)", "varchar(20)", True),
    ("ALTER TABLE t MODIFY name varchar(10)", "varchar(20)", True),
    ("ALTER TABLE t MODIFY code bigint NOT NULL DEFAULT 0", "int", False),
    ("ALTER TABLE t MODIFY ref int NOT NULL", "int", True),
    ("ALTER TABLE t ADD INDEX t_ref (ref)", None, None),
    ("ALTER TABLE t DROP INDEX t_note", None, None),
    ("ALTER TABLE t ADD UNIQUE KEY u (name)", None, None),
    ("ALTER TABLE t ADD PRIMARY KEY (id)", None, None),
    ("ALTER TABLE t ADD CONSTRAINT c CHECK (id > 0)", None, None),
    ("ALTER TABLE t ADD CONSTRAINT f FOREIGN KEY (ref) REFERENCES parent (id)", None, None),
]


# Cases where MariaDB has a rule of its own.
MARIADB_CASES = [
    *MYSQL_CASES,
    ("ALTER TABLE t ADD COLUMN c varchar(36) DEFAULT uuid()", None, None),
    ("ALTER TABLE t ADD COLUMN c int UNIQUE", None, None),
    ("ALTER TABLE t ADD COLUMN c int AUTO_INCREMENT PRIMARY KEY", None, None),
    ("ALTER TABLE t MODIFY short varchar(100)", "varchar(40)", True),
    ("ALTER TABLE t MODIFY short varchar(60)", "varchar(40)", True),
    ("ALTER TABLE t MODIFY note varchar(200)", "varchar(100)", True),
    ("ALTER TABLE t MODIFY ref int(11)", "int(11)", True),
    ("ALTER TABLE t DROP FOREIGN KEY t_short_parent", None, None),
    ("ALTER TABLE t ENGINE=InnoDB", None, None),
]


def test_mariadb_keyed_column_is_not_dropped_instantly(
    mariadb: pymysql.connections.Connection[Any],
) -> None:
    how = behaviour(one_op("ALTER TABLE t DROP COLUMN note"), Context("mariadb", ()))
    assert how is not None and "NOCOPY" in (how.note or "")
    assert not _accepts(mariadb, "ALTER TABLE t DROP COLUMN note, ALGORITHM=INSTANT")
    assert _accepts(mariadb, "ALTER TABLE t DROP COLUMN note, ALGORITHM=NOCOPY")


def test_mariadb_fills_a_required_column(mariadb: pymysql.connections.Connection[Any]) -> None:
    _rebuild(mariadb)
    with mariadb.cursor() as cur:
        cur.execute("ALTER TABLE t ADD COLUMN c int NOT NULL")
        cur.execute("SELECT DISTINCT c FROM t")
        assert cur.fetchall() == ((0,),)


@pytest.fixture
def mysql() -> Iterator[pymysql.connections.Connection[Any]]:
    yield from _connect(MYSQL_URL, "DBCL_TEST_MYSQL_URL")


@pytest.fixture
def mariadb() -> Iterator[pymysql.connections.Connection[Any]]:
    yield from _connect(MARIADB_URL, "DBCL_TEST_MARIADB_URL")


def _connect(address: str | None, setting: str) -> Iterator[pymysql.connections.Connection[Any]]:
    if not address:
        pytest.skip(f"{setting} is not set")
    url = make_url(address)
    conn = pymysql.connect(
        host=url.host, port=url.port or 3306, user=url.username, password=url.password or "",
        database=url.database, autocommit=True,
    )  # fmt: skip
    yield conn
    conn.close()


def _rebuild(conn: pymysql.connections.Connection[Any]) -> None:
    with conn.cursor() as cur:
        for statement in MYSQL_SETUP:
            cur.execute(statement)


def _accepts(conn: pymysql.connections.Connection[Any], sql: str) -> bool:
    _rebuild(conn)
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
    except pymysql.err.OperationalError as exc:
        # 1845/1846: ALGORITHM or LOCK not supported for this operation
        assert exc.args[0] in (1845, 1846), exc
        return False
    except pymysql.err.NotSupportedError as exc:
        assert exc.args[0] in (1845, 1846), exc
        return False
    return True


@pytest.mark.parametrize(
    ("sql", "old_type", "nullable"), MYSQL_CASES, ids=[c[0] for c in MYSQL_CASES]
)
def test_mysql_algorithms_and_concurrent_writes(
    mysql: pymysql.connections.Connection[Any],
    sql: str,
    old_type: str | None,
    nullable: bool | None,
) -> None:
    _check_online_ddl(mysql, "mysql", sql, old_type, nullable)


@pytest.mark.parametrize(
    ("sql", "old_type", "nullable"), MARIADB_CASES, ids=[c[0] for c in MARIADB_CASES]
)
def test_mariadb_algorithms_and_concurrent_writes(
    mariadb: pymysql.connections.Connection[Any],
    sql: str,
    old_type: str | None,
    nullable: bool | None,
) -> None:
    _check_online_ddl(mariadb, "mariadb", sql, old_type, nullable)


def _check_online_ddl(
    mysql: pymysql.connections.Connection[Any],
    engine: str,
    sql: str,
    old_type: str | None,
    nullable: bool | None,
) -> None:
    with mysql.cursor() as cur:
        cur.execute("SELECT version()")
        version = parse_version(str((cur.fetchone() or ("",))[0]))
    how: Behaviour | None = behaviour(
        one_op(sql),
        Context(engine, version, old_type=parse_type(old_type), old_nullable=nullable),
    )
    assert how is not None and how.algorithm
    assert _accepts(mysql, f"{sql}, ALGORITHM={how.algorithm}"), f"{sql}: {how}"
    order = ["INSTANT", *(["NOCOPY"] if engine == "mariadb" else []), "INPLACE", "COPY"]
    cheaper = dict(zip(order[1:], order, strict=False)).get(how.algorithm)
    # MySQL accepts some metadata-only changes under INSTANT that it also does in place;
    # what matters is that nothing claimed INPLACE or COPY could have been instant.
    if cheaper:
        assert not _accepts(mysql, f"{sql}, ALGORITHM={cheaper}"), f"{sql}: {cheaper} works too"
    if how.algorithm != "INSTANT":  # MySQL takes no LOCK clause with INSTANT
        allows_writes = _accepts(mysql, f"{sql}, ALGORITHM={how.algorithm}, LOCK=NONE")
        assert allows_writes is not how.blocks_writes, f"{sql}: {how}"


# -- SQLite ---------------------------------------------------------------------------------
SQLITE_CASES = [
    "ALTER TABLE t ADD COLUMN c int",
    "ALTER TABLE t ADD COLUMN c int NOT NULL",
    "ALTER TABLE t ADD COLUMN c int NOT NULL DEFAULT 1",
    "ALTER TABLE t ADD COLUMN c int UNIQUE",
    "ALTER TABLE t ADD COLUMN c int GENERATED ALWAYS AS (id) STORED",
    "ALTER TABLE t DROP COLUMN note",
    "ALTER TABLE t RENAME COLUMN note TO body",
    "ALTER TABLE t ALTER COLUMN note TYPE int",
    "ALTER TABLE t ALTER COLUMN note SET NOT NULL",
    "ALTER TABLE t ADD CONSTRAINT c CHECK (id > 0)",
    "ALTER TABLE t DROP CONSTRAINT c",
    "TRUNCATE TABLE t",
    "CREATE INDEX CONCURRENTLY i ON t (note)",
    "CREATE INDEX i ON t (note)",
    "ALTER TABLE t ALTER COLUMN note DROP NOT NULL",
    "ALTER TABLE t RENAME TO u",
]


@pytest.mark.parametrize("sql", SQLITE_CASES)
def test_sqlite_refusals(sql: str) -> None:
    db = sqlite3.connect(":memory:")
    constraint = ", CONSTRAINT c CHECK (id > 0)" if "DROP CONSTRAINT" in sql else ""
    db.execute(f"CREATE TABLE t (id int PRIMARY KEY, note text{constraint})")
    db.execute("INSERT INTO t VALUES (1, 'a')")
    try:
        db.execute(sql)
        refused = False
    except sqlite3.Error:
        refused = True
    finally:
        db.close()
    version = parse_version(sqlite3.sqlite_version)
    assert refused is (sqlite_rejects(one_op(sql), version) is not None), sql


def test_an_algorithm_mariadb_cannot_use_is_reported() -> None:
    def codes(engine: str, algorithm: str) -> list[str]:
        ops = parse_sql_script(f"ALTER TABLE t ADD INDEX i (ref), ALGORITHM={algorithm}").operations
        return [f.code for f in analyse(ops, engine, (11, 4), None)[1]]

    assert "algorithm_not_available" in codes("mariadb", "INSTANT")
    assert "algorithm_not_available" not in codes("mariadb", "NOCOPY")
