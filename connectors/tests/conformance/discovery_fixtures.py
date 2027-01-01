"""Discovery fixtures: a representative schema per engine, created with the admin account
through the native driver, plus one reversible schema change for diff tests.

Expectations are subsets: ``{object_key: {dotted.attribute: expected_value}}``; the value
``ANY`` only requires the attribute to be present and not null.
"""

from __future__ import annotations

import base64
import contextlib
import sqlite3
import ssl
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from dbchangelab_connectors.sdk.metadata import object_key as K
from tests.conformance.targets import (
    ADMIN_PASSWORD,
    DRUID,
    DUCKDB_FILE,
    HOST,
    RO_PASSWORD,
    SQLITE_FILE,
    Target,
    aerospike_command,
    arango,
    ca,
    couch,
    druid_load,
    firebird_admin,
    h2,
    http_admin,
    influx,
    influx_write,
    janusgraph,
    memgraph_run,
    pinot_admin,
    pinot_table,
    presto,
    questdb_admin,
    solr,
    trino,
)

ANY = object()
SECRET_VALUE = "secret-value-7d1c"  # gitleaks:allow - synthetic data that must never leak


@dataclass
class DiscoveryFixture:
    seed: Callable[[], None]
    expected: dict[str, dict[str, Any]]
    mutate: Callable[[], None]
    revert: Callable[[], None]
    mutation: tuple[str, str]  # (object key, "added" | "modified")
    # Objects only visible with more privileges; with the read-only account they must
    # either be present or explained by a limitation containing the given text.
    privileged: dict[str, str] = field(default_factory=dict)
    inferred: dict[str, dict[str, Any]] = field(default_factory=dict)
    min_version: tuple[int, ...] = ()


# --- PostgreSQL -------------------------------------------------------------------------
PG_SEED = """
drop schema if exists inventory cascade;
create schema inventory;
create type inventory.status as enum ('new', 'paid', 'shipped');
create domain inventory.positive_int as integer check (value > 0);
create type inventory.money_pair as (amount numeric(12,2), currency char(3));
create type inventory.price_range as range (subtype = numeric);
create table inventory.products (
  id bigint generated always as identity primary key,
  sku text not null unique,
  price numeric(12,2) not null check (price >= 0),
  sku_upper text generated always as (upper(sku)) stored,
  created_at timestamptz not null default now());
comment on table inventory.products is 'Product catalog';
create table inventory.orders (
  id bigserial primary key,
  product_id bigint not null references inventory.products(id) on delete cascade,
  qty inventory.positive_int not null,
  status inventory.status not null default 'new',
  during tstzrange,
  exclude using gist (during with &&));
create index orders_status_idx on inventory.orders (status) include (qty)
  where status <> 'shipped';
create table inventory.events (id bigint not null, at date not null, payload jsonb)
  partition by range (at);
create table inventory.events_2026 partition of inventory.events
  for values from ('2026-01-01') to ('2027-01-01');
create view inventory.paid_orders as
  select id, product_id from inventory.orders where status = 'paid';
create materialized view inventory.order_totals as
  select product_id, count(*) as n from inventory.orders group by product_id;
create sequence inventory.invoice_seq start 1000 increment 5;
create function inventory.order_count(p bigint) returns bigint language sql stable
  as $$ select count(*) from inventory.orders where product_id = p $$;
create procedure inventory.noop() language plpgsql as $$ begin null; end $$;
create function inventory.touch() returns trigger language plpgsql
  as $$ begin new.created_at := now(); return new; end $$;
create trigger products_touch before update on inventory.products
  for each row execute function inventory.touch();
create aggregate inventory.my_sum(int) (sfunc = int4pl, stype = int);
alter table inventory.orders enable row level security;
create policy orders_visible on inventory.orders for select using (status <> 'new');
"""

PG_EXPECTED: dict[str, dict[str, Any]] = {
    K("schema", ["inventory"]): {},
    K("enum", ["inventory", "status"]): {"labels": ["new", "paid", "shipped"]},
    K("domain", ["inventory", "positive_int"]): {"base_type": "integer"},
    K("composite_type", ["inventory", "money_pair"]): {
        "attributes": ["amount numeric(12,2)", "currency character(3)"]
    },
    K("range_type", ["inventory", "price_range"]): {"subtype": "numeric"},
    K("table", ["inventory", "products"]): {"persistence": "permanent"},
    K("column", ["inventory", "products", "id"]): {
        "data_type": "bigint",
        "identity": "always",
        "nullable": False,
        "position": 1,
    },
    K("column", ["inventory", "products", "sku_upper"]): {"generated.stored": True},
    K("column", ["inventory", "products", "created_at"]): {"default": "now()"},
    K("primary_key", ["inventory", "products", "products_pkey"]): {"columns": ["id"]},
    K("check_constraint", ["inventory", "products", "products_price_check"]): {"definition": ANY},
    K("unique_constraint", ["inventory", "products", "products_sku_key"]): {"columns": ["sku"]},
    K("table", ["inventory", "orders"]): {"row_level_security": True},
    K("foreign_key", ["inventory", "orders", "orders_product_id_fkey"]): {
        "on_delete": "cascade",
        "references.table": "products",
        "references.columns": ["id"],
    },
    K("exclusion_constraint", ["inventory", "orders", "orders_during_excl"]): {"definition": ANY},
    K("index", ["inventory", "orders", "orders_status_idx"]): {
        "include": ["qty"],
        "predicate": ANY,
        "method": "btree",
    },
    K("partitioned_table", ["inventory", "events"]): {"partition_key": "RANGE (at)"},
    K("table", ["inventory", "events_2026"]): {"partition_bound": ANY},
    K("view", ["inventory", "paid_orders"]): {"source_sha256": ANY},
    K("materialized_view", ["inventory", "order_totals"]): {"source_sha256": ANY},
    K("sequence", ["inventory", "invoice_seq"]): {"start": 1000, "increment": 5},
    K("sequence", ["inventory", "orders_id_seq"]): {"owned_by": "inventory.orders.id"},
    K("function", ["inventory", "order_count(p bigint)"]): {
        "language": "sql",
        "volatility": "stable",
        "result": "bigint",
        "source_sha256": ANY,
    },
    K("procedure", ["inventory", "noop()"]): {"language": "plpgsql"},
    K("aggregate", ["inventory", "my_sum(integer)"]): {"state_type": "integer"},
    K("trigger", ["inventory", "products", "products_touch"]): {"enabled": "origin"},
    K("policy", ["inventory", "orders", "orders_visible"]): {
        "command": "select",
        "roles": ["public"],
    },
}


def _pg_exec(target: Target, sql: str) -> None:
    import psycopg

    with psycopg.connect(
        host=HOST,
        port=target.admin[0]["port"],
        dbname="conformance",
        user=target.admin[0]["username"],
        password=target.admin[1]["password"],
        autocommit=True,
    ) as conn:
        conn.execute(sql)  # type: ignore[arg-type]


def _pg(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _pg_exec(target, PG_SEED),
        expected=PG_EXPECTED,
        mutate=lambda: _pg_exec(target, "alter table inventory.products add column note text"),
        revert=lambda: _pg_exec(target, "alter table inventory.products drop column note"),
        mutation=(K("column", ["inventory", "products", "note"]), "added"),
    )


# --- TimescaleDB ------------------------------------------------------------------------
TIMESCALE_SEED = [
    "drop schema if exists inventory cascade",
    "create schema inventory",
    "create table inventory.metrics "
    "(at timestamptz not null, device int not null, value double precision)",
    "select create_hypertable('inventory.metrics', by_range('at', interval '1 day'))",
    "select add_dimension('inventory.metrics', by_hash('device', 2))",
    "create view inventory.latest as "
    "select device, max(at) as at from inventory.metrics group by 1",
    # Far in the future: the retention job below starts at once and must find nothing to drop,
    # or it races with the statements after it.
    "insert into inventory.metrics select timestamptz '2100-01-01' + g * interval '1 hour', "
    "g % 3, g from generate_series(1, 60) g",
    "create materialized view inventory.daily with (timescaledb.continuous) as "
    "select time_bucket('1 day', at) as day, device, avg(value) as mean "
    "from inventory.metrics group by 1, 2 with no data",
    "select add_retention_policy('inventory.metrics', interval '90 days')",
    "grant usage on schema inventory to dbcl_ro",
    "grant select on all tables in schema inventory to dbcl_ro",
]


def _pg_run(target: Target, *statements: str) -> None:
    for sql in statements:
        _pg_exec(target, sql)


def _timescale(target: Target) -> DiscoveryFixture:
    metrics = ["inventory", "metrics"]
    interval = "select set_chunk_time_interval('inventory.metrics', interval '{} days', 'at')"
    return DiscoveryFixture(
        seed=lambda: _pg_run(target, *TIMESCALE_SEED),
        expected={
            K("table", metrics): {},
            K("column", [*metrics, "device"]): {"data_type": "integer", "nullable": False},
            K("hypertable", metrics): {"dimensions": ANY, "compression_enabled": False},
            K("continuous_aggregate", ["inventory", "daily"]): {
                "hypertable_name": "metrics",
                "query": ANY,
            },
            K("view", ["inventory", "daily"]): {"source_sha256": ANY},
            K("policy_job", [*metrics, "policy_retention"]): {"config": {"drop_after": "90 days"}},
        },
        mutate=lambda: _pg_exec(target, interval.format(7)),
        revert=lambda: _pg_exec(target, interval.format(1)),
        mutation=(K("hypertable", metrics), "modified"),
    )


# --- YugabyteDB -------------------------------------------------------------------------
YUGABYTE_SEED = [
    "drop schema if exists inventory cascade",
    "create schema inventory",
    "create type inventory.status as enum ('new', 'paid')",
    "create table inventory.products (id bigint generated always as identity primary key, "
    "sku text not null unique, price numeric(12,2) not null check (price >= 0))",
    "create table inventory.orders (region text, id bigint, "
    "product_id bigint not null references inventory.products(id) on delete cascade, "
    "status inventory.status not null default 'new', primary key ((region) hash, id desc)) "
    "split into 3 tablets",
    "create index orders_status_idx on inventory.orders (status) include (product_id)",
    "create view inventory.paid as select id from inventory.orders where status = 'paid'",
    "create function inventory.one() returns int language sql immutable as 'select 1'",
]


def _yugabyte(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _pg_run(target, *YUGABYTE_SEED),
        expected={
            K("enum", ["inventory", "status"]): {"labels": ["new", "paid"]},
            K("table", ["inventory", "orders"]): {"hash_key_columns": 1, "colocated": False},
            K("column", ["inventory", "products", "id"]): {"identity": "always"},
            K("index", ["inventory", "orders", "orders_status_idx"]): {
                "include": ["product_id"],
                "method": "lsm",
            },
            K("primary_key", ["inventory", "orders", "orders_pkey"]): {"columns": ANY},
            K("foreign_key", ["inventory", "orders", "orders_product_id_fkey"]): {
                "on_delete": "cascade"
            },
            K("check_constraint", ["inventory", "products", "products_price_check"]): {
                "definition": ANY
            },
            K("view", ["inventory", "paid"]): {"source_sha256": ANY},
            K("function", ["inventory", "one()"]): {"volatility": "immutable"},
        },
        mutate=lambda: _pg_exec(target, "alter table inventory.products add column note text"),
        revert=lambda: _pg_exec(target, "alter table inventory.products drop column note"),
        mutation=(K("column", ["inventory", "products", "note"]), "added"),
    )


# --- CockroachDB -------------------------------------------------------------------------
CRDB_SEED = [
    "drop schema if exists inventory cascade",
    "create schema inventory",
    "create type inventory.status as enum ('new', 'paid')",
    "create sequence inventory.invoice_seq start 1000",
    """create table inventory.products (
      id int primary key default unique_rowid(),
      sku string not null unique,
      price decimal(12,2) not null check (price >= 0),
      sku_upper string as (upper(sku)) stored)""",
    """create table inventory.orders (
      id int primary key,
      product_id int not null references inventory.products(id) on delete cascade,
      status inventory.status not null default 'new',
      index orders_status_idx (status) where status <> 'paid')""",
    "create view inventory.paid_orders as select id from inventory.orders where status = 'paid'",
    "create materialized view inventory.order_totals as "
    "select product_id, count(*) as n from inventory.orders group by product_id",
    "grant usage on schema inventory to dbcl_ro",
    "grant select on inventory.* to dbcl_ro",
]

CRDB_EXPECTED: dict[str, dict[str, Any]] = {
    K("schema", ["inventory"]): {},
    K("enum_type", ["inventory", "status"]): {"labels": ["new", "paid"]},
    K("sequence", ["inventory", "invoice_seq"]): {},
    K("table", ["inventory", "products"]): {},
    K("column", ["inventory", "products", "sku"]): {"data_type": "STRING", "nullable": False},
    K("column", ["inventory", "products", "sku_upper"]): {"generation_expression": ANY},
    K("index", ["inventory", "orders", "orders_status_idx"]): {"definition": ANY},
    K("primary_key", ["inventory", "orders", "orders_pkey"]): {"definition": ANY},
    K("foreign_key", ["inventory", "orders", "orders_product_id_fkey"]): {"definition": ANY},
    K("view", ["inventory", "paid_orders"]): {"body": ANY},
    K("materialized_view", ["inventory", "order_totals"]): {"body": ANY},
}


def _crdb_exec(target: Target, *statements: str) -> None:
    import psycopg

    with psycopg.connect(
        host=HOST,
        port=target.admin[0]["port"],
        dbname="conformance",
        user="dbcl_admin",
        password=ADMIN_PASSWORD,
        sslmode="require",
        autocommit=True,
    ) as conn:
        for sql in statements:
            conn.execute(sql)  # type: ignore[arg-type]


def _cockroach(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _crdb_exec(target, *CRDB_SEED),
        expected=CRDB_EXPECTED,
        mutate=lambda: _crdb_exec(target, "alter table inventory.products add column note string"),
        revert=lambda: _crdb_exec(target, "alter table inventory.products drop column note"),
        mutation=(K("column", ["inventory", "products", "note"]), "added"),
    )


# --- MySQL ------------------------------------------------------------------------------
MYSQL_SEED = [
    "drop table if exists inv_orders",
    "drop table if exists inv_products",
    "drop table if exists inv_events",
    "drop view if exists inv_paid",
    "drop procedure if exists inv_noop",
    "drop function if exists inv_double",
    "drop event if exists inv_cleanup",
    """create table inv_products (
      id bigint auto_increment primary key,
      sku varchar(64) not null,
      price decimal(12,2) not null,
      sku_upper varchar(64) generated always as (upper(sku)) stored,
      unique key uq_sku (sku),
      key idx_expr ((lower(sku))),
      constraint chk_price check (price >= 0)
    ) engine=InnoDB comment='Product catalog'""",
    """create table inv_orders (
      id bigint auto_increment primary key,
      product_id bigint not null,
      status enum('new','paid') not null default 'new',
      placed date not null,
      key idx_status (status desc, placed),
      constraint fk_product foreign key (product_id) references inv_products(id)
        on delete cascade
    ) engine=InnoDB""",
    """create table inv_events (id int not null, at date not null, primary key (id, at))
      partition by range (year(at)) (
        partition p2025 values less than (2026),
        partition pmax values less than maxvalue)""",
    "create view inv_paid as select id from inv_orders where status = 'paid'",
    "create procedure inv_noop() begin end",
    "create function inv_double(x int) returns int deterministic no sql return x * 2",
    "create trigger inv_products_bi before insert on inv_products for each row "
    "set new.sku = trim(new.sku)",
    "create event inv_cleanup on schedule every 1 day do delete from inv_orders where 1 = 0",
]

MYSQL_EXPECTED: dict[str, dict[str, Any]] = {
    K("database", ["conformance"]): {"default_character_set": "utf8mb4"},
    K("table", ["conformance", "inv_products"]): {"engine": "InnoDB"},
    K("column", ["conformance", "inv_products", "id"]): {
        "data_type": "bigint",
        "extra": "auto_increment",
        "nullable": False,
    },
    K("column", ["conformance", "inv_products", "sku_upper"]): {"generation_expression": ANY},
    K("index", ["conformance", "inv_products", "PRIMARY"]): {"primary": True, "unique": True},
    K("index", ["conformance", "inv_products", "uq_sku"]): {"unique": True, "primary": False},
    K("index", ["conformance", "inv_products", "idx_expr"]): {"parts": ANY},
    K("index", ["conformance", "inv_orders", "idx_status"]): {"type": "BTREE"},
    K("check_constraint", ["conformance", "inv_products", "chk_price"]): {"enforced": True},
    K("foreign_key", ["conformance", "inv_orders", "fk_product"]): {
        "on_delete": "cascade",
        "references.table": "inv_products",
        "columns": ["product_id"],
    },
    K("table", ["conformance", "inv_events"]): {"partitioning.method": "RANGE"},
    K("column", ["conformance", "inv_orders", "status"]): {
        "data_type": "enum('new','paid')",
        "default": "new",
    },
    K("view", ["conformance", "inv_paid"]): {"security_type": "DEFINER"},
}

MYSQL_PRIVILEGED = {
    K("procedure", ["conformance", "inv_noop"]): "routines may be missing",
    K("function", ["conformance", "inv_double"]): "routines may be missing",
    K("trigger", ["conformance", "inv_products", "inv_products_bi"]): "triggers may be missing",
    K("event", ["conformance", "inv_cleanup"]): "events may be missing",
}


def _mysql_exec(target: Target, *statements: str) -> None:
    import pymysql

    conn = pymysql.connect(
        host=HOST,
        port=target.admin[0]["port"],
        user=target.admin[0]["username"],
        password=ADMIN_PASSWORD,
        database="conformance",
        autocommit=True,
    )
    try:
        with conn.cursor() as cur:
            for sql in statements:
                cur.execute(sql)
    finally:
        conn.close()


def _mysql(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _mysql_exec(target, *MYSQL_SEED),
        expected=MYSQL_EXPECTED,
        mutate=lambda: _mysql_exec(target, "alter table inv_products add column note text"),
        revert=lambda: _mysql_exec(target, "alter table inv_products drop column note"),
        mutation=(K("column", ["conformance", "inv_products", "note"]), "added"),
        privileged=MYSQL_PRIVILEGED,
    )


# --- TiDB -------------------------------------------------------------------------------
def _tidb(target: Target) -> DiscoveryFixture:
    programs = ("procedure", "function", "trigger", "event")
    seed = [s for s in MYSQL_SEED if s.split()[-2 if s.startswith("drop") else 1] not in programs]
    seed = [s for s in seed if not s.startswith(tuple(f"drop {p}" for p in programs))]
    seed += [
        "drop sequence if exists inv_seq",
        "create sequence inv_seq start with 1000 increment by 5",
        "drop table if exists inv_heap",
        "create table inv_heap (id int primary key nonclustered, "
        "constraint chk_lax check (id > 0) not enforced)",
    ]
    expected = {k: dict(v) for k, v in MYSQL_EXPECTED.items()}
    expected[K("table", ["conformance", "inv_products"])]["clustered_primary_key"] = True
    expected[K("table", ["conformance", "inv_heap"])] = {"clustered_primary_key": False}
    lax = K("check_constraint", ["conformance", "inv_heap", "chk_lax"])
    expected[lax] = {"enforced": False}
    expected[K("sequence", ["conformance", "inv_seq"])] = {"start": 1000, "increment": 5}
    return replace(
        _mysql(target),
        seed=lambda: _mysql_exec(target, *seed),
        expected=expected,
        privileged={},
    )


# --- Elasticsearch and OpenSearch --------------------------------------------------------
SEARCH_MAPPING = {
    "dynamic": "strict",
    "properties": {
        "sku": {"type": "keyword"},
        "title": {"type": "text", "fields": {"raw": {"type": "keyword"}}},
        "stock": {"properties": {"count": {"type": "integer"}}},
    },
}

SEARCH_EXPECTED: dict[str, dict[str, Any]] = {
    K("index", ["inventory-products"]): {"settings.number_of_shards": "1"},
    K("field", ["inventory-products", "sku"]): {"type": "keyword"},
    K("field", ["inventory-products", "title.raw"]): {"type": "keyword"},
    K("field", ["inventory-products", "stock"]): {"type": "object"},
    K("field", ["inventory-products", "stock.count"]): {"type": "integer"},
    K("alias", ["inventory-products", "inventory-current"]): {},
    K("ingest_pipeline", ["inventory-stamp"]): {"description": "stamp"},
}
SEARCH_PRIVILEGED = {K("index_template", ["inventory-template"]): "Index templates are hidden"}


def _search_admin(target: Target, *requests: tuple[str, str, dict[str, Any] | None]) -> None:
    import httpx

    auth = (target.admin[0]["username"], target.admin[1]["password"])
    url = f"https://{HOST}:{target.admin[0]['port']}"
    with httpx.Client(base_url=url, auth=auth, verify=False, timeout=30) as client:  # noqa: S501
        for method, path, body in requests:
            response = client.request(method, path, json=body)
            if method != "DELETE":
                response.raise_for_status()


def _search(target: Target) -> DiscoveryFixture:
    index = "/inventory-products"
    return DiscoveryFixture(
        seed=lambda: _search_admin(
            target,
            ("DELETE", index, None),
            (
                "PUT",
                index,
                {
                    "settings": {"number_of_shards": 1, "number_of_replicas": 0},
                    "mappings": SEARCH_MAPPING,
                    "aliases": {"inventory-current": {}},
                },
            ),
            (
                "PUT",
                "/_ingest/pipeline/inventory-stamp",
                {"description": "stamp", "processors": [{"set": {"field": "a", "value": "b"}}]},
            ),
            (
                "PUT",
                "/_index_template/inventory-template",
                {"index_patterns": ["inventory-log-*"]},
            ),
        ),
        expected=SEARCH_EXPECTED,
        privileged=SEARCH_PRIVILEGED,
        # A mapping field cannot be removed again, so the change under test is an alias.
        mutate=lambda: _search_admin(target, ("PUT", f"{index}/_alias/inventory-next", None)),
        revert=lambda: _search_admin(target, ("DELETE", f"{index}/_alias/inventory-next", None)),
        mutation=(K("alias", ["inventory-products", "inventory-next"]), "added"),
    )


# --- ClickHouse -------------------------------------------------------------------------
CLICKHOUSE_SEED = [
    "drop database if exists inventory",
    "create database inventory",
    "grant select on inventory.* to dbcl_ro",
    """create table inventory.products (
      id UInt64, sku LowCardinality(String), price Decimal(12,2) default 0,
      note Nullable(String) codec(ZSTD),
      constraint positive check price >= 0,
      index sku_idx sku type bloom_filter granularity 4)
      engine = MergeTree partition by id % 8 order by (sku, id)""",
    "create view inventory.cheap as select id from inventory.products where price < 1",
    "create materialized view inventory.totals engine = SummingMergeTree order by sku "
    "as select sku, count() as n from inventory.products group by sku",
    "create table inventory.log (line String) engine = Log",
]

CLICKHOUSE_EXPECTED: dict[str, dict[str, Any]] = {
    K("database", ["inventory"]): {},
    K("table", ["inventory", "products"]): {
        "engine": "MergeTree",
        "sorting_key": "sku, id",
        "partition_key": "id % 8",
    },
    K("table", ["inventory", "log"]): {"engine": "Log"},
    K("column", ["inventory", "products", "price"]): {
        "data_type": "Decimal(12, 2)",
        "default_kind": "DEFAULT",
    },
    K("column", ["inventory", "products", "note"]): {"nullable": True, "codec": ANY},
    K("index", ["inventory", "products", "sku_idx"]): {"type": "bloom_filter", "granularity": 4},
    K("view", ["inventory", "cheap"]): {"body": ANY},
    K("materialized_view", ["inventory", "totals"]): {"body": ANY},
}


def _clickhouse_exec(target: Target, *statements: str) -> None:
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=HOST,
        port=target.admin[0]["port"],
        username="default",
        password=ADMIN_PASSWORD,
        interface="https",
        verify=False,
    )
    try:
        for sql in statements:
            client.command(sql)
    finally:
        client.close()


def _clickhouse(target: Target) -> DiscoveryFixture:
    alter = "alter table inventory.products"
    return DiscoveryFixture(
        seed=lambda: _clickhouse_exec(target, *CLICKHOUSE_SEED),
        expected=CLICKHOUSE_EXPECTED,
        mutate=lambda: _clickhouse_exec(target, f"{alter} add column extra String"),
        revert=lambda: _clickhouse_exec(target, f"{alter} drop column extra"),
        mutation=(K("column", ["inventory", "products", "extra"]), "added"),
    )


# --- DuckDB -----------------------------------------------------------------------------
DUCKDB_SEED = [
    "drop schema if exists inventory cascade",
    "create schema inventory",
    "create type inventory.status as enum ('new', 'paid')",
    "create sequence inventory.invoice_seq start 1000",
    """create table inventory.products (
      id integer primary key, sku text not null unique, price decimal(12,2) check (price >= 0))""",
    """create table inventory.orders (
      id integer primary key, product_id integer references inventory.products(id),
      status inventory.status default 'new')""",
    "create index orders_status on inventory.orders (status)",
    "create view inventory.paid_orders as select id from inventory.orders where status = 'paid'",
    "create macro inventory.with_tax(a) as a * 1.2",
    "create table inventory.paid_log (id integer)",  # altered by the diff test
]

DUCKDB_EXPECTED: dict[str, dict[str, Any]] = {
    K("schema", ["inventory"]): {},
    K("enum_type", ["inventory", "status"]): {"labels": ["new", "paid"]},
    K("sequence", ["inventory", "invoice_seq"]): {"start_value": 1000},
    K("table", ["inventory", "products"]): {},
    K("column", ["inventory", "products", "sku"]): {"data_type": "VARCHAR", "nullable": False},
    K("column", ["inventory", "orders", "status"]): {"default": "'new'"},
    K("index", ["inventory", "orders", "orders_status"]): {"unique": False},
    K("primary_key", ["inventory", "products", "products_id_pkey"]): {"definition": ANY},
    K("unique_constraint", ["inventory", "products", "products_sku_key"]): {"definition": ANY},
    K("check_constraint", ["inventory", "products", "products_price_check"]): {"definition": ANY},
    K("foreign_key", ["inventory", "orders", "orders_product_id_id_fkey"]): {"definition": ANY},
    K("view", ["inventory", "paid_orders"]): {"body": ANY},
    K("function", ["inventory", "with_tax(a)"]): {"type": "macro"},
}


def _duckdb_exec(*statements: str) -> None:
    import duckdb

    with duckdb.connect(str(DUCKDB_FILE)) as conn:
        for sql in statements:
            conn.execute(sql)


def _duckdb(_: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _duckdb_exec(*DUCKDB_SEED),
        expected=DUCKDB_EXPECTED,
        mutate=lambda: _duckdb_exec("alter table inventory.paid_log add column note text"),
        revert=lambda: _duckdb_exec("alter table inventory.paid_log drop column note"),
        mutation=(K("column", ["inventory", "paid_log", "note"]), "added"),
    )


# --- MariaDB ----------------------------------------------------------------------------
# No expression indexes; adds a sequence and a system-versioned table.
MARIADB_SEED = [
    "drop sequence if exists inv_numbers",
    "drop table if exists inv_history",
    *(s.replace("      key idx_expr ((lower(sku))),\n", "") for s in MYSQL_SEED),
    "create sequence inv_numbers start with 10",
    "create table inv_history (id int primary key) with system versioning",
]

MARIADB_EXPECTED: dict[str, dict[str, Any]] = {
    **{k: v for k, v in MYSQL_EXPECTED.items() if "idx_expr" not in k},
    K("column", ["conformance", "inv_products", "id"]): {
        "data_type": "bigint(20)",
        "extra": "auto_increment",
        "nullable": False,
        "default": None,
    },
    K("column", ["conformance", "inv_orders", "status"]): {
        "data_type": "enum('new','paid')",
        "default": "'new'",
    },
    # The read-only account sees the key but not its rules.
    K("foreign_key", ["conformance", "inv_orders", "fk_product"]): {
        "on_delete": None,
        "references.table": "inv_products",
        "columns": ["product_id"],
    },
    K("sequence", ["conformance", "inv_numbers"]): {},
    K("table", ["conformance", "inv_history"]): {"system_versioned": True},
}


def _mariadb(target: Target) -> DiscoveryFixture:
    return replace(
        _mysql(target),
        seed=lambda: _mysql_exec(target, *MARIADB_SEED),
        expected=MARIADB_EXPECTED,
    )


# --- SQLite -----------------------------------------------------------------------------
SQLITE_SEED = """
drop trigger if exists inv_orders_ai;
drop view if exists inv_big_orders;
drop table if exists inv_orders;
drop table if exists inv_products;
drop table if exists inv_kv;
create table inv_products (
  id integer primary key,
  sku text not null unique collate nocase,
  price real not null check (price >= 0),
  created text default (datetime('now')));
create table inv_orders (
  id integer primary key,
  product_id integer not null references inv_products(id) on delete cascade,
  total real,
  doubled real generated always as (total * 2) stored) strict;
create index inv_orders_product on inv_orders(product_id desc) where total > 0;
create view inv_big_orders as select * from inv_orders where total > 100;
create trigger inv_orders_ai after insert on inv_orders begin select 1; end;
create table inv_kv (k text primary key, v blob) without rowid;
"""

SQLITE_EXPECTED: dict[str, dict[str, Any]] = {
    K("table", ["inv_products"]): {"strict": False, "without_rowid": False, "sql_sha256": ANY},
    K("table", ["inv_orders"]): {"strict": True},
    K("table", ["inv_kv"]): {"without_rowid": True},
    K("column", ["inv_products", "id"]): {"primary_key_position": 1, "declared_type": "INTEGER"},
    K("column", ["inv_products", "created"]): {"default": "datetime('now')"},
    K("column", ["inv_orders", "doubled"]): {"generated": "stored"},
    K("index", ["inv_products", "sqlite_autoindex_inv_products_1"]): {
        "unique": True,
        "origin": "unique_constraint",
    },
    K("index", ["inv_orders", "inv_orders_product"]): {"partial": True, "sql_sha256": ANY},
    K("foreign_key", ["inv_orders", "fk(product_id)->inv_products(id)"]): {"on_delete": "cascade"},
    K("view", ["inv_big_orders"]): {"sql_sha256": ANY},
    K("trigger", ["inv_orders", "inv_orders_ai"]): {"sql_sha256": ANY},
}


def _sqlite_exec(sql: str) -> None:
    conn = sqlite3.connect(SQLITE_FILE)
    try:
        conn.executescript(sql)
    finally:
        conn.close()


def _sqlite(_: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _sqlite_exec(SQLITE_SEED),
        expected=SQLITE_EXPECTED,
        mutate=lambda: _sqlite_exec("create index inv_orders_total on inv_orders(total)"),
        revert=lambda: _sqlite_exec("drop index inv_orders_total"),
        mutation=(K("index", ["inv_orders", "inv_orders_total"]), "added"),
    )


# --- MongoDB ----------------------------------------------------------------------------
def _mongo_admin(target: Target) -> Any:
    from pymongo import MongoClient

    return MongoClient(
        host=HOST,
        port=target.admin[0]["port"],
        username="admin",
        password=ADMIN_PASSWORD,
        directConnection=True,
    )


def _mongo_seed(target: Target) -> None:
    client = _mongo_admin(target)
    try:
        db = client.conformance
        for name in ("inv_orders", "inv_events", "inv_paid", "inv_logs"):
            db.drop_collection(name)
        db.create_collection(
            "inv_orders",
            validator={
                "$jsonSchema": {
                    "bsonType": "object",
                    "required": ["customer_id"],
                    "properties": {"customer_id": {"bsonType": "int"}},
                }
            },
            validationLevel="moderate",
        )
        db.inv_orders.create_index([("customer_id", 1), ("created", -1)], name="cust_created")
        db.inv_orders.create_index("expires", expireAfterSeconds=3600)
        db.inv_orders.create_index("status", partialFilterExpression={"status": {"$exists": True}})
        db.inv_orders.insert_many(
            [
                {
                    "customer_id": i,
                    "status": "paid",
                    "items": [{"sku": f"sku-{i}", "qty": i}],
                    "contact": {"email": f"user{i}@example.test", "note": SECRET_VALUE},
                    "by_user": {f"user{i}@example.test": i},
                }
                for i in range(1, 21)
            ]
        )
        db.create_collection("inv_events", timeseries={"timeField": "ts", "metaField": "m"})
        db.create_collection("inv_logs", capped=True, size=100000)
        db.command(
            "create",
            "inv_paid",
            viewOn="inv_orders",
            pipeline=[{"$match": {"status": "paid"}}, {"$sort": {"b": 1, "a": -1}}],
        )
    finally:
        client.close()


def _mongo_index(target: Target, create: bool) -> None:
    client = _mongo_admin(target)
    try:
        if create:
            client.conformance.inv_orders.create_index("note")
        else:
            client.conformance.inv_orders.drop_index("note_1")
    finally:
        client.close()


def _mongo(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _mongo_seed(target),
        expected={
            K("database", ["conformance"]): {},
            K("collection", ["conformance", "inv_orders"]): {
                "validationLevel": "moderate",
                "validator.$jsonSchema.required": ["customer_id"],
            },
            K("index", ["conformance", "inv_orders", "cust_created"]): {
                "keys": [["customer_id", 1], ["created", -1]]
            },
            K("index", ["conformance", "inv_orders", "expires_1"]): {"expireAfterSeconds": 3600},
            K("index", ["conformance", "inv_orders", "status_1"]): {"partialFilterExpression": ANY},
            K("index", ["conformance", "inv_orders", "_id_"]): {"unique": True},
            K("time_series_collection", ["conformance", "inv_events"]): {
                "timeseries.timeField": "ts",
                "timeseries.metaField": "m",
            },
            K("capped_collection", ["conformance", "inv_logs"]): {"capped": True},
            K("view", ["conformance", "inv_paid"]): {"view_on": "inv_orders", "pipeline": ANY},
        },
        inferred={
            K("field", ["conformance", "inv_orders", "items[].sku"]): {"types": ["string"]},
            K("field", ["conformance", "inv_orders", "contact.email"]): {"types": ["string"]},
            K("field", ["conformance", "inv_orders", "by_user.*"]): {"types": ["int"]},
        },
        mutate=lambda: _mongo_index(target, True),
        revert=lambda: _mongo_index(target, False),
        mutation=(K("index", ["conformance", "inv_orders", "note_1"]), "added"),
    )


# --- Redis ------------------------------------------------------------------------------
REDIS_LIB = (
    "#!lua name=dbcl_lib\n"
    "redis.register_function{function_name='dbcl_echo', "
    "callback=function(keys, args) return args[1] end, flags={'no-writes'}}"
)


def _redis_admin(target: Target) -> Any:
    import redis

    return redis.Redis(
        host=HOST, port=target.admin[0]["port"], password=ADMIN_PASSWORD, decode_responses=True
    )


def _redis_seed(target: Target) -> None:
    client = _redis_admin(target)
    try:
        pipe = client.pipeline()
        for i in range(40):
            pipe.set(f"session:{i}a{i}", SECRET_VALUE, ex=3600)
        for i in range(15):
            pipe.hset(f"user:{i}:profile", mapping={"email": f"user{i}@example.test"})
        pipe.delete("queue:jobs", "leaderboard:global", "events:stream")
        pipe.rpush("queue:jobs", "a", "b")
        pipe.zadd("leaderboard:global", {"x": 1})
        pipe.xadd("events:stream", {"k": "v"})
        pipe.execute()
        if int(client.info("server")["redis_version"].split(".")[0]) >= 7:
            client.execute_command("FUNCTION", "LOAD", "REPLACE", REDIS_LIB)
    finally:
        client.close()


def _redis_policy(target: Target, policy: str) -> None:
    client = _redis_admin(target)
    try:
        client.config_set("maxmemory-policy", policy)
    finally:
        client.close()


def _redis(target: Target) -> DiscoveryFixture:
    return DiscoveryFixture(
        seed=lambda: _redis_seed(target),
        expected={
            K("server", ["server"]): {"maxmemory_policy": "noeviction"},
            K("keyspace", ["db0"]): {},
        },
        inferred={
            K("key_pattern", ["db0", "session:*"]): {"types": ["string"]},
            K("key_pattern", ["db0", "user:*:profile"]): {"types": ["hash"]},
            K("key_pattern", ["db0", "queue:jobs"]): {"types": ["list"]},
            K("key_pattern", ["db0", "leaderboard:global"]): {"types": ["zset"]},
            K("key_pattern", ["db0", "events:stream"]): {"types": ["stream"]},
        },
        privileged=(
            {}
            if target.version_prefix.startswith("6.")
            else {K("function_library", ["dbcl_lib"]): "FUNCTION LIST"}
        ),
        mutate=lambda: _redis_policy(target, "allkeys-lru"),
        revert=lambda: _redis_policy(target, "noeviction"),
        mutation=(K("server", ["server"]), "modified"),
    )


# --- CouchDB ----------------------------------------------------------------------------
def _couch_put(path: str, body: dict[str, Any]) -> None:
    with contextlib.suppress(OSError):  # HTTP 404: a new document
        body = {**body, "_rev": couch("GET", path)["_rev"]}
    couch("PUT", path, body)


def _couchdb(_: Target) -> DiscoveryFixture:
    def design(map_function: str) -> None:
        _couch_put(
            "/conformance/_design/orders",
            {
                "views": {
                    "by_status": {"map": map_function, "reduce": "_count"},
                    "lib": {"x": "exports.x = 1"},
                },
                "filters": {"paid": "function(doc) { return doc.status === 'paid'; }"},
            },
        )

    plain = "function(doc) { emit(doc.status, null); }"

    def seed() -> None:
        design(plain)
        couch(
            "POST",
            "/conformance/_index",
            {"index": {"fields": ["type", "email"]}, "ddoc": "mango", "name": "type_email"},
        )
        _couch_put(
            "/conformance/a-order",
            {
                "type": "order",
                "secret": SECRET_VALUE,
                "lines": [{"qty": 1}],
                "by_user": {"a@example.test": 1},
            },
        )

    db = "conformance"
    return DiscoveryFixture(
        seed=seed,
        expected={
            K("collection", [db]): {"partitioned": False, "security.members.names": ["dbcl_ro"]},
            K("design_document", [db, "orders"]): {"language": "javascript"},
            K("view", [db, "orders", "by_status"]): {"source_sha256": ANY, "reduce": "_count"},
            K("filter", [db, "orders", "paid"]): {"source_sha256": ANY},
            K("validation_function", [db, "guard", "validate_doc_update"]): {},
            K("index", [db, "mango", "type_email"]): {"type": "json", "definition": ANY},
        },
        inferred={
            K("field", [db, "email"]): {"types": ["string"]},
            K("field", [db, "lines[].qty"]): {"types": ["number"]},
            K("field", [db, "by_user.*"]): {"types": ["number"]},
        },
        mutate=lambda: design("function(doc) { emit(doc.state, null); }"),
        revert=lambda: design(plain),
        mutation=(K("view", [db, "orders", "by_status"]), "modified"),
    )


# --- Trino ------------------------------------------------------------------------------
def _trino(_: Target) -> DiscoveryFixture:
    def seed() -> None:
        trino(
            "create schema if not exists inventory",
            "drop view if exists inventory.open_orders",
            "drop table if exists inventory.orders",
            "create table inventory.orders (id bigint, status varchar(20) comment 'Order state', "
            "price decimal(12,2), tags array(varchar), at timestamp(6) with time zone) "
            "comment 'All orders'",
            f"insert into inventory.orders values (1, '{SECRET_VALUE}', 1, null, null)",  # noqa: S608
            "create view inventory.open_orders as "
            "select id from memory.inventory.orders where status = 'open'",
        )

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("catalog", ["memory"]): {"connector": "memory"},
            K("schema", ["inventory"]): {},
            K("table", ["inventory", "orders"]): {},
            K("column", ["inventory", "orders", "status"]): {
                "data_type": "varchar(20)",
                "position": 2,
            },
            K("column", ["inventory", "orders", "price"]): {"data_type": "decimal(12,2)"},
            K("column", ["inventory", "orders", "tags"]): {"data_type": "array(varchar)"},
            K("view", ["inventory", "open_orders"]): {"source_sha256": ANY},
            K("column", ["inventory", "open_orders", "id"]): {"data_type": "bigint"},
        },
        mutate=lambda: trino("alter table inventory.orders rename column status to state"),
        revert=lambda: trino("alter table inventory.orders rename column state to status"),
        mutation=(K("column", ["inventory", "orders", "state"]), "added"),
    )


# --- Presto -----------------------------------------------------------------------------
def _presto(_: Target) -> DiscoveryFixture:
    def seed() -> None:
        presto(
            "create schema if not exists memory.inventory",
            "drop view if exists memory.inventory.open_orders",
            "drop table if exists memory.inventory.orders",
            "drop table if exists memory.inventory.added",
            "create table memory.inventory.orders (id bigint, status varchar(20), "
            "price decimal(12,2), tags array(varchar), at timestamp)",
            f"insert into memory.inventory.orders values (1, '{SECRET_VALUE}', 1, null, null)",  # noqa: S608
            "create view memory.inventory.open_orders as "
            "select id from memory.inventory.orders where status = 'open'",
        )

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("catalog", ["memory"]): {"connector": "memory"},
            K("schema", ["inventory"]): {},
            K("table", ["inventory", "orders"]): {},
            K("column", ["inventory", "orders", "status"]): {
                "data_type": "varchar(20)",
                "position": 2,
            },
            K("column", ["inventory", "orders", "price"]): {"data_type": "decimal(12,2)"},
            K("view", ["inventory", "open_orders"]): {"source_sha256": ANY},
            K("column", ["inventory", "open_orders", "id"]): {"data_type": "bigint"},
        },
        # The memory catalog cannot rename a column.
        mutate=lambda: presto("create table memory.inventory.added (a int)"),
        revert=lambda: presto("drop table if exists memory.inventory.added"),
        mutation=(K("table", ["inventory", "added"]), "added"),
    )


# --- Apache Druid -----------------------------------------------------------------------
def _druid(_: Target) -> DiscoveryFixture:
    rules = DRUID + "/proxy/coordinator/druid/coordinator/v1/rules/inventory_orders"

    def keep(period: str) -> None:
        http_admin(
            rules,
            "POST",
            [
                {"type": "loadByPeriod", "period": period, "includeFuture": True,
                 "tieredReplicants": {"_default_tier": 1}},
                {"type": "dropForever"},
            ],
        )  # fmt: skip

    def seed() -> None:
        druid_load("inventory_orders", [{"id": 1, "status": SECRET_VALUE}])
        keep("P100Y")

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("schema", ["druid"]): {},
            K("table", ["druid", "inventory_orders"]): {},
            K("column", ["druid", "inventory_orders", "__time"]): {"data_type": "TIMESTAMP"},
            K("column", ["druid", "inventory_orders", "id"]): {"data_type": "BIGINT"},
            K("column", ["druid", "inventory_orders", "status"]): {"data_type": "VARCHAR"},
            K("retention_rules", ["druid", "inventory_orders"]): {"rules": ANY},
        },
        mutate=lambda: keep("P50Y"),
        revert=lambda: keep("P100Y"),
        mutation=(K("retention_rules", ["druid", "inventory_orders"]), "modified"),
    )


# --- Pinot ------------------------------------------------------------------------------
def _pinot(_: Target) -> DiscoveryFixture:
    def drop() -> None:
        if "added" in pinot_admin("/tables")["tables"]:
            pinot_admin("/tables/added?type=offline", "DELETE")
            pinot_admin("/schemas/added", "DELETE")

    def seed() -> None:
        drop()
        pinot_table("inventory_orders", [("id", "INT"), ("status", "STRING")], ["status"])

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("schema", ["default"]): {},
            K("table", ["default", "inventory_orders"]): {},
            K("column", ["default", "inventory_orders", "id"]): {"data_type": "INT"},
            K("column", ["default", "inventory_orders", "status"]): {"data_type": "STRING"},
            K("index", ["default", "inventory_orders", "status:inverted"]): {"type": "inverted"},
        },
        mutate=lambda: pinot_table("added", [("a", "INT")], []),
        revert=drop,
        mutation=(K("table", ["default", "added"]), "added"),
    )  # fmt: skip


# --- JanusGraph -------------------------------------------------------------------------
_JANUS_SCHEMA = """
m = graph.openManagement()
if (m.getVertexLabel('person') == null) {
  person = m.makeVertexLabel('person').make()
  m.makeEdgeLabel('knows').multiplicity(org.janusgraph.core.Multiplicity.MULTI).make()
  email = m.makePropertyKey('email').dataType(String.class).make()
  m.buildIndex('byEmail', org.apache.tinkerpop.gremlin.structure.Vertex.class)
      .addKey(email).unique().buildCompositeIndex()
  m.commit()
} else { m.rollback() }
"""


def _janusgraph(_: Target) -> DiscoveryFixture:
    # A label cannot be dropped, so the change is a rename, which can be undone.
    def rename(old: str, new: str) -> None:
        janusgraph(
            f"m = graph.openManagement(); l = m.getVertexLabel('{old}'); "
            f"if (l != null) {{ m.changeName(l, '{new}') }}; m.commit()"
        )

    return DiscoveryFixture(
        seed=lambda: janusgraph(_JANUS_SCHEMA) and None,
        expected={
            K("database", ["graph"]): {},
            K("label", ["graph", "person"]): {},
            K("relationship_type", ["graph", "knows"]): {"multiplicity": "MULTI"},
            K("property", ["graph", "email"]): {"type": "String", "cardinality": "SINGLE"},
            K("index", ["graph", "byEmail"]): {"unique": True, "composite": True},
        },
        mutate=lambda: rename("person", "added"),
        revert=lambda: rename("added", "person"),
        mutation=(K("label", ["graph", "added"]), "added"),
    )  # fmt: skip


# --- H2 ---------------------------------------------------------------------------------
def _h2(_: Target) -> DiscoveryFixture:
    def run(*statements: str) -> None:
        with h2() as conn:
            for statement in statements:
                conn.execute(statement)

    def seed() -> None:
        run(
            "drop schema if exists inventory cascade",
            "create schema inventory",
            "create table inventory.items (id int primary key, code varchar(10) not null unique, "
            f"note varchar(40) default '{SECRET_VALUE}', qty int check (qty >= 0))",
            "create table inventory.orders (id int primary key, "
            "item int references inventory.items(id) on delete cascade)",
            "create index orders_item on inventory.orders (item, id)",
            "create view inventory.open_orders as select id from inventory.orders",
            "create sequence inventory.numbers increment by 5",
            "grant select on schema inventory to dbcl_ro",
        )

    at = "inventory"
    return DiscoveryFixture(
        seed=seed,
        expected={
            K("schema", [at]): {},
            K("table", [at, "items"]): {},
            K("column", [at, "items", "code"]): {"nullable": False, "length": 10},
            K("primary_key", [at, "items", "primary_key:id"]): {},
            K("unique", [at, "items", "unique:code"]): {},
            K("foreign_key", [at, "orders", "foreign_key:item"]): {"on_delete": "CASCADE"},
            K("index", [at, "orders", "orders_item"]): {"columns": ["item", "id"]},
            K("view", [at, "open_orders"]): {},
            K("sequence", [at, "numbers"]): {"increment": 5},
        },
        mutate=lambda: run("alter table inventory.items add column added int"),
        revert=lambda: run("alter table inventory.items drop column added"),
        mutation=(K("column", [at, "items", "added"]), "added"),
    )  # fmt: skip


# --- Aerospike --------------------------------------------------------------------------
def _aerospike(_: Target) -> DiscoveryFixture:
    def index(name: str, what: str) -> None:
        aerospike_command(f"sindex-create:ns=test;set=customers;indexname={name};indexdata={what}")

    def drop(name: str) -> None:
        with contextlib.suppress(Exception):
            aerospike_command(f"sindex-delete:ns=test;indexname={name}")

    def seed() -> None:
        drop("added")
        drop("by_id")
        time.sleep(1)
        index("by_id", "id,numeric")
        time.sleep(2)

    def mutate() -> None:
        index("added", "email,string")
        time.sleep(2)

    def revert() -> None:
        drop("added")
        time.sleep(2)

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("namespace", ["test"]): {"replication-factor": "1"},
            K("index", ["test", "by_id"]): {"bin": "id", "type": "numeric", "set": "customers"},
        },
        inferred={K("set", ["test", "customers"]): {}},
        mutate=mutate,
        revert=revert,
        mutation=(K("index", ["test", "added"]), "added"),
    )  # fmt: skip


# --- Memgraph ---------------------------------------------------------------------------
MEMGRAPH_SEED = [
    "MATCH (n:Person|City) DETACH DELETE n",
    "DROP INDEX ON :Person(last)",
    "DROP INDEX ON :Person(age)",  # left by an interrupted run
    "DROP TRIGGER stamp_city",
    "DROP CONSTRAINT ON (p:Person) ASSERT p.email IS UNIQUE",
    "CREATE CONSTRAINT ON (p:Person) ASSERT p.email IS UNIQUE",
    "CREATE INDEX ON :Person(last)",
    f"CREATE (:Person {{email: '{SECRET_VALUE}', last: 'B', age: 3}})"
    "-[:LIVES_IN {since: date('2020-01-01')}]->(:City {name: 'x'})",
    "CREATE TRIGGER stamp_city ON () CREATE AFTER COMMIT EXECUTE "
    "UNWIND createdVertices AS v SET v.seen = true",
]


def _memgraph(_: Target) -> DiscoveryFixture:
    db = "memgraph"

    def seed() -> None:
        for statement in MEMGRAPH_SEED:
            try:
                memgraph_run(statement)
            except Exception:
                if not statement.startswith("DROP"):  # nothing to drop the first time
                    raise

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("database", [db]): {},
            K("label", [db, "Person"]): {},
            K("relationship_type", [db, "LIVES_IN"]): {},
            K("constraint", [db, "unique", "Person", "email"]): {"properties": ["email"]},
            K("index", [db, "label+property", "Person", "last"]): {"properties": ["last"]},
            K("trigger", [db, "stamp_city"]): {"source_sha256": ANY},
        },
        inferred={
            K("property", [db, "label", "Person", "age"]): {"types": ["INTEGER"]},
            K("property", [db, "relationship_type", "LIVES_IN", "since"]): {"types": ["DATE"]},
            K("relationship_pattern", [db, "LIVES_IN", "Person", "City"]): {"to": "City"},
        },
        mutate=lambda: memgraph_run("CREATE INDEX ON :Person(age)"),
        revert=lambda: memgraph_run("DROP INDEX ON :Person(age)"),
        mutation=(K("index", [db, "label+property", "Person", "age"]), "added"),
    )


# --- ArangoDB ---------------------------------------------------------------------------
def _arangodb(_: Target) -> DiscoveryFixture:
    api = "/_db/conformance/_api"

    def index() -> None:
        body = {"type": "persistent", "fields": ["status", "at"], "sparse": True, "name": "status"}
        arango("POST", f"{api}/index?collection=orders", body)

    def seed() -> None:
        for path in (
            "/gharial/shop",
            "/view/search",
            "/collection/orders",
            "/collection/bought",
            "/analyzer/shop_text?force=true",
            "/aqlfunction/SHOP::TAX",
        ):
            with contextlib.suppress(OSError):  # HTTP 404: a new container
                arango("DELETE", api + path)
        rule = {
            "properties": {"status": {"type": "string"}},
            "required": ["status"],
        }
        arango(
            "POST",
            f"{api}/collection",
            {"name": "orders", "schema": {"rule": rule, "level": "strict", "message": "bad"}},
        )
        arango("POST", f"{api}/collection", {"name": "bought", "type": 3})
        index()
        arango(
            "POST",
            f"{api}/document/orders",
            {
                "status": SECRET_VALUE,
                "lines": [{"qty": 1}],
                "by_user": {"a@example.test": 1},
            },
        )
        properties = {"locale": "en", "case": "lower", "stopwords": []}
        arango(
            "POST",
            f"{api}/analyzer",
            {"name": "shop_text", "type": "text", "properties": properties},
        )
        links = {"orders": {"includeAllFields": True}}
        arango("POST", f"{api}/view", {"name": "search", "type": "arangosearch", "links": links})
        edge = {"collection": "bought", "from": ["customers"], "to": ["orders"]}
        arango("POST", f"{api}/gharial", {"name": "shop", "edgeDefinitions": [edge]})
        code = "function (x) { return x * 0.2; }"
        arango(
            "POST",
            f"{api}/aqlfunction",
            {"name": "SHOP::TAX", "code": code, "isDeterministic": True},
        )

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("database", ["conformance"]): {},
            K("collection", ["orders"]): {"type": "document", "schema.level": "strict"},
            K("collection", ["bought"]): {"type": "edge"},
            K("index", ["orders", "status"]): {
                "type": "persistent",
                "fields": ["status", "at"],
                "sparse": True,
                "unique": False,
            },
            K("view", ["search"]): {"type": "arangosearch", "links.orders": ANY},
            K("graph", ["shop"]): {"edge_definitions": ANY},
            K("analyzer", ["shop_text"]): {"type": "text", "properties.locale": "en"},
            K("function", ["SHOP::TAX"]): {"source_sha256": ANY, "deterministic": True},
        },
        inferred={
            K("field", ["orders", "status"]): {"types": ["string"]},
            K("field", ["orders", "lines[].qty"]): {"types": ["number"]},
            K("field", ["orders", "by_user.*"]): {"types": ["number"]},
        },
        mutate=lambda: arango("DELETE", f"{api}/index/orders/status"),
        revert=index,
        mutation=(K("index", ["orders", "status"]), "removed"),
    )


# --- InfluxDB ---------------------------------------------------------------------------
def _influxdb(_: Target) -> DiscoveryFixture:
    def bucket() -> dict[str, Any]:
        found: dict[str, Any] = influx("GET", "/api/v2/buckets?name=conformance")["buckets"][0]
        return found

    def retain(days: int) -> None:
        rule = {"type": "expire", "everySeconds": days * 86400, "shardGroupDurationSeconds": 86400}
        influx("PATCH", f"/api/v2/buckets/{bucket()['id']}", {"retentionRules": [rule]})

    def seed() -> None:
        retain(90)
        for task in influx("GET", "/api/v2/tasks?org=conformance")["tasks"]:
            influx("DELETE", f"/api/v2/tasks/{task['id']}")
        flux = (
            'option task = {name: "hourly", every: 1h}\n'
            'from(bucket: "conformance") |> range(start: -1h) |> mean() '
            '|> to(bucket: "conformance")'
        )
        influx("POST", "/api/v2/tasks", {"org": "conformance", "flux": flux, "status": "inactive"})
        influx_write(
            f'cpu,host=a,region=eu usage=1.5,n=3i,ok=true,msg="{SECRET_VALUE}",u=4u\n'
            'we\\ ird"${x},ho\\ st=a va\\ l=1'
        )

    name = "conformance"
    return DiscoveryFixture(
        seed=seed,
        expected={
            K("bucket", [name]): {"schema_type": "implicit", "retention": ANY},
            K("dbrp_mapping", [name, name, "autogen"]): {"virtual": True},
        },
        privileged={K("task", ["hourly"]): "Tasks appear only if"},
        inferred={
            K("measurement", [name, "cpu"]): {},
            K("tag", [name, "cpu", "host"]): {},
            K("field", [name, "cpu", "usage"]): {"types": ["float"]},
            K("field", [name, "cpu", "n"]): {"types": ["integer"]},
            K("field", [name, "cpu", "u"]): {"types": ["unsigned integer"]},
            K("field", [name, "cpu", "ok"]): {"types": ["boolean"]},
            K("field", [name, "cpu", "msg"]): {"types": ["string"]},
            K("tag", [name, 'we ird"${x}', "ho st"]): {},
            K("field", [name, 'we ird"${x}', "va l"]): {"types": ["float"]},
        },
        mutate=lambda: retain(60),
        revert=lambda: retain(90),
        mutation=(K("bucket", [name]), "modified"),
    )


# --- QuestDB ----------------------------------------------------------------------------
QUESTDB_SEED = [
    "drop materialized view if exists trades_1h", "drop view if exists top_trades",
    "drop table if exists trades", "drop table if exists plain",
    "create table trades (ts timestamp, sym symbol capacity 128 index, price double, "
    "qty decimal(18,3), book double[][], place geohash(8c), ip ipv4, note varchar) "
    "timestamp(ts) partition by day ttl 3 weeks wal dedup upsert keys(ts, sym)",
    "create table plain (id int, \"two words\" string)",
    "create materialized view trades_1h refresh immediate as "
    "(select ts, sym, avg(price) p from trades sample by 1h) partition by week ttl 8 weeks",
    "create view top_trades as (select sym, max(price) m from trades)",
]  # fmt: skip


def _questdb(target: Target) -> DiscoveryFixture:
    def run(*statements: str) -> None:
        with questdb_admin(target.port) as conn:
            for sql in statements:
                conn.execute(sql)

    def revert() -> None:
        with questdb_admin(target.port) as conn:
            columns = conn.execute("select \"column\" from table_columns('plain')").fetchall()
        if ("added",) in columns:
            run("alter table plain drop column added")

    return DiscoveryFixture(
        seed=lambda: run(*QUESTDB_SEED),
        expected={
            K("table", ["trades"]): {
                "designated_timestamp": "ts", "partition_by": "DAY", "wal": True,
                "deduplicated": True, "ttl": "3 WEEK",
            },
            K("table", ["plain"]): {"designated_timestamp": None, "partition_by": "NONE"},
            K("column", ["trades", "ts"]): {"type": "TIMESTAMP", "upsert_key": True},
            K("column", ["trades", "sym"]): {"type": "SYMBOL", "symbol_capacity": 128},
            K("column", ["trades", "qty"]): {"type": "DECIMAL(18,3)", "upsert_key": False},
            K("column", ["trades", "book"]): {"type": "DOUBLE[][]"},
            K("column", ["trades", "place"]): {"type": "GEOHASH(8c)"},
            K("column", ["plain", "two words"]): {"type": "STRING", "position": 2},
            K("index", ["trades", "sym"]): {"columns": ["sym"], "type": "BITMAP"},
            K("materialized_view", ["trades_1h"]): {
                "base_table": "trades", "refresh_type": "immediate", "partition_by": "WEEK",
                "ttl": "8 WEEK", "definition_sha256": ANY,
            },
            K("column", ["trades_1h", "p"]): {"type": "DOUBLE"},
            K("view", ["top_trades"]): {"definition_sha256": ANY},
            K("column", ["top_trades", "m"]): {"type": "DOUBLE"},
        },
        mutate=lambda: run("alter table plain add column added long"),
        revert=revert,
        mutation=(K("column", ["plain", "added"]), "added"),
    )  # fmt: skip


# --- Prometheus -------------------------------------------------------------------------
RULES = Path(__file__).parents[1] / "containers/init/prometheus/rules"


def _prometheus(target: Target) -> DiscoveryFixture:
    extra = RULES / "mutated.yml"

    def wait(present: bool) -> None:
        url = f"https://127.0.0.1:{target.port}/api/v1/rules"
        deadline = time.monotonic() + 30
        while present != any(
            g["name"] == "added" for g in http_admin(url, "GET")["data"]["groups"]
        ):
            if time.monotonic() > deadline:
                raise RuntimeError("Prometheus did not reload its rules")
            time.sleep(0.3)

    def mutate() -> None:
        extra.write_text("groups: [{name: added, rules: [{record: x, expr: vector(1)}]}]\n")
        extra.chmod(0o644)
        wait(True)

    def revert() -> None:
        extra.unlink(missing_ok=True)
        wait(False)

    # All versions read the same folder: this one may still hold what the last test changed.
    wait(extra.exists())
    seed = "/etc/prometheus/rules/seed.yml"
    return DiscoveryFixture(
        seed=revert,
        expected={
            K("rule_group", [seed, "shop"]): {"interval_s": 5, "limit": 10},
            K("recording_rule", [seed, "shop", "job:up:sum"]): {"expression_sha256": ANY},
            K("recording_rule", [seed, "customers", 'customers{"id": "7"}']): {},
            K("alerting_rule", [seed, "shop", "Down"]): {
                "for_s": 300, "keep_firing_for_s": 60, "labels": [["severity", "page"]],
            },
            K("scrape_job", ["self"]): {
                "scheme": "https", "scrape_interval": "2s", "target_sources": ["static_configs"],
            },
            K("configuration", ["global"]): {"evaluation_interval": "1s", "retention_time": ANY},
        },
        inferred={
            K("metric", ["prometheus_http_requests_total"]): {"types": ["counter"]},
            K("label", ["prometheus_http_requests_total", "handler"]): {},
            K("metric", ["customers"]): {"types": []},
            K("label", ["customers", "id"]): {},
        },
        mutate=mutate,
        revert=revert,
        mutation=(K("rule_group", ["/etc/prometheus/rules/mutated.yml", "added"]), "added"),
    )  # fmt: skip


# --- VictoriaMetrics --------------------------------------------------------------------
def _victoriametrics(target: Target) -> DiscoveryFixture:
    scrape = RULES.parents[1] / "victoriametrics/scrape.yml"
    original = scrape.read_text().partition("  - job_name: added")[0]

    def write(text: str) -> None:
        scrape.write_text(text)
        url = f"https://127.0.0.1:{target.port}"
        context = ssl.create_default_context(cadata=ca())
        credentials = base64.b64encode(f"dbcl_ro:{RO_PASSWORD}".encode()).decode()
        headers = {"Authorization": f"Basic {credentials}"}
        deadline = time.monotonic() + 30
        while True:
            for path in ("/-/reload", "/config"):
                request = urllib.request.Request(url + path, headers=headers)  # noqa: S310
                with urllib.request.urlopen(request, context=context, timeout=10) as answer:  # noqa: S310
                    body = answer.read().decode()
            if ("job_name: added" in body) == ("job_name: added" in text):
                return
            if time.monotonic() > deadline:
                raise RuntimeError("VictoriaMetrics did not reload its scrape jobs")
            time.sleep(0.5)

    added = '  - job_name: added\n    static_configs:\n      - targets: ["127.0.0.1:2"]\n'
    return DiscoveryFixture(
        seed=lambda: write(original),
        expected={
            K("scrape_job", ["self"]): {"target_sources": ["static_configs"]},
            K("configuration", ["global"]): {"retention_time": "30d"},
        },
        inferred={
            K("metric", ["customers"]): {},
            K("label", ["customers", "id"]): {},
        },
        mutate=lambda: write(original + added),
        revert=lambda: write(original),
        mutation=(K("scrape_job", ["added"]), "added"),
    )  # fmt: skip


# --- Solr -------------------------------------------------------------------------------
def _solr(target: Target) -> DiscoveryFixture:
    cloud = target.id == "solr-10.1"

    def schema(*commands: dict[str, Any]) -> None:
        for command in commands:
            solr(target.port, "/conformance/schema", command)

    def names(what: str, key: str) -> set[str]:
        found = solr(target.port, f"/conformance/schema/{what.lower()}")[what]
        return {f[key] for f in found}

    def drop() -> None:
        if "added" in names("fields", "name"):
            schema({"delete-field": {"name": "added"}})

    def seed() -> None:
        drop()
        if "title" not in names("fields", "name"):
            schema(
                {"add-field": {"name": "title", "type": "text_general", "required": False}},
                {"add-field": {"name": "title_sort", "type": "string", "docValues": True}},
                {"add-dynamic-field": {"name": "*_odd", "type": "pint", "stored": False}},
                {"add-copy-field": {"source": "title", "dest": "title_sort"}},
            )
        handler = {"name": "/shop", "class": "solr.SearchHandler", "defaults": {"x": SECRET_VALUE}}
        known = solr(target.port, "/conformance/config/overlay")["overlay"].get("requestHandler")
        if not known:
            solr(target.port, "/conformance/config", {"add-requesthandler": handler})
        if cloud:
            solr(
                target.port,
                "/admin/collections?action=CREATEALIAS&name=shop&collections=conformance",
            )

    name = "conformance"
    top: dict[str, dict[str, Any]] = (
        {
            K("collection", [name]): {
                "unique_key": "id", "router": "compositeId", "config_set": ANY, "shards": ANY,
            },
            K("alias", ["shop"]): {"collections": [name]},
        }
        if cloud
        else {K("core", [name]): {"unique_key": "id"}}
    )  # fmt: skip
    return DiscoveryFixture(
        seed=seed,
        expected={
            **top,
            K("field", [name, "title"]): {"type": "text_general"},
            K("field", [name, "title_sort"]): {"type": "string", "docValues": True},
            K("dynamic_field", [name, "*_odd"]): {"type": "pint", "stored": False},
            K("copy_field", [name, "title", "title_sort"]): {},
            K("field_type", [name, "text_general"]): {"class": "solr.TextField"},
            K("request_handler", [name, "/select"]): {"class": "solr.SearchHandler"},
            K("request_handler", [name, "/shop"]): {"configuration_sha256": ANY},
            K("update_chain", [name, "add-unknown-fields-to-the-schema"]): {"default": True},
        },
        mutate=lambda: schema({"add-field": {"name": "added", "type": "string"}}),
        revert=drop,
        mutation=(K("field", [name, "added"]), "added"),
    )


# --- Firebird ---------------------------------------------------------------------------
FIREBIRD_DROP = [
    "drop view open_orders", "drop trigger orders_bi", "drop trigger on_connect_log",
    "drop procedure big_orders", "drop function tax", "drop package shop", "drop table orders",
    "drop table products", "drop domain positive_int", "drop sequence order_ids",
    "drop exception too_big", "drop role clerk",
]  # fmt: skip
FIREBIRD_SEED = [
    "create domain positive_int as integer default 1 not null check (value > 0)",
    "create sequence order_ids start with 10 increment by 5",
    "create exception too_big 'The order is too big'",
    "create role clerk",
    "create table products (id bigint generated by default as identity primary key, "
    "sku varchar(40) character set ascii not null constraint products_sku unique, "
    "price numeric(12,2) constraint price_positive check (price >= 0), "
    "double_price computed by (price * 2), note blob sub_type text, made_at timestamp)",
    "comment on table products is 'Product catalog'",
    "create table orders (id integer not null constraint orders_pk primary key, "
    "product_id bigint constraint orders_product references products (id) on delete cascade, "
    "qty positive_int, status varchar(20) default 'new')",
    "create descending index orders_status on orders (status)",
    "create index orders_upper on orders computed by (upper(status))",
    "create view open_orders as select id, qty from orders where status = 'new'",
    "create trigger orders_bi for orders active before insert or update position 3 as begin "
    "if (new.qty > 1000) then exception too_big; end",
    "create trigger on_connect_log inactive on connect as begin end",
    "create procedure big_orders (least integer) returns (id integer) as begin "
    "for select id from orders where qty > :least into :id do suspend; end",
    "create function tax (amount numeric(12,2)) returns numeric(12,2) deterministic as begin "
    "return amount * 0.2; end",
    "create package shop as begin function one returns integer; end",
    "create package body shop as begin function one returns integer as begin return 1; end end",
    f"insert into products (sku, price) values ('{SECRET_VALUE}', 1)",  # noqa: S608
]


def _firebird(target: Target) -> DiscoveryFixture:
    def run(*statements: str, ignore: bool = False) -> None:
        import firebirdsql

        conn = firebird_admin(target.port)
        try:
            for sql in statements:
                try:
                    conn.cursor().execute(sql)
                    conn.commit()
                except firebirdsql.Error:
                    conn.rollback()
                    if not ignore:
                        raise
        finally:
            conn.close()

    def seed() -> None:
        run(*FIREBIRD_DROP, ignore=True)
        run(*FIREBIRD_SEED)

    return DiscoveryFixture(
        seed=seed,
        expected={
            K("database", ["database"]): {"character_set": "UTF8", "sql_dialect": 3},
            K("domain", ["POSITIVE_INT"]): {
                "data_type": "INTEGER", "nullable": False, "default": "default 1", "check": ANY,
            },
            K("table", ["PRODUCTS"]): {"persistence": "PERMANENT"},
            K("column", ["PRODUCTS", "ID"]): {"data_type": "BIGINT", "identity": "by default"},
            K("column", ["PRODUCTS", "SKU"]): {
                "data_type": "VARCHAR(40) CHARACTER SET ASCII", "nullable": False,
            },
            K("column", ["PRODUCTS", "PRICE"]): {"data_type": "NUMERIC(12,2)", "nullable": True},
            K("column", ["PRODUCTS", "DOUBLE_PRICE"]): {"computed": "(price * 2)"},
            K("column", ["PRODUCTS", "NOTE"]): {
                "data_type": "BLOB SUB_TYPE TEXT CHARACTER SET UTF8"
            },
            K("column", ["ORDERS", "QTY"]): {"domain": "POSITIVE_INT", "nullable": False},
            K("column", ["ORDERS", "STATUS"]): {"position": 4, "default": "default 'new'"},
            K("index", ["ORDERS", "ORDERS_STATUS"]): {
                "columns": ["STATUS"], "descending": True, "active": True, "unique": False,
            },
            K("index", ["ORDERS", "ORDERS_UPPER"]): {"expression": "(upper(status))"},
            K("primary_key", ["ORDERS", "ORDERS_PK"]): {"columns": ["ID"]},
            K("unique_constraint", ["PRODUCTS", "PRODUCTS_SKU"]): {"columns": ["SKU"]},
            K("check_constraint", ["PRODUCTS", "PRICE_POSITIVE"]): {
                "expression": "check (price >= 0)"
            },
            K("foreign_key", ["ORDERS", "ORDERS_PRODUCT"]): {
                "columns": ["PRODUCT_ID"], "references.table": "PRODUCTS",
                "references.columns": ["ID"], "on_delete": "CASCADE",
            },
            K("view", ["OPEN_ORDERS"]): {"source_sha256": ANY},
            K("trigger", ["ORDERS", "ORDERS_BI"]): {
                "timing": "BEFORE", "events": ["INSERT", "UPDATE"], "position": 3, "active": True,
            },
            K("trigger", ["ON_CONNECT_LOG"]): {"events": ["ON CONNECT"], "active": False},
            K("procedure", ["BIG_ORDERS"]): {
                "parameters": ["IN LEAST INTEGER", "OUT ID INTEGER"], "selectable": True,
            },
            K("function", ["TAX"]): {
                "parameters": ["IN AMOUNT NUMERIC(12,2)"], "returns": "NUMERIC(12,2)",
                "deterministic": True,
            },
            K("package", ["SHOP"]): {"source_sha256": ANY},
            K("sequence", ["ORDER_IDS"]): {"start": 10, "increment": 5},
            K("exception", ["TOO_BIG"]): {"message": "The order is too big"},
            K("role", ["CLERK"]): {},
        },
        mutate=lambda: run("alter table products add color varchar(10)"),
        revert=lambda: run("alter table products drop color"),
        mutation=(K("column", ["PRODUCTS", "COLOR"]), "added"),
    )  # fmt: skip


# --- Neo4j ------------------------------------------------------------------------------
NEO4J_SEED = [
    "MATCH (n:Person|City) DETACH DELETE n",
    "DROP CONSTRAINT person_email IF EXISTS",
    "DROP INDEX person_name IF EXISTS",
    "DROP INDEX lives_since IF EXISTS",
    "CREATE CONSTRAINT person_email FOR (p:Person) REQUIRE p.email IS UNIQUE",
    "CREATE INDEX person_name FOR (p:Person) ON (p.last, p.first)",
    "CREATE INDEX lives_since FOR ()-[l:LIVES_IN]-() ON (l.since)",
    f"CREATE (:Person {{email: '{SECRET_VALUE}', first: 'A', last: 'B', age: 3}})"
    "-[:LIVES_IN {since: date('2020-01-01')}]->(:City {name: 'x'})",
]


def _neo4j_exec(target: Target, *statements: str) -> None:
    import neo4j

    url = f"bolt://{HOST}:{target.port}"
    with neo4j.GraphDatabase.driver(url, auth=("neo4j", ADMIN_PASSWORD)) as driver:
        for statement in statements:
            driver.execute_query(statement)


def _neo4j(target: Target) -> DiscoveryFixture:
    db = "neo4j"
    return DiscoveryFixture(
        seed=lambda: _neo4j_exec(target, *NEO4J_SEED, "CALL db.awaitIndexes(60)"),
        expected={
            K("database", [db]): {},
            K("label", [db, "Person"]): {},
            K("relationship_type", [db, "LIVES_IN"]): {},
            K("constraint", [db, "person_email"]): {"on": ["Person"], "properties": ["email"]},
            K("index", [db, "person_name"]): {"type": "RANGE", "properties": ["last", "first"]},
            K("index", [db, "person_email"]): {"owning_constraint": "person_email"},
            K("index", [db, "lives_since"]): {"entity": "RELATIONSHIP", "on": ["LIVES_IN"]},
        },
        inferred={
            K("property", [db, "label", "Person", "age"]): {"types": ["INTEGER"]},
            K("property", [db, "relationship_type", "LIVES_IN", "since"]): {"types": ["DATE"]},
            K("relationship_pattern", [db, "LIVES_IN", "Person", "City"]): {"to": "City"},
        },
        mutate=lambda: _neo4j_exec(
            target,
            "CREATE INDEX person_age IF NOT EXISTS FOR (p:Person) ON (p.age)",
            "CALL db.awaitIndexes(60)",
        ),
        revert=lambda: _neo4j_exec(target, "DROP INDEX person_age IF EXISTS"),
        mutation=(K("index", [db, "person_age"]), "added"),
    )


# --- Cassandra and ScyllaDB -------------------------------------------------------------
CQL_SEED = [
    "DROP KEYSPACE IF EXISTS inventory",
    "CREATE KEYSPACE inventory WITH replication = "
    "{'class': 'NetworkTopologyStrategy', 'replication_factor': 1} AND durable_writes = true",
    "CREATE TYPE inventory.money (amount decimal, currency text)",
    """CREATE TABLE inventory.orders (
      customer uuid, at timestamp, id int, region text static, price frozen<money>,
      tags set<text>, status text, PRIMARY KEY ((customer), at, id))
      WITH CLUSTERING ORDER BY (at DESC, id ASC) AND default_time_to_live = 86400
      AND comment = 'Orders by customer'""",
    "CREATE INDEX orders_status ON inventory.orders (status)",
]
CQL_VIEW = """CREATE MATERIALIZED VIEW inventory.orders_by_id AS
  SELECT id, customer, at, status FROM inventory.orders
  WHERE id IS NOT NULL AND customer IS NOT NULL AND at IS NOT NULL
  PRIMARY KEY (id, customer, at)"""
CASSANDRA_FUNCTION = """CREATE FUNCTION inventory.twice(x int) RETURNS NULL ON NULL INPUT
  RETURNS int LANGUAGE java AS 'return x * 2;'"""


def _cql_exec(target: Target, *statements: str) -> None:
    from tests.conformance.targets import cql_admin

    assert target.port is not None
    with cql_admin(target.port) as cluster:
        session = cluster.connect()
        session.default_timeout = 60
        for statement in statements:
            session.execute(statement)


def _cql(target: Target) -> DiscoveryFixture:
    cassandra = target.adapter_id == "cassandra"
    # ScyllaDB 2025.1 has no views or indexes on tablet keyspaces, its default.
    seed = list(CQL_SEED)
    if not cassandra:
        seed[1] += " AND tablets = {'enabled': false}"
    seed.append(CQL_VIEW)
    table = ["inventory", "orders"]
    expected: dict[str, dict[str, Any]] = {
        K("keyspace", ["inventory"]): {"durable_writes": True, "replication": ANY},
        K("table", table): {
            "partition_key": ["customer"],
            "clustering_key": [{"column": "at", "order": "desc"}, {"column": "id", "order": "asc"}],
            "options.default_time_to_live": 86400,
            "options.compaction": ANY,
        },
        K("column", [*table, "region"]): {"kind": "static", "data_type": "text"},
        K("column", [*table, "price"]): {"data_type": "frozen<money>"},
        K("index", [*table, "orders_status"]): {"kind": "COMPOSITES"},
        K("materialized_view", ["inventory", "orders_by_id"]): {
            "base_table": "orders",
            "partition_key": ["id"],
        },
        K("user_type", ["inventory", "money"]): {
            "fields": [
                {"name": "amount", "data_type": "decimal"},
                {"name": "currency", "data_type": "text"},
            ]
        },
    }
    if cassandra:
        seed.append(CASSANDRA_FUNCTION)
        expected[K("function", ["inventory", "twice(int)"])] = {
            "language": "java",
            "body_sha256": ANY,
        }
    return DiscoveryFixture(
        seed=lambda: _cql_exec(target, *seed),
        expected=expected,
        mutate=lambda: _cql_exec(target, "ALTER TABLE inventory.orders WITH gc_grace_seconds = 99"),
        revert=lambda: _cql_exec(
            target, "ALTER TABLE inventory.orders WITH gc_grace_seconds = 864000"
        ),
        mutation=(K("table", table), "modified"),
    )


FACTORIES: dict[str, Callable[[Target], DiscoveryFixture]] = {
    "postgresql": _pg,
    "mysql": _mysql,
    "elasticsearch": _search,
    "opensearch": _search,
    "clickhouse": _clickhouse,
    "duckdb": _duckdb,
    "cockroachdb": _cockroach,
    "neo4j": _neo4j,
    "cassandra": _cql,
    "scylladb": _cql,
    "mariadb": _mariadb,
    "sqlite": _sqlite,
    "mongodb": _mongo,
    "redis": _redis,
    "valkey": _redis,
    "couchdb": _couchdb,
    "trino": _trino,
    "presto": _presto,
    "druid": _druid,
    "pinot": _pinot,
    "janusgraph": _janusgraph,
    "h2": _h2,
    "aerospike": _aerospike,
    "memgraph": _memgraph,
    "arangodb": _arangodb,
    "influxdb": _influxdb,
    "firebird": _firebird,
    "questdb": _questdb,
    "prometheus": _prometheus,
    "victoriametrics": _victoriametrics,
    "solr": _solr,
    "tidb": _tidb,
    "yugabytedb": _yugabyte,
    "timescaledb": _timescale,
}
