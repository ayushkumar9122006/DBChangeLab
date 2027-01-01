"""Conformance targets: real database instances and engine-specific probes.

Credentials here are synthetic and belong to the disposable containers defined in
tests/containers/compose.yml (bound to 127.0.0.1).
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import duckdb

from dbchangelab_connectors.sdk.adapter import Session

HOST = os.environ.get("DBCL_CONFORMANCE_HOST", "localhost")
CERTS = Path(
    os.environ.get("DBCL_CONFORMANCE_CERTS", Path(__file__).parent.parent / "containers" / ".certs")
)
RO_PASSWORD = "ro-test-password"  # gitleaks:allow
ADMIN_PASSWORD = "admin-test-password"  # gitleaks:allow
SEEDED_ROWS = 25


COMPOSE = Path(__file__).parents[1] / "containers/compose.yml"


def ca(name: str = "ca.pem") -> str | None:
    path = CERTS / name
    return path.read_text() if path.exists() else None


@dataclass
class Target:
    id: str
    adapter_id: str
    version_prefix: str
    ro: tuple[dict[str, Any], dict[str, str]]
    admin: tuple[dict[str, Any], dict[str, str]]
    tls: dict[str, Any] | None  # public-config overrides that enable verified TLS
    port: int | None
    ro_can_write: bool | None = False
    admin_can_write: bool | None = True  # None: the engine does not tell
    # Engine-specific operations, set below.
    count_seeded: Callable[[Session], int] = field(default=lambda s: 0)
    guarded_write: Callable[[Session], Any] = field(default=lambda s: None)
    raw_write: Callable[[Session], Any] = field(default=lambda s: None)
    # Raw write as the ADMIN account must still be refused (server-enforced read-only)?
    server_read_only_for_admin: bool = True
    slow_operation: Callable[[Session], Any] | None = None
    setup: Callable[[], None] | None = None


# --- PostgreSQL -------------------------------------------------------------------------
def _pg(version: int) -> Target:
    port = 55400 + version
    base = {
        "host": HOST,
        "port": port,
        "database": "conformance",
        "sslmode": "require",
        "statement_timeout_s": 1,
    }
    return Target(
        id=f"postgresql-{version}",
        adapter_id="postgresql",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "postgres"}, {"password": ADMIN_PASSWORD}),
        tls={"sslmode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.query("select count(*) from app.customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from app.customers"),
        raw_write=lambda s: s._run_read("delete from app.customers", None, 1),
        slow_operation=lambda s: s.query("select pg_sleep(5)"),
    )


# --- MySQL ------------------------------------------------------------------------------
def _mysql(tag: str, version: str, port: int) -> Target:
    base = {
        "host": HOST,
        "port": port,
        "database": "conformance",
        "ssl_mode": "required",
        "statement_timeout_s": 1,
    }
    heavy = (
        "select sum(a.id*b.id+c.id*d.id+e.id*f.id) from customers a, customers b, "
        "customers c, customers d, customers e, customers f"
    )
    return Target(
        id=f"mysql-{version}",
        adapter_id="mysql",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "root"}, {"password": ADMIN_PASSWORD}),
        tls={"ssl_mode": "verify_identity", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read("create table t_conformance (id int)", None, 1),
        slow_operation=lambda s: s.query(heavy),
    )


def _mariadb(tag: str, version: str, port: int) -> Target:
    mysql = _mysql(tag, version, port)
    return replace(mysql, id=f"mariadb-{version}", adapter_id="mariadb")


def _tidb() -> Target:
    def setup() -> None:
        import pymysql

        conn = pymysql.connect(host=HOST, port=34085, user="root", autocommit=True)
        with conn, conn.cursor() as cur:
            for sql in (
                "SET GLOBAL tidb_enable_check_constraint = 1",
                "CREATE DATABASE IF NOT EXISTS conformance",
                "CREATE TABLE IF NOT EXISTS conformance.customers (id INT PRIMARY KEY, "
                "email VARCHAR(255) NOT NULL UNIQUE)",
                "REPLACE INTO conformance.customers VALUES "  # noqa: S608
                + ", ".join(f"({i}, 'user{i}@example.test')" for i in range(1, SEEDED_ROWS + 1)),
                f"CREATE USER IF NOT EXISTS dbcl_ro IDENTIFIED BY '{RO_PASSWORD}'",
                "GRANT SELECT ON conformance.* TO dbcl_ro",
                f"CREATE USER IF NOT EXISTS dbcl_admin IDENTIFIED BY '{ADMIN_PASSWORD}'",
                "GRANT ALL ON *.* TO dbcl_admin",
            ):
                cur.execute(sql)

    mysql = _mysql("tidb", "8.5", 34085)
    return replace(
        mysql,
        id="tidb-8.5",
        adapter_id="tidb",
        admin=({**mysql.admin[0], "username": "dbcl_admin"}, mysql.admin[1]),
        server_read_only_for_admin=False,
        setup=setup,
    )


def _pg_family(adapter_id: str, version: str, port: int, admin: tuple[str, str]) -> Target:
    pg = _pg(16)
    return replace(
        pg,
        id=f"{adapter_id}-{version}",
        adapter_id=adapter_id,
        version_prefix=f"{version}.",
        ro=({**pg.ro[0], "port": port}, pg.ro[1]),
        admin=({**pg.admin[0], "port": port, "username": admin[0]}, {"password": admin[1]}),
        port=port,
    )


# --- CockroachDB ------------------------------------------------------------------------
def _cockroach(version: str, port: int) -> Target:
    base = {
        "host": HOST,
        "port": port,
        "database": "conformance",
        "sslmode": "require",
        "statement_timeout_s": 1,
    }
    return Target(
        id=f"cockroachdb-{version}",
        adapter_id="cockroachdb",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "dbcl_admin"}, {"password": ADMIN_PASSWORD}),
        tls={"sslmode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read("delete from customers", None, 1),
        slow_operation=lambda s: s.query("select pg_sleep(5)"),
    )


# --- ClickHouse -------------------------------------------------------------------------
def _clickhouse(tag: str, port: int) -> Target:
    base = {
        "host": HOST,
        "port": port,
        "database": "conformance",
        "tls_mode": "require",
        "statement_timeout_s": 1,
    }
    insert = "insert into customers (id, email) values (99, 'x@example.test')"
    return Target(
        id=f"clickhouse-{tag}",
        adapter_id="clickhouse",
        version_prefix=f"{tag}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "default"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query(insert),
        raw_write=lambda s: s._run_read(insert, None, 1),
        slow_operation=lambda s: s.query("select sleep(3)"),
    )


# --- Elasticsearch and OpenSearch -------------------------------------------------------
def _search(adapter_id: str, tag: str, port: int, admin: tuple[str, str]) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "require", "operation_timeout_s": 1}
    document = {"email": "x@example.test"}
    return Target(
        id=f"{adapter_id}-{tag}",
        adapter_id=adapter_id,
        version_prefix=f"{tag}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": admin[0]}, {"password": admin[1]}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        # OpenSearch reports role names only, so it cannot say.
        ro_can_write=None if adapter_id == "opensearch" else False,
        count_seeded=lambda s: s.count("customers"),  # type: ignore[attr-defined]
        guarded_write=lambda s: s.search(  # type: ignore[attr-defined]
            "customers", {"query": {"script": {"script": "true"}}}
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "POST", "/customers/_doc", body=document
        ),
        server_read_only_for_admin=False,
        # Asks the server to wait for nodes that do not exist.
        slow_operation=lambda s: s._read(  # type: ignore[attr-defined]
            "/_cluster/health", {"wait_for_nodes": "5", "timeout": "30s"}
        ),
    )


# --- Memgraph ---------------------------------------------------------------------------
def memgraph_run(*statements: str) -> None:
    import neo4j

    url = f"bolt+ssc://{HOST}:37687"
    # Before the first user exists, any name is accepted.
    with (
        neo4j.GraphDatabase.driver(url, auth=("admin", ADMIN_PASSWORD)) as driver,
        driver.session() as session,
    ):
        for statement in statements:
            session.run(statement).consume()


def _memgraph() -> Target:
    base = {"host": HOST, "port": 37687, "tls_mode": "require", "operation_timeout_s": 2}

    def setup() -> None:
        memgraph_run(
            f"CREATE USER IF NOT EXISTS admin IDENTIFIED BY '{ADMIN_PASSWORD}'",
            f"CREATE USER IF NOT EXISTS dbcl_ro IDENTIFIED BY '{RO_PASSWORD}'",
            "MATCH (c:Customer) DETACH DELETE c",
            f"UNWIND range(1, {SEEDED_ROWS}) AS i "
            "CREATE (:Customer {email: 'user' + toString(i) + '@example.test'})",
        )

    return Target(
        id="memgraph-3.7",
        adapter_id="memgraph",
        version_prefix="3.7.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=37687,
        ro_can_write=True,  # roles need an Enterprise licence
        server_read_only_for_admin=False,
        count_seeded=lambda s: s.query(  # type: ignore[attr-defined]
            "MATCH (c:Customer) RETURN count(c)"
        ).rows[0][0],
        guarded_write=lambda s: s.query(  # type: ignore[attr-defined]
            "MATCH (c:Customer) DETACH DELETE c"
        ),
        slow_operation=lambda s: s.query(  # type: ignore[attr-defined]
            "UNWIND range(1, 100000000) AS x UNWIND range(1, 1000) AS y RETURN sum(x + y)"
        ),
        setup=setup,
    )


# --- Presto -----------------------------------------------------------------------------
def presto(*statements: str) -> None:
    from urllib.parse import urlsplit

    headers = {"X-Presto-User": "admin", "X-Presto-Catalog": "memory"}
    root = f"https://{HOST}:38444"
    for sql in statements:
        answer = http_admin(root + "/v1/statement", "POST", sql, headers)
        while "nextUri" in answer:
            parts = urlsplit(answer["nextUri"])
            path = f"{parts.path}?{parts.query}"
            answer = http_admin(root + path, "GET", headers=headers)
        if "error" in answer:
            raise RuntimeError(answer["error"]["message"])


def _presto() -> Target:
    base = {
        "host": HOST,
        "port": 38444,
        "catalog": "memory",
        "default_schema": "conformance",
        "tls_mode": "require",
        "operation_timeout_s": 2,
    }

    def setup() -> None:
        presto(
            "create schema if not exists memory.conformance",
            "drop table if exists memory.conformance.customers",
            "create table memory.conformance.customers as select n as id, "  # noqa: S608
            "'user' || cast(n as varchar) || '@example.test' as email "
            f"from unnest(sequence(1, {SEEDED_ROWS})) t(n)",
        )

    return Target(
        id="presto-0.295",
        adapter_id="presto",
        version_prefix="0.295",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=38444,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read("insert into customers values (99, 'x')", None, 1),
        slow_operation=lambda s: s.query(
            "select count(*) from tpch.sf100.lineitem a, tpch.sf100.lineitem b "
            "where a.comment < b.comment"
        ),
        setup=setup,
    )


# --- Apache Druid -----------------------------------------------------------------------
DRUID = f"http://{HOST}:38888"


def druid_sql(sql: str) -> list[list[Any]]:
    return http_admin(DRUID + "/druid/v2/sql", "POST", {"query": sql, "resultFormat": "array"})


def druid_load(datasource: str, rows: list[dict[str, Any]]) -> None:
    """Ingest the rows, replacing the datasource, and wait until they can be queried."""
    columns = [{"type": "long", "name": k} if isinstance(v, int) else k for k, v in rows[0].items()]
    schema = {
        "dataSource": datasource,
        "timestampSpec": {"column": "ts", "format": "iso", "missingValue": "2024-01-01T00:00:00Z"},
        "dimensionsSpec": {"dimensions": columns},
        "granularitySpec": {"segmentGranularity": "all", "rollup": False},
    }
    data = "\n".join(json.dumps(r) for r in rows)
    source = {"type": "inline", "data": data}
    io = {"type": "index_parallel", "inputSource": source, "inputFormat": {"type": "json"}}
    spec = {"type": "index_parallel", "spec": {"dataSchema": schema, "ioConfig": io}}
    deadline = time.monotonic() + 180
    while True:  # the services come up one after another
        try:
            task = http_admin(DRUID + "/druid/indexer/v1/task", "POST", spec)["task"]
            break
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(3)
    status = "RUNNING"
    while status == "RUNNING" and time.monotonic() < deadline:
        time.sleep(2)
        found = http_admin(f"{DRUID}/druid/indexer/v1/task/{task}/status", "GET")
        status = found["status"]["status"]
    if status != "SUCCESS":
        raise RuntimeError(f"ingestion ended as {status}")
    while time.monotonic() < deadline:
        try:
            if druid_sql(f'select count(*) from "{datasource}"') == [[len(rows)]]:  # noqa: S608
                return
        except OSError:
            pass
        time.sleep(2)
    raise RuntimeError("the ingested rows did not become available")


def _druid_reader() -> None:
    security = DRUID + "/proxy/coordinator/druid-ext/basic-security"
    access = security + "/authorization/db/basic"

    def create(url: str, body: Any = None) -> None:
        try:
            http_admin(url, "POST", body)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:  # already there
                raise

    create(security + "/authentication/db/basic/users/dbcl_ro")
    create(security + "/authentication/db/basic/users/dbcl_ro/credentials",
           {"password": RO_PASSWORD})  # fmt: skip
    create(access + "/users/dbcl_ro")
    create(access + "/roles/reader")
    create(access + "/users/dbcl_ro/roles/reader")
    create(access + "/roles/reader/permissions",
           [{"resource": {"name": ".*", "type": kind}, "action": "READ"}
            for kind in ("DATASOURCE", "CONFIG", "STATE")])  # fmt: skip

    # The other services learn of a new account a little later.
    credentials = base64.b64encode(f"dbcl_ro:{RO_PASSWORD}".encode()).decode()
    request = urllib.request.Request(  # noqa: S310
        DRUID + "/druid/v2/sql",
        method="POST",
        data=json.dumps({"query": "select count(*) from customers"}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Basic {credentials}"},
    )
    deadline = time.monotonic() + 60
    while True:
        try:
            with urllib.request.urlopen(request, timeout=10):  # noqa: S310
                return
        except OSError:
            if time.monotonic() > deadline:
                raise
            time.sleep(1)


def _druid() -> Target:
    base = {"host": HOST, "port": 38888, "tls_mode": "disable", "operation_timeout_s": 2}

    def setup() -> None:
        druid_load(
            "customers",
            [{"id": n, "email": f"user{n}@example.test"} for n in range(1, SEEDED_ROWS + 1)],
        )
        _druid_reader()

    return Target(
        id="druid-34",
        adapter_id="druid",
        version_prefix="34.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca(), "port": 38088},
        port=38888,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read(
            "insert into x select * from customers partitioned by all", None, 1
        ),
        slow_operation=lambda s: s.query(
            "select count(distinct a0.id + a5.id) from customers a0 "  # noqa: S608
            + " ".join(f"inner join customers a{i} on 1 = 1" for i in range(1, 6))
        ),
        setup=setup,
    )


# --- Pinot ------------------------------------------------------------------------------
PINOT = f"https://{HOST}:39443"


def pinot_admin(
    path: str, method: str = "GET", body: Any = None, content_type: str = "application/json"
) -> Any:
    credentials = base64.b64encode(f"admin:{ADMIN_PASSWORD}".encode()).decode()
    data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310
        PINOT + path,
        method=method,
        data=data,
        headers={"Content-Type": content_type, "Authorization": f"Basic {credentials}"},
    )
    context = ssl.create_default_context(cadata=ca())
    with urllib.request.urlopen(request, context=context, timeout=60) as answer:  # noqa: S310
        return json.load(answer)


def pinot_table(name: str, columns: list[tuple[str, str]], inverted: list[str]) -> None:
    pinot_admin(
        "/schemas?override=true",
        "POST",
        {
            "schemaName": name,
            "dimensionFieldSpecs": [{"name": c, "dataType": t} for c, t in columns],
        },
    )
    if name not in pinot_admin("/tables")["tables"]:
        pinot_admin(
            "/tables",
            "POST",
            {
                "tableName": name,
                "tableType": "OFFLINE",
                "segmentsConfig": {"replication": "1"},
                "tableIndexConfig": {"invertedIndexColumns": inverted},
                "tenants": {},
                "metadata": {},
            },
        )


def pinot_load(name: str, rows: str) -> None:
    """Uploads CSV as one segment with Pinot's own tool, inside the container."""
    script = (
        "set -e; d=$(mktemp -d); mkdir $d/in; cat > $d/in/rows.csv; cd /opt/pinot; "
        "export JAVA_OPTS=-Xmx256M; u=http://localhost:9000; a=admin:admin-test-password; "
        f"curl -sf -u $a $u/schemas/{name} > $d/schema.json; "
        f"curl -sf -u $a $u/tables/{name} | sed 's/^{{\"OFFLINE\"://; s/}}$//' > $d/table.json; "
        "bin/pinot-admin.sh CreateSegment -dataDir $d/in -format CSV -outDir $d/out "
        "-tableConfigFile $d/table.json -schemaFile $d/schema.json >/dev/null; "
        "bin/pinot-admin.sh UploadSegment -controllerProtocol http -controllerHost localhost "
        f"-controllerPort 9000 -segmentDir $d/out -tableName {name} -tableType OFFLINE "
        "-user admin -password admin-test-password >/dev/null; rm -rf $d"
    )
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE), "exec", "-T", "pinot13", "sh", "-c", script],
        input=rows.encode(),
        check=True,
        capture_output=True,
    )


def _pinot() -> Target:
    # Longer than elsewhere: the first queries of a cold server take seconds.
    base = {"host": HOST, "port": 39443, "tls_mode": "require", "operation_timeout_s": 6}

    def count() -> int:
        table = pinot_admin("/sql", "POST", {"sql": "select count(*) from customers"})
        return int(table.get("resultTable", {}).get("rows", [[0]])[0][0])

    def setup() -> None:
        pinot_table("customers", [("id", "INT"), ("email", "STRING")], ["email"])
        if count() != SEEDED_ROWS:
            rows = "".join(f"{n},user{n}@example.test\n" for n in range(1, SEEDED_ROWS + 1))
            pinot_load("customers", "id,email\n" + rows)
        deadline = time.monotonic() + 60
        while count() != SEEDED_ROWS:
            if time.monotonic() > deadline:
                raise RuntimeError("Pinot does not show the loaded rows")
            time.sleep(1)

    return Target(
        id="pinot-1.3",
        adapter_id="pinot",
        version_prefix="1.3.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=39443,
        ro_can_write=None,
        admin_can_write=None,
        server_read_only_for_admin=False,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "DELETE", "/tables/nothing_here"
        ),
        # Pinot has no sleep: a join of the table with itself, five times over.
        slow_operation=lambda s: s._run_read(  # type: ignore[attr-defined]
            "SET useMultistageEngine=true; SET maxRowsInJoin=2000000000; "  # noqa: S608
            "select count(distinct a0.id + a5.id) from customers a0 "
            + " ".join(f"cross join customers a{i}" for i in range(1, 6)),
            None,
            10,
        ),
        setup=setup,
    )


# --- JanusGraph -------------------------------------------------------------------------
def janusgraph(script: str) -> Any:
    credentials = base64.b64encode(f"dbcl_ro:{RO_PASSWORD}".encode()).decode()
    request = urllib.request.Request(
        f"https://{HOST}:38182/",
        method="POST",
        data=json.dumps({"gremlin": script}).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Basic {credentials}"},
    )
    context = ssl.create_default_context(cadata=ca())
    with urllib.request.urlopen(request, context=context, timeout=60) as answer:  # noqa: S310
        return json.load(answer)["result"]["data"]


_JANUS_CUSTOMERS = f"""
m = graph.openManagement()
if (m.getVertexLabel('customer') == null) {{
  m.makeVertexLabel('customer').make()
  m.makePropertyKey('id').dataType(Integer.class).make()
  m.commit()
}} else {{ m.rollback() }}
g.V().hasLabel('customer').drop().iterate()
(1..{SEEDED_ROWS}).each {{ g.addV('customer').property('id', it).next() }}
g.tx().commit()
"""


def _janusgraph() -> Target:
    base = {"host": HOST, "port": 38182, "tls_mode": "require", "operation_timeout_s": 2}
    account = ({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD})

    return Target(
        id="janusgraph-1.1",
        adapter_id="janusgraph",
        version_prefix="1.1.",
        ro=account,
        admin=account,
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=38182,
        ro_can_write=True,
        server_read_only_for_admin=False,
        count_seeded=lambda s: s._script(  # type: ignore[attr-defined]
            "g.V().hasLabel('customer').count().next()"
        )[0],
        guarded_write=lambda s: s.query("g.V().drop()"),
        slow_operation=lambda s: s._script("Thread.sleep(20000)"),  # type: ignore[attr-defined]
        setup=lambda: janusgraph(_JANUS_CUSTOMERS) and None,
    )


# --- H2 ---------------------------------------------------------------------------------
def h2() -> Any:
    import psycopg

    return psycopg.connect(
        host=HOST,
        port=35435,
        dbname="conformance",
        user="admin",
        password=ADMIN_PASSWORD,  # the first account of a new database is its administrator
        sslmode="disable",
        autocommit=True,
    )


def _h2() -> Target:
    base = {
        "host": HOST,
        "port": 35435,
        "database": "conformance",
        "statement_timeout_s": 2,
    }

    def setup() -> None:
        with h2() as conn:
            for statement in (
                "create table if not exists customers (id int primary key, email varchar(64))",
                "delete from customers",
                f"create user if not exists dbcl_ro password '{RO_PASSWORD}'",
                "grant select on schema public to dbcl_ro",
            ):
                conn.execute(statement)
            for n in range(1, SEEDED_ROWS + 1):
                conn.execute(f"insert into customers values ({n}, 'user{n}@example.test')")  # noqa: S608

    return Target(
        id="h2-2.3",
        adapter_id="h2",
        version_prefix="2.3.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls=None,
        port=35435,
        ro_can_write=None,
        server_read_only_for_admin=False,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read(  # type: ignore[attr-defined]
            "delete from customers", None, 1
        ),
        slow_operation=lambda s: s.query(
            "select count(*) from system_range(1, 100000) a, system_range(1, 100000) b"
        ),
        setup=setup,
    )


# --- Aerospike --------------------------------------------------------------------------
def aerospike_command(command: str) -> str:
    done = subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(COMPOSE),
            "exec",
            "-T",
            "aerospike8",
            "asinfo",
            "-v",
            command,
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return done.stdout.strip()


def _aerospike() -> Target:
    base = {"host": HOST, "port": 33000, "operation_timeout_s": 2}

    def setup() -> None:
        import aerospike

        client = aerospike.client({"hosts": [(HOST, 33000)]}).connect()
        client.truncate("test", "customers", 0)
        for n in range(1, SEEDED_ROWS + 1):
            client.put(("test", "customers", n), {"id": n, "email": f"user{n}@example.test"})
        client.close()
        time.sleep(1)

    def count(session: Session) -> int:
        for entry in session._info("sets/test").split(";"):  # type: ignore[attr-defined]
            fields = dict(p.partition("=")[::2] for p in entry.split(":"))
            if fields.get("set") == "customers":
                return int(fields["objects"])
        return 0

    def slow(session: Session) -> None:
        # Nothing it is asked takes long, so the server is paused instead.
        command = ["docker", "compose", "-f", str(COMPOSE)]
        subprocess.run([*command, "pause", "aerospike8"], check=True, capture_output=True)
        try:
            session.ping()
        finally:
            subprocess.run([*command, "unpause", "aerospike8"], check=True, capture_output=True)

    return Target(
        id="aerospike-8.0",
        adapter_id="aerospike",
        version_prefix="8.0.",
        ro=(base, {}),
        admin=(base, {}),
        tls=None,
        port=33000,
        ro_can_write=True,
        server_read_only_for_admin=False,
        count_seeded=count,
        guarded_write=lambda s: s._info(  # type: ignore[attr-defined]
            "truncate:namespace=test;set=customers"
        ),
        slow_operation=slow,
        setup=setup,
    )


# --- Neo4j ------------------------------------------------------------------------------
def _neo4j(tag: str, port: int) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "require", "operation_timeout_s": 2}

    def setup() -> None:
        import neo4j

        with neo4j.GraphDatabase.driver(
            f"bolt://{HOST}:{port}", auth=("neo4j", ADMIN_PASSWORD)
        ) as driver:
            driver.execute_query(
                "CREATE USER dbcl_ro IF NOT EXISTS SET PASSWORD $p CHANGE NOT REQUIRED",
                p=RO_PASSWORD,
                database_="system",
            )
            driver.execute_query("MATCH (c:Customer) DETACH DELETE c")
            driver.execute_query(
                "UNWIND range(1, $n) AS i CREATE (:Customer {email: 'user' + i + '@example.test'})",
                n=SEEDED_ROWS,
            )

    return Target(
        id=f"neo4j-{tag}",
        adapter_id="neo4j",
        version_prefix=f"{tag}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "neo4j"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        ro_can_write=True,  # the Community edition has no roles
        count_seeded=lambda s: s.query(  # type: ignore[attr-defined]
            "MATCH (c:Customer) RETURN count(c)"
        ).rows[0][0],
        guarded_write=lambda s: s.query(  # type: ignore[attr-defined]
            "MATCH (c:Customer) DETACH DELETE c"
        ),
        raw_write=lambda s: s._run("CREATE (:Customer)"),  # type: ignore[attr-defined]
        slow_operation=lambda s: s.query(  # type: ignore[attr-defined]
            "UNWIND range(1, 100000000000) AS x RETURN sum(x)"
        ),
        setup=setup,
    )


# --- Cassandra and ScyllaDB -------------------------------------------------------------
def cql_admin(port: int, user: str = "dbcl_admin", password: str = ADMIN_PASSWORD) -> Any:
    from cassandra.auth import PlainTextAuthProvider
    from cassandra.cluster import Cluster
    from cassandra.policies import WhiteListRoundRobinPolicy

    return Cluster(
        [HOST],
        port=port,
        auth_provider=PlainTextAuthProvider(user, password),
        load_balancing_policy=WhiteListRoundRobinPolicy([HOST]),
        connect_timeout=20,
        control_connection_timeout=20,
    )


def _stalled(session: Session) -> Any:
    """Connect through a relay, then stop relaying: a server that went silent."""
    public = session.config.model_dump(exclude={"password"}, mode="json")
    stalled = threading.Event()
    listener = socket.create_server(("127.0.0.1", 0))
    upstream = (HOST, public["port"])

    def relay(source: socket.socket, sink: socket.socket) -> None:
        with contextlib.suppress(OSError):
            while data := source.recv(65536):
                if stalled.is_set():
                    continue
                sink.sendall(data)

    def accept() -> None:
        with contextlib.suppress(OSError):
            while True:
                client, _ = listener.accept()
                server = socket.create_connection(upstream)
                for pair in ((client, server), (server, client)):
                    threading.Thread(target=relay, args=pair, daemon=True).start()

    threading.Thread(target=accept, daemon=True).start()
    public.update(host="127.0.0.1", port=listener.getsockname()[1])
    config = session.adapter.parse_config(public, {"password": RO_PASSWORD})
    try:
        with session.adapter.open(config, context=session.context) as through:
            stalled.set()
            return through.ping()
    finally:
        listener.close()


def _cql(adapter_id: str, tag: str, port: int, tls_port: int | None = None) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "disable", "operation_timeout_s": 2}

    def setup() -> None:
        with cql_admin(port, "cassandra", "cassandra") as cluster:
            session = cluster.connect()
            session.default_timeout = 60
            for statement in (
                "CREATE KEYSPACE IF NOT EXISTS conformance WITH replication = "
                "{'class': 'NetworkTopologyStrategy', 'replication_factor': 1}",
                "CREATE TABLE IF NOT EXISTS conformance.customers (id int PRIMARY KEY, email text)",
                f"CREATE ROLE IF NOT EXISTS dbcl_admin WITH PASSWORD = '{ADMIN_PASSWORD}' "
                "AND LOGIN = true AND SUPERUSER = true",
                f"CREATE ROLE IF NOT EXISTS dbcl_ro WITH PASSWORD = '{RO_PASSWORD}' "
                "AND LOGIN = true",
                "GRANT SELECT ON KEYSPACE conformance TO dbcl_ro",
            ):
                session.execute(statement)
            if adapter_id == "scylladb":
                session.execute("GRANT SELECT ON system.versions TO dbcl_ro")
            for i in range(1, SEEDED_ROWS + 1):
                session.execute(
                    "INSERT INTO conformance.customers (id, email) VALUES (%s, %s)",
                    (i, f"user{i}@example.test"),
                )

    return Target(
        id=f"{adapter_id}-{tag}",
        adapter_id=adapter_id,
        version_prefix=f"{tag}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "dbcl_admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca(), "port": tls_port or port},
        port=port,
        count_seeded=lambda s: s.query(  # type: ignore[attr-defined]
            "SELECT count(*) FROM conformance.customers"
        ).rows[0][0],
        guarded_write=lambda s: s.query(  # type: ignore[attr-defined]
            "DELETE FROM conformance.customers WHERE id = 1"
        ),
        raw_write=lambda s: s._execute(  # type: ignore[attr-defined]
            "DELETE FROM conformance.customers WHERE id = 1"
        ),
        server_read_only_for_admin=False,
        slow_operation=_stalled,
        setup=setup,
    )


# --- MongoDB ----------------------------------------------------------------------------
def _mongo(version: int) -> Target:
    port = 27000 + version * 10
    base = {
        "host": HOST,
        "port": port,
        "database": "conformance",
        "tls": False,
        "operation_timeout_s": 2,
    }

    def slow(s: Session) -> Any:
        from pymongo import MongoClient

        admin = MongoClient(
            host=HOST, port=port, username="admin", password=ADMIN_PASSWORD, directConnection=True
        )
        admin.admin.command("configureFailPoint", "maxTimeAlwaysTimeOut", mode="alwaysOn")
        try:
            return s.find("customers", {})  # type: ignore[attr-defined]
        finally:
            admin.admin.command("configureFailPoint", "maxTimeAlwaysTimeOut", mode="off")
            admin.close()

    return Target(
        id=f"mongodb-{version}.0",
        adapter_id="mongodb",
        version_prefix=f"{version}.0.",
        ro=(
            {**base, "username": "dbcl_ro", "auth_source": "conformance"},
            {"password": RO_PASSWORD},
        ),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls": True, "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.aggregate(  # type: ignore[attr-defined]
            "customers", [{"$count": "n"}]
        ).rows[0][0]["n"],
        guarded_write=lambda s: s.aggregate(  # type: ignore[attr-defined]
            "customers", [{"$match": {}}, {"$out": "stolen"}]
        ),
        raw_write=lambda s: s._command(  # type: ignore[attr-defined]
            "delete", "customers", deletes=[{"q": {}, "limit": 0}]
        ),
        server_read_only_for_admin=False,
        slow_operation=slow,
    )


# --- Redis ------------------------------------------------------------------------------
def _redis(version: str, port: int, adapter_id: str = "redis") -> Target:
    base = {"host": HOST, "port": port, "tls": False}

    def setup() -> None:
        import redis

        client = redis.Redis(host=HOST, port=port, password=ADMIN_PASSWORD)
        client.delete("conformance:customers")
        client.sadd(
            "conformance:customers", *[f"user{i}@example.test" for i in range(1, SEEDED_ROWS + 1)]
        )
        client.close()

    def slow(s: Session) -> Any:
        import redis

        client = redis.Redis(host=HOST, port=port, password=ADMIN_PASSWORD)
        thread = threading.Thread(target=lambda: client.execute_command("DEBUG", "SLEEP", "4"))
        thread.start()
        time.sleep(0.3)
        try:
            return s.command("SCARD", "conformance:customers")  # type: ignore[attr-defined]
        finally:
            thread.join()
            client.close()

    return Target(
        id=f"{adapter_id}-{version}",
        adapter_id=adapter_id,
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro", "operation_timeout_s": 2}, {"password": RO_PASSWORD}),
        admin=(dict(base), {"password": ADMIN_PASSWORD}),
        tls={"tls": True, "port": port + 1, "ca_certificate": ca()},
        port=port,
        ro_can_write=None,  # the read-only ACL user may not read its own ACL rules
        count_seeded=lambda s: s.command(  # type: ignore[attr-defined]
            "SCARD", "conformance:customers"
        ),
        guarded_write=lambda s: s.command(  # type: ignore[attr-defined]
            "DEL", "conformance:customers"
        ),
        raw_write=lambda s: s._raw("DEL", "conformance:customers"),  # type: ignore[attr-defined]
        server_read_only_for_admin=False,
        slow_operation=slow,
        setup=setup,
    )


# --- CouchDB ----------------------------------------------------------------------------
def couch(method: str, path: str, body: Any = None) -> Any:
    """One request as the administrator."""
    import json
    import urllib.request

    request = urllib.request.Request(
        f"http://{HOST}:35984{path}",
        method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Basic "
            + base64.b64encode(f"admin:{ADMIN_PASSWORD}".encode()).decode(),
        },
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
        return json.load(response)


def http_admin(
    url: str, method: str, body: Any = None, headers: dict[str, str] | None = None
) -> Any:
    """One request as the administrator of a disposable container, whose CA is not checked."""
    import json
    import ssl
    import urllib.request

    basic = base64.b64encode(f"admin:{ADMIN_PASSWORD}".encode()).decode()
    data = body.encode() if isinstance(body, str) else json.dumps(body).encode()
    request = urllib.request.Request(  # noqa: S310
        url,
        method=method,
        data=None if body is None else data,
        headers={
            "Content-Type": "application/json", "Authorization": f"Basic {basic}", **(headers or {})
        },
    )  # fmt: skip
    context = ssl._create_unverified_context()  # noqa: S323
    with urllib.request.urlopen(request, timeout=30, context=context) as response:  # noqa: S310
        text = response.read().decode()
    return json.loads(text) if text.startswith(("{", "[")) else text


# --- Trino ------------------------------------------------------------------------------
def trino(*statements: str) -> None:
    from urllib.parse import urlsplit

    headers = {"X-Trino-User": "admin", "X-Trino-Catalog": "memory"}
    root = f"https://{HOST}:38443"
    for sql in statements:
        answer = http_admin(root + "/v1/statement", "POST", sql, headers)
        while "nextUri" in answer:
            path = urlsplit(answer["nextUri"]).path
            answer = http_admin(root + path, "GET", headers=headers)
        if "error" in answer:
            raise RuntimeError(answer["error"]["message"])


def _trino() -> Target:
    base = {
        "host": HOST,
        "port": 38443,
        "catalog": "memory",
        "default_schema": "conformance",
        "tls_mode": "require",
        "operation_timeout_s": 2,
    }

    def setup() -> None:
        trino(
            "create schema if not exists conformance",
            "drop table if exists conformance.customers",
            "create table conformance.customers as select n as id, "  # noqa: S608
            "'user' || cast(n as varchar) || '@example.test' as email "
            f"from unnest(sequence(1, {SEEDED_ROWS})) t(n)",
        )

    return Target(
        id="trino-476",
        adapter_id="trino",
        version_prefix="476",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=38443,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read("insert into customers values (99, 'x')", None, 1),
        slow_operation=lambda s: s.query(
            "select count(*) from tpch.sf100.lineitem a, tpch.sf100.lineitem b "
            "where a.comment < b.comment"
        ),
        setup=setup,
    )


# --- ArangoDB ---------------------------------------------------------------------------
def arango(method: str, path: str, body: Any = None) -> Any:
    basic = base64.b64encode(f"root:{ADMIN_PASSWORD}".encode()).decode()
    return http_admin(
        f"http://{HOST}:38529{path}", method, body, {"Authorization": f"Basic {basic}"}
    )


def _arangodb() -> Target:
    base = {
        "host": HOST,
        "port": 38529,
        "database": "conformance",
        "tls_mode": "disable",
        "operation_timeout_s": 2,
    }

    def setup() -> None:
        for path, body in (
            ("/_api/database", {"name": "conformance"}),
            ("/_api/user", {"user": "dbcl_ro", "passwd": RO_PASSWORD}),
            ("/_db/conformance/_api/collection", {"name": "customers"}),
        ):
            with contextlib.suppress(OSError):  # HTTP 409: exists
                arango("POST", path, body)
        for scope in ("conformance", "conformance/*"):
            arango("PUT", f"/_api/user/dbcl_ro/database/{scope}", {"grant": "ro"})
        arango("PUT", "/_db/conformance/_api/collection/customers/truncate")
        arango(
            "POST",
            "/_db/conformance/_api/document/customers",
            [{"email": f"user{i}@example.test"} for i in range(1, SEEDED_ROWS + 1)],
        )

    return Target(
        id="arangodb-3.11",
        adapter_id="arangodb",
        version_prefix="3.11.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "root"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "port": 38530, "ca_certificate": ca()},
        port=38529,
        count_seeded=lambda s: s.aql(  # type: ignore[attr-defined]
            "RETURN LENGTH(customers)"
        ).rows[0][0],
        guarded_write=lambda s: s.aql(  # type: ignore[attr-defined]
            "FOR c IN customers REMOVE c IN customers"
        ),
        raw_write=lambda s: s._aql(  # type: ignore[attr-defined]
            "INSERT {email: 'x'} INTO customers", None, 1
        ),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s.aql("RETURN SLEEP(20)"),  # type: ignore[attr-defined]
        setup=setup,
    )


# --- InfluxDB ---------------------------------------------------------------------------
def influx(method: str, path: str, body: Any = None) -> Any:
    return http_admin(
        f"https://{HOST}:38086{path}", method, body, {"Authorization": f"Token {ADMIN_PASSWORD}"}
    )


def influx_write(lines: str) -> None:
    influx("POST", "/api/v2/write?org=conformance&bucket=conformance&precision=s", lines)


def _influxdb() -> Target:
    public = {
        "host": HOST,
        "port": 38086,
        "organization": "conformance",
        "bucket": "conformance",
        "tls_mode": "require",
        "operation_timeout_s": 2,
    }
    ro_secrets = {"token": "created by setup"}

    def setup() -> None:
        bucket = influx("GET", "/api/v2/buckets?name=conformance")["buckets"][0]
        resource = {"type": "buckets", "id": bucket["id"], "orgID": bucket["orgID"]}
        created = influx(
            "POST",
            "/api/v2/authorizations",
            {"orgID": bucket["orgID"], "permissions": [{"action": "read", "resource": resource}]},
        )
        ro_secrets["token"] = created["token"]
        now = int(time.time()) // 3600 * 3600 - 86400
        influx_write(
            "\n".join(
                f'customers,id={i} email="user{i}@example.test" {now}'
                for i in range(1, SEEDED_ROWS + 1)
            )
        )

    return Target(
        id="influxdb-2.7",
        adapter_id="influxdb",
        version_prefix="2.7.",
        ro=(public, ro_secrets),
        admin=(public, {"token": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=38086,
        ro_can_write=None,  # a token without read:authorizations cannot see its own rights
        count_seeded=lambda s: len(
            s.flux(  # type: ignore[attr-defined]
                'from(bucket: "conformance") |> range(start: -30d) '
                '|> filter(fn: (r) => r._measurement == "customers") |> last()'
            ).rows
        ),
        guarded_write=lambda s: s.flux(  # type: ignore[attr-defined]
            'from(bucket: "conformance") |> range(start: -30d) |> to(bucket: "conformance")'
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "POST", "/api/v2/write?org=conformance&bucket=conformance", "customers,id=99 x=1"
        ),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s._flux(  # type: ignore[attr-defined]
            'import "generate"\ngenerate.from(count: 30000000, fn: (n) => n * n, '
            "start: 2021-01-01T00:00:00Z, stop: 2021-01-02T00:00:00Z) |> sum()"
        ),
        setup=setup,
    )


# --- QuestDB ----------------------------------------------------------------------------
def questdb_admin(port: int | None) -> Any:
    import psycopg

    return psycopg.connect(
        host=HOST,
        port=port,
        dbname="qdb",
        user="admin",
        password=ADMIN_PASSWORD,
        autocommit=True,
    )


def _questdb(version: str, port: int) -> Target:
    base = {"host": HOST, "port": port, "statement_timeout_s": 1}

    def setup() -> None:
        with questdb_admin(port) as conn:
            conn.execute("drop table if exists customers")
            conn.execute("create table customers (id int, email varchar)")
            conn.execute(
                "insert into customers select x::int, 'user' || x || '@example.test' "  # noqa: S608
                f"from long_sequence({SEEDED_ROWS})"
            )

    return Target(
        id=f"questdb-{version}",
        adapter_id="questdb",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls=None,  # the open-source edition has none for this protocol
        port=port,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("drop table customers"),
        raw_write=lambda s: s._run_read("drop table customers", None, 1),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s.query(
            "select count(*) from (select a.x * b.x as y from long_sequence(1000000) a "
            "cross join long_sequence(100000) b) t where y % 7 = 3"
        ),
        setup=setup,
    )


# --- VictoriaMetrics --------------------------------------------------------------------
def _victoriametrics(version: str, port: int) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "require", "operation_timeout_s": 2}
    account = ({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD})
    credentials = base64.b64encode(f"dbcl_ro:{RO_PASSWORD}".encode()).decode()

    def setup() -> None:
        # Imported again each time: an instant query only sees the last few minutes.
        series = "".join(f'customers{{id="{n}"}} 1\n' for n in range(1, SEEDED_ROWS + 1))
        series += '# TYPE orders_total counter\norders_total{region="eu"} 5\n'
        request = urllib.request.Request(
            f"https://{HOST}:{port}/api/v1/import/prometheus",
            method="POST",
            data=series.encode(),
            headers={"Authorization": f"Basic {credentials}"},
        )
        context = ssl.create_default_context(cadata=ca())
        with urllib.request.urlopen(request, context=context, timeout=10):  # noqa: S310
            pass
        query = urllib.request.Request(
            f"https://{HOST}:{port}/api/v1/query?query=count(customers)&nocache=1",
            headers={"Authorization": f"Basic {credentials}"},
        )
        deadline = time.monotonic() + 60
        while True:
            with urllib.request.urlopen(query, context=context, timeout=10) as answer:  # noqa: S310
                if json.load(answer)["data"]["result"]:
                    return
            if time.monotonic() > deadline:
                raise RuntimeError("VictoriaMetrics does not show the imported series")
            time.sleep(1)

    return Target(
        id=f"victoriametrics-{version}",
        adapter_id="victoriametrics",
        version_prefix=f"{version}.",
        ro=account,
        admin=account,
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: len(s.promql("customers").rows),  # type: ignore[attr-defined]
        guarded_write=lambda s: s._read(  # type: ignore[attr-defined]
            "/admin/tsdb/delete_series", {"match[]": "customers"}
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "POST", "/api/v1/admin/tsdb/delete_series?match[]=nothing_here"
        ),
        server_read_only_for_admin=False,
        ro_can_write=True,
        slow_operation=lambda s: s.promql(  # type: ignore[attr-defined]
            "max_over_time(quantile_over_time(0.5, rand()[2h:1s])[2h:1s])"
        ),
        setup=setup,
    )


# --- Prometheus -------------------------------------------------------------------------
def _prometheus(version: str, port: int, admin_port: int) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "require", "operation_timeout_s": 2}

    def setup() -> None:
        # The seeded series come from recording rules, evaluated every second.
        deadline = time.monotonic() + 60
        for each in (port, admin_port):
            url = f"https://{HOST}:{each}/api/v1/query?query=count(customers)%20and%20count(up)"
            while not http_admin(url, "GET")["data"]["result"]:
                if time.monotonic() > deadline:
                    raise RuntimeError("Prometheus did not evaluate its rules")
                time.sleep(0.5)

    return Target(
        id=f"prometheus-{version}",
        adapter_id="prometheus",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        # No rights per account: this server runs with its admin API enabled.
        admin=({**base, "port": admin_port, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: len(s.promql("customers").rows),  # type: ignore[attr-defined]
        guarded_write=lambda s: s._read(  # type: ignore[attr-defined]
            "/admin/tsdb/delete_series", {"match[]": "customers"}
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "POST", "/api/v1/admin/tsdb/delete_series?match[]=customers"
        ),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s.promql(  # type: ignore[attr-defined]
            "max_over_time(sum_over_time(vector(1)[8h:1s])[20h:1s])"
        ),
        setup=setup,
    )


# --- Solr -------------------------------------------------------------------------------
def solr(port: int | None, path: str, body: Any = None) -> Any:
    method = "GET" if body is None else "POST"
    return http_admin(f"https://{HOST}:{port}/solr{path}", method, body)


def _solr(version: str, port: int, *, cloud: bool) -> Target:
    base = {"host": HOST, "port": port, "tls_mode": "require", "operation_timeout_s": 2}

    def setup() -> None:
        if (
            cloud
            and "conformance" not in solr(port, "/admin/collections?action=LIST")["collections"]
        ):
            solr(
                port,
                "/admin/collections?action=CREATE&name=conformance&numShards=2&replicationFactor=1",
            )
        documents = [
            {"id": str(i), "email_s": f"user{i}@example.test"} for i in range(1, SEEDED_ROWS + 1)
        ]
        solr(port, "/conformance/update", {"delete": {"query": "*:*"}})
        solr(port, "/conformance/update?commit=true", documents)

    return Target(
        id=f"solr-{version}",
        adapter_id="solr",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "ca_certificate": ca()},
        port=port,
        count_seeded=lambda s: s.count("conformance"),  # type: ignore[attr-defined]
        guarded_write=lambda s: s.search(  # type: ignore[attr-defined]
            "conformance", {"qt": "/update", "stream.body": "<delete><query>*:*</query></delete>"}
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "POST", "/solr/conformance/update?commit=true", {"delete": {"query": "*:*"}}
        ),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s.search(  # type: ignore[attr-defined]
            "conformance", {"q": "{!func}sleep(5000,1)"}
        ),
        setup=setup,
    )


# --- Firebird ---------------------------------------------------------------------------
FIREBIRD_FILE = "/var/lib/firebird/data/conformance.fdb"


def firebird_admin(port: int | None) -> Any:
    import firebirdsql

    return firebirdsql.connect(
        host=HOST,
        port=port,
        database=FIREBIRD_FILE,
        user="SYSDBA",
        password=ADMIN_PASSWORD,
        charset="UTF8",
    )


def _firebird(version: str, port: int) -> Target:
    base = {"host": HOST, "port": port, "database": FIREBIRD_FILE, "statement_timeout_s": 1}

    def setup() -> None:
        conn = firebird_admin(port)
        cursor = conn.cursor()
        for sql in (
            f"create or alter user dbcl_ro password '{RO_PASSWORD}'",
            "recreate table customers "
            "(id integer not null primary key, email varchar(100) not null unique)",
            "grant select on customers to user dbcl_ro",
        ):
            cursor.execute(sql)
            conn.commit()
        for i in range(1, SEEDED_ROWS + 1):
            cursor.execute("insert into customers values (?, ?)", (i, f"user{i}@example.test"))
        conn.commit()
        conn.close()

    return Target(
        id=f"firebird-{version}",
        adapter_id="firebird",
        version_prefix=f"{version}.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "SYSDBA"}, {"password": ADMIN_PASSWORD}),
        tls=None,  # Firebird has its own wire encryption, checked in test_new_engine_guards
        port=port,
        count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
        guarded_write=lambda s: s.query("delete from customers"),
        raw_write=lambda s: s._run_read("delete from customers", None, 1),
        slow_operation=lambda s: s.query(
            "select count(*) from rdb$types a, rdb$types b, rdb$types c, rdb$types d"
        ),
        setup=setup,
    )


def _couchdb() -> Target:
    base = {
        "host": HOST,
        "port": 35984,
        "database": "conformance",
        "tls_mode": "disable",
        "operation_timeout_s": 2,
    }
    refuse = (
        "function(doc, old, user) { if (user.roles.indexOf('_admin') === -1) "
        "throw({forbidden: 'read only'}); }"
    )

    def setup() -> None:
        for db in ("_users", "conformance"):
            with contextlib.suppress(Exception):
                couch("PUT", f"/{db}")
        with contextlib.suppress(Exception):
            couch(
                "PUT",
                "/_users/org.couchdb.user:dbcl_ro",
                {"name": "dbcl_ro", "password": RO_PASSWORD, "roles": [], "type": "user"},
            )
        members = {"names": ["dbcl_ro"], "roles": []}
        couch("PUT", "/conformance/_security", {"admins": {"names": [], "roles": ["_admin"]},
                                                "members": members})  # fmt: skip
        docs: list[dict[str, Any]] = [
            {"_id": f"customer:{i:03}", "type": "customer", "email": f"user{i}@example.test"}
            for i in range(1, SEEDED_ROWS + 1)
        ]
        docs.append({"_id": "_design/guard", "validate_doc_update": refuse})
        couch("POST", "/conformance/_bulk_docs", {"docs": docs})

    return Target(
        id="couchdb-3.4",
        adapter_id="couchdb",
        version_prefix="3.4.",
        ro=({**base, "username": "dbcl_ro"}, {"password": RO_PASSWORD}),
        admin=({**base, "username": "admin"}, {"password": ADMIN_PASSWORD}),
        tls={"tls_mode": "verify-full", "port": 35985, "ca_certificate": ca()},
        port=35984,
        ro_can_write=None,  # a validation function refuses it, but is not evaluated
        count_seeded=lambda s: len(
            s.find({"type": "customer"}).rows  # type: ignore[attr-defined]
        ),
        guarded_write=lambda s: s._read(  # type: ignore[attr-defined]
            "/_bulk_docs", body={"docs": [{"_id": "x"}]}
        ),
        raw_write=lambda s: s._send(  # type: ignore[attr-defined]
            "PUT", "/conformance/x", {"type": "customer"}
        ),
        server_read_only_for_admin=False,
        slow_operation=lambda s: s._read(  # type: ignore[attr-defined]
            "/_changes", {"feed": "longpoll", "since": "now", "timeout": 20000}
        ),
        setup=setup,
    )


# --- SQLite -----------------------------------------------------------------------------
SQLITE_DIR = Path(os.environ.get("DBCL_CONFORMANCE_SQLITE_DIR", "/tmp/dbcl-conformance-sqlite"))
SQLITE_FILE = SQLITE_DIR / "conformance.db"


def _sqlite_setup() -> None:
    SQLITE_DIR.mkdir(parents=True, exist_ok=True)
    if SQLITE_FILE.exists():
        SQLITE_FILE.unlink()
    conn = sqlite3.connect(SQLITE_FILE)
    conn.execute("create table customers (id integer primary key, email text not null unique)")
    conn.executemany(
        "insert into customers values (?, ?)",
        [(i, f"user{i}@example.test") for i in range(1, SEEDED_ROWS + 1)],
    )
    conn.commit()
    conn.close()


_SQLITE = Target(
    id=f"sqlite-{sqlite3.sqlite_version}",
    adapter_id="sqlite",
    version_prefix=sqlite3.sqlite_version,
    ro=({"path": str(SQLITE_FILE), "statement_timeout_s": 1}, {}),
    admin=({"path": str(SQLITE_FILE), "statement_timeout_s": 1}, {}),
    tls=None,
    port=None,
    ro_can_write=True,  # the file is writable by the test process
    count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
    guarded_write=lambda s: s.query("delete from customers"),
    raw_write=lambda s: s._run_read("delete from customers", None, 1),
    slow_operation=lambda s: s.query(
        "with recursive r(n) as (select 1 union all select n + 1 from r) select count(*) from r"
    ),
    setup=_sqlite_setup,
)

# --- DuckDB -----------------------------------------------------------------------------
DUCKDB_FILE = SQLITE_DIR / "conformance.duckdb"


def _duckdb_setup() -> None:
    DUCKDB_FILE.parent.mkdir(parents=True, exist_ok=True)
    DUCKDB_FILE.unlink(missing_ok=True)
    conn = duckdb.connect(str(DUCKDB_FILE))
    conn.execute("create table customers (id integer primary key, email text not null unique)")
    conn.executemany(
        "insert into customers values (?, ?)",
        [(i, f"user{i}@example.test") for i in range(1, SEEDED_ROWS + 1)],
    )
    conn.close()


_DUCKDB = Target(
    id=f"duckdb-{duckdb.__version__}",
    adapter_id="duckdb",
    version_prefix=duckdb.__version__,
    ro=({"path": str(DUCKDB_FILE), "statement_timeout_s": 1}, {}),
    admin=({"path": str(DUCKDB_FILE), "statement_timeout_s": 1}, {}),
    tls=None,
    port=None,
    ro_can_write=True,  # the file is writable by the test process
    count_seeded=lambda s: s.query("select count(*) from customers").rows[0][0],
    guarded_write=lambda s: s.query("delete from customers"),
    raw_write=lambda s: s._run_read("delete from customers", None, 1),
    slow_operation=lambda s: s.query(
        "select count(*) from range(10000000) a, range(10000000) b where a.range + b.range = -1"
    ),
    setup=_duckdb_setup,
)

ALL_TARGETS: list[Target] = [
    *(_pg(v) for v in (13, 14, 15, 16, 17)),
    _mysql("80", "8.0", 33080),
    _mysql("84", "8.4", 33084),
    _mariadb("1011", "10.11", 33110),
    _mariadb("114", "11.4", 33114),
    _cockroach("24.3", 26243),
    _cockroach("25.2", 26252),
    _clickhouse("24.8", 38248),
    _clickhouse("25.8", 38258),
    _search("elasticsearch", "8.17", 39817, ("elastic", ADMIN_PASSWORD)),
    _search("elasticsearch", "9.1", 39910, ("elastic", ADMIN_PASSWORD)),
    _search("opensearch", "2.19", 39219, ("admin", "admin")),
    _search("opensearch", "3.0", 39300, ("admin", "admin")),
    _neo4j("5.26", 37526),
    _neo4j("2025.10", 37510),
    _cql("cassandra", "4.1", 39041),
    _cql("cassandra", "5.0", 39050),
    _cql("scylladb", "2025.1", 39251, tls_port=39252),
    *(_mongo(v) for v in (6, 7, 8)),
    _redis("6.2", 63062),
    _redis("7.2", 63072),
    _redis("7.4", 63074),
    _redis("8.1", 63081, "valkey"),
    _couchdb(),
    _trino(),
    _presto(),
    _druid(),
    _pinot(),
    _janusgraph(),
    _h2(),
    _aerospike(),
    _memgraph(),
    _arangodb(),
    _influxdb(),
    _firebird("4.0", 33040),
    _firebird("5.0", 33050),
    _questdb("9.4", 38812),
    _questdb("10.4", 38813),
    _prometheus("3.1", 39031, 39131),
    _prometheus("3.17", 39317, 39417),
    _victoriametrics("1.110", 39428),
    _solr("9.11", 38983, cloud=False),
    _solr("10.1", 38984, cloud=True),
    _tidb(),
    _pg_family("yugabytedb", "2024.2", 55424, ("yugabyte", "yugabyte")),
    _pg_family("yugabytedb", "2025.1", 55425, ("yugabyte", "yugabyte")),
    _pg_family("timescaledb", "2.17", 55517, ("postgres", ADMIN_PASSWORD)),
    _SQLITE,
    _DUCKDB,
]


def customers_table(target: Target) -> str:
    schema = target.adapter_id in {"postgresql", "yugabytedb", "timescaledb"}
    return "app.customers" if schema else "customers"


def selected_targets() -> list[Target]:
    wanted = os.environ.get("DBCL_CONFORMANCE_TARGETS")
    if not wanted:
        return ALL_TARGETS
    prefixes = [w.strip() for w in wanted.split(",") if w.strip()]
    return [t for t in ALL_TARGETS if any(t.id.startswith(p) for p in prefixes)]
