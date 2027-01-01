"""Engine traits (engine.transactions / engine.transactional_ddl) verified on real servers.

These use the native driver with the admin account directly: they check that what an
adapter declares about the *engine* is true for the tested versions.
"""

from __future__ import annotations

import sqlite3

import pytest

from dbchangelab_connectors.sdk.adapter import Adapter, Session
from dbchangelab_connectors.sdk.capabilities import CapabilityLevel
from tests.conformance.targets import ADMIN_PASSWORD, HOST, SQLITE_DIR, Target

pytestmark = pytest.mark.conformance


@pytest.mark.proves("engine.transactions", "engine.transactional_ddl")
def test_engine_traits(target: Target, adapter: Adapter, ro_session: Session) -> None:
    declared = adapter.declared_capabilities
    effective = ro_session.probe_capabilities()
    if target.adapter_id in {"postgresql", "timescaledb", "yugabytedb"}:
        import psycopg

        public = target.admin[0]
        with psycopg.connect(
            host=HOST,
            port=public["port"],
            dbname="conformance",
            user=public["username"],
            password=target.admin[1]["password"],
        ) as conn:
            if target.adapter_id == "yugabytedb":
                conn.execute("create table trait_probe (id int)")
                conn.commit()
                conn.execute("insert into trait_probe values (1)")
                conn.rollback()
                assert conn.execute("select count(*) from trait_probe").fetchone() == (0,)
                conn.execute("create table trait_probe_2 (id int)")
                conn.rollback()
                found = conn.execute("select to_regclass('public.trait_probe_2')").fetchone()
                assert found == ("trait_probe_2",)  # the DDL committed on its own
                conn.execute("drop table trait_probe, trait_probe_2")
                conn.commit()
                assert declared.level("engine.transactional_ddl") is CapabilityLevel.PARTIAL
                return
            with conn.cursor() as cur:
                cur.execute("create table trait_probe (id int)")
                cur.execute("insert into trait_probe values (1)")
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("select to_regclass('public.trait_probe')")
                assert cur.fetchone() == (None,)  # DDL and DML rolled back
        ddl = declared.level("engine.transactional_ddl")
        partial = target.adapter_id == "timescaledb"
        assert ddl is (CapabilityLevel.PARTIAL if partial else CapabilityLevel.SUPPORTED)
    elif target.adapter_id in {"mysql", "mariadb", "tidb"}:
        import pymysql

        conn = pymysql.connect(
            host=HOST,
            port=target.admin[0]["port"],
            user=target.admin[0]["username"],
            password=ADMIN_PASSWORD,
            database="conformance",
        )
        try:
            with conn.cursor() as cur:
                cur.execute("drop table if exists trait_probe")
                cur.execute("create table trait_probe (id int) engine=InnoDB")
                conn.begin()
                cur.execute("insert into trait_probe values (1)")
                conn.rollback()
                cur.execute("select count(*) from trait_probe")
                assert cur.fetchone() == (0,)  # DML rolled back (InnoDB)
                conn.begin()
                cur.execute("create table trait_probe_2 (id int)")
                conn.rollback()
                cur.execute(
                    "select count(*) from information_schema.tables where "
                    "table_schema = 'conformance' and table_name = 'trait_probe_2'"
                )
                assert cur.fetchone() == (1,)  # DDL implicitly committed
                cur.execute("drop table trait_probe, trait_probe_2")
        finally:
            conn.close()
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "cockroachdb":
        import psycopg

        public = target.admin[0]
        with psycopg.connect(
            host=HOST,
            port=public["port"],
            dbname="conformance",
            user="dbcl_admin",
            password=ADMIN_PASSWORD,
            sslmode="require",
        ) as conn:
            conn.execute("create table if not exists trait_probe (id int)")
            conn.execute("delete from trait_probe")
            conn.commit()
            conn.execute("insert into trait_probe values (1)")
            conn.rollback()
            assert conn.execute("select count(*) from trait_probe").fetchone() == (0,)
            conn.execute("drop table trait_probe")
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.PARTIAL
    elif target.adapter_id in {"elasticsearch", "opensearch"} or target.adapter_id in {
        "cassandra",
        "scylladb",
        "couchdb",
        "trino",
        "influxdb",
        "questdb",
        "prometheus",
        "victoriametrics",
        "solr",
        "presto",
        "druid",
        "pinot",
        "aerospike",
    }:
        assert declared.level("engine.transactions") is CapabilityLevel.UNSUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "arangodb":
        from tests.conformance.targets import arango

        api = "/_db/conformance/_api"
        begun = arango(
            "POST",
            f"{api}/transaction/begin",
            {"collections": {"write": ["customers"]}},
        )["result"]["id"]
        arango("DELETE", f"{api}/transaction/{begun}")
        assert declared.level("engine.transactions") is CapabilityLevel.PARTIAL
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "firebird":
        from tests.conformance.targets import firebird_admin

        conn = firebird_admin(target.port)
        cursor = conn.cursor()
        cursor.execute("delete from customers")
        cursor.execute("create table trait_probe (id integer)")
        conn.rollback()
        cursor = conn.cursor()
        cursor.execute("select count(*) from customers")
        assert cursor.fetchone()[0] > 0
        cursor.execute("select count(*) from rdb$relations where rdb$relation_name = 'TRAIT_PROBE'")
        assert cursor.fetchone()[0] == 0
        conn.close()
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.SUPPORTED
    elif target.adapter_id == "memgraph":
        import neo4j

        url = f"bolt+ssc://{HOST}:{target.port}"
        with (
            neo4j.GraphDatabase.driver(url, auth=("admin", ADMIN_PASSWORD)) as driver,
            driver.session() as session,
        ):
            tx = session.begin_transaction()
            tx.run("CREATE (:TraitProbe)").consume()
            tx.rollback()
            assert session.run("MATCH (t:TraitProbe) RETURN count(t)").single(strict=True)[0] == 0
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "h2":
        from tests.conformance.targets import h2

        with h2() as conn:
            conn.execute("create table if not exists trait_probe (id int)")
            conn.execute("begin")
            conn.execute("insert into trait_probe values (1)")
            conn.execute("rollback")
            assert conn.execute("select count(*) from trait_probe").fetchone() == (0,)
            conn.execute("drop table trait_probe")
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "janusgraph":
        from tests.conformance.targets import janusgraph

        janusgraph("g.addV('customer').property('id', 999).next(); g.tx().rollback()")
        assert janusgraph("g.V().has('id', 999).count().next()") == [0]
        assert declared.level("engine.transactions") is CapabilityLevel.PARTIAL
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "neo4j":
        import neo4j

        url = f"bolt://{HOST}:{target.port}"
        with (
            neo4j.GraphDatabase.driver(url, auth=("neo4j", ADMIN_PASSWORD)) as driver,
            driver.session() as session,
        ):
            for change in ("CREATE (:TraitProbe)", "CREATE INDEX trait_probe FOR (t:T) ON (t.x)"):
                tx = session.begin_transaction()
                tx.run(change).consume()
                tx.rollback()
            assert session.run("MATCH (t:TraitProbe) RETURN count(t)").single(strict=True)[0] == 0
            found = session.run("SHOW INDEXES YIELD name WHERE name = 'trait_probe' RETURN name")
            assert not list(found)
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.SUPPORTED
    elif target.adapter_id == "clickhouse":
        # ClickHouse has no general transactions, and none are claimed.
        assert declared.level("engine.transactions") is CapabilityLevel.UNSUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    elif target.adapter_id == "duckdb":
        import duckdb

        with duckdb.connect() as conn:  # the target file is open read-only
            conn.execute("BEGIN")
            conn.execute("create table trait_probe (id int)")
            conn.execute("ROLLBACK")
            assert conn.execute(
                "select count(*) from duckdb_tables() where table_name = 'trait_probe'"
            ).fetchone() == (0,)
        assert declared.level("engine.transactions") is CapabilityLevel.SUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.SUPPORTED
    elif target.adapter_id == "sqlite":
        path = SQLITE_DIR / "traits.db"
        path.unlink(missing_ok=True)
        conn = sqlite3.connect(path, isolation_level=None)
        conn.execute("begin")
        conn.execute("create table trait_probe (id int)")
        conn.execute("rollback")
        assert conn.execute(
            "select count(*) from sqlite_schema where name = 'trait_probe'"
        ).fetchone() == (0,)
        conn.close()
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.SUPPORTED
    elif target.adapter_id == "mongodb":
        # The test servers are standalone: the probe must lower transactions to unsupported.
        assert ro_session.server_info().details["topology"] == "standalone"
        assert effective.level("engine.transactions") is CapabilityLevel.UNSUPPORTED
        assert declared.level("engine.transactions") is CapabilityLevel.PARTIAL
    elif target.adapter_id in {"redis", "valkey"}:
        assert declared.level("engine.transactions") is CapabilityLevel.UNSUPPORTED
        assert declared.level("engine.transactional_ddl") is CapabilityLevel.UNSUPPORTED
    else:  # pragma: no cover - new adapters must add their trait check
        pytest.fail(f"no engine-trait check for {target.adapter_id}")
