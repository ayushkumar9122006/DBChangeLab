"""Conformance targets: real database instances and engine-specific probes.

Credentials here are synthetic and belong to the disposable containers defined in
tests/containers/compose.yml (bound to 127.0.0.1).
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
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
def _redis(version: str, port: int) -> Target:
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
        id=f"redis-{version}",
        adapter_id="redis",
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
    *(_mongo(v) for v in (6, 7, 8)),
    _redis("6.2", 63062),
    _redis("7.2", 63072),
    _redis("7.4", 63074),
    _SQLITE,
    _DUCKDB,
]


def selected_targets() -> list[Target]:
    wanted = os.environ.get("DBCL_CONFORMANCE_TARGETS")
    if not wanted:
        return ALL_TARGETS
    prefixes = [w.strip() for w in wanted.split(",") if w.strip()]
    return [t for t in ALL_TARGETS if any(t.id.startswith(p) for p in prefixes)]
