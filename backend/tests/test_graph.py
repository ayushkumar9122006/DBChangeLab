"""Dependency graph: build from a real scan and real snapshots, evidence, blast radius.

The demo application (``demo/``) is scanned through the fake GitHub of ``test_source``. Its
databases are created for real from the demo's own migrations (``scripts/demo_databases.py``)
in the test PostgreSQL server and the test Redis, and snapshotted with the real adapters.
MongoDB is not part of this test: the demo's collections must therefore appear as "not
found", never as confirmed objects.

The acceptance test compares the blast radius of the demo change (``orders.status``) with
a set derived by hand from the demo source (see the comments at ``EXPECTED``).
"""

from __future__ import annotations

import importlib.util
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import redis.asyncio as aioredis
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.jobs.runner import execute_job
from tests.conftest import EXT_PASSWORD, EXT_ROLE, PG_CONFIG, TEST_DB_URL, TEST_REDIS_URL
from tests.test_connections import _member
from tests.test_source import SHA, _add, fake, src  # noqa: F401  (pytest fixtures)

ROOT = Path(__file__).resolve().parents[2]
DEMO_DB = "dbcl_demo_shop"
DEMO_REDIS_DB = 13

_spec = importlib.util.spec_from_file_location(
    "demo_databases", ROOT / "scripts" / "demo_databases.py"
)
assert _spec and _spec.loader
demo_databases = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(demo_databases)

# Expected blast radius of a change to orders.status, derived by reading demo/:
#   (category, kind, label) -> certainty
EXPECTED = {
    # orders-api/app/main.py: CUSTOMER_TOTALS is literal SQL with "WHERE o.status = 'paid'".
    ("component", "endpoint", "GET /customers/top"): "confirmed",
    # main.py: literal "UPDATE orders SET status = 'cancelled' WHERE ... status = 'pending'".
    ("component", "endpoint", "POST /orders/{order_id}/cancel"): "confirmed",
    # storefront/db/reports.sql, BestSellers: "WHERE o.status = 'paid'" (a SQL file).
    ("code", "file", "reports.sql"): "confirmed",
    # orders-api/app/models.py: class Order maps "orders" and declares the status column.
    ("component", "orm_model", "Order"): "confirmed",
    # orders-api/migrations/versions/0001: create_table("orders", ..., Column("status")).
    ("component", "migration", "0001_customers_orders.py"): "confirmed",
    # tasks.py: update(Order).where(Order.status == "pending") and delete(Order).where(
    # Order.status == "expired"): the column is named through the ORM model (inferred).
    ("component", "job", "orders.expire_pending"): "inferred",
    ("component", "job", "orders.purge_activity"): "inferred",
    # main.py: select(Order) and session.add(Order(...)) load or write whole rows through
    # the ORM; whether status is involved is not stated (uncertain). POST /orders also
    # enqueues send_receipt, which loads an Order with session.get (uncertain).
    ("component", "endpoint", "GET /orders/{order_id}"): "uncertain",
    ("component", "endpoint", "POST /orders"): "uncertain",
    ("component", "job", "orders.send_receipt"): "uncertain",
    # Services containing that code (inferred from their manifests).
    ("service", "service", "orders-api"): "inferred",
    ("service", "service", "storefront"): "inferred",
}


def _sync_url(database: str) -> str:
    url = make_url(TEST_DB_URL).set(drivername="postgresql+psycopg", database=database)
    return url.render_as_string(hide_password=False)


@pytest.fixture(scope="module")
async def demo_databases_ready() -> AsyncIterator[None]:
    """The demo's PostgreSQL schema and Redis keys, created from the demo's migrations."""
    admin = create_async_engine(make_url(TEST_DB_URL).set(database="postgres"),
                                isolation_level="AUTOCOMMIT")  # fmt: skip
    async with admin.connect() as conn:
        await conn.execute(text(f'DROP DATABASE IF EXISTS "{DEMO_DB}" WITH (FORCE)'))
        await conn.execute(text(f'CREATE DATABASE "{DEMO_DB}"'))
    await admin.dispose()
    demo_databases.create_postgres(_sync_url(DEMO_DB))
    demo = create_async_engine(make_url(TEST_DB_URL).set(database=DEMO_DB),
                               isolation_level="AUTOCOMMIT")  # fmt: skip
    async with demo.connect() as conn:
        await conn.execute(text(f"GRANT SELECT ON ALL TABLES IN SCHEMA public TO {EXT_ROLE}"))
    await demo.dispose()
    redis_url = TEST_REDIS_URL.rsplit("/", 1)[0] + f"/{DEMO_REDIS_DB}"
    client = aioredis.Redis.from_url(redis_url)
    await client.flushdb()
    await client.aclose()
    demo_databases.create_redis(redis_url)
    yield


async def _run(app: Any, job_id: str, org_id: str) -> Any:
    return await execute_job(
        app.state.database, app.state.vault, app.state.connector_runtime,
        uuid.UUID(job_id), uuid.UUID(org_id),
    )  # fmt: skip


async def _run_all(app: Any, job: dict[str, Any]) -> list[uuid.UUID]:
    """Run a job and every follow-up job it queues; return the follow-ups."""
    outcome = await _run(app, job["id"], job["org_id"])
    assert outcome.retry_in is None
    follow = list(outcome.follow_up)
    done = []
    while follow:
        job_id, org_id = follow.pop(0)
        done.append(job_id)
        more = await _run(app, str(job_id), str(org_id))
        follow.extend(more.follow_up)
    return done


@pytest.fixture
async def demo(
    src: dict[str, Any],  # noqa: F811
    demo_databases_ready: None,
) -> dict[str, Any]:
    s = src
    owner = s["owner"]
    base = f"{s['project_url']}/connections"
    pg = await owner.post(base, json={
        "name": "demo-shop-postgres", "adapter_id": "postgresql", "environment": "development",
        "config": {**PG_CONFIG, "database": DEMO_DB}, "secrets": {"password": EXT_PASSWORD},
    })  # fmt: skip
    assert pg.status_code == 201, pg.text
    host = make_url(TEST_DB_URL).host or "localhost"
    rd = await owner.post(base, json={
        "name": "demo-shop-redis", "adapter_id": "redis", "environment": "development",
        "config": {"host": host, "port": 6379, "db": DEMO_REDIS_DB, "tls": False},
    })  # fmt: skip
    assert rd.status_code == 201, rd.text
    builds: list[uuid.UUID] = []
    for conn in (pg.json(), rd.json()):
        resp = await owner.post(f"{base}/{conn['id']}/snapshots", json=None)
        assert resp.status_code == 202, resp.text
        builds += await _run_all(s["app"], resp.json())
    repo = (await _add(s)).json()
    resp = await owner.post(f"{s['repos']}/{repo['id']}/scans", json=None)
    assert resp.status_code == 202, resp.text
    builds += await _run_all(s["app"], resp.json())
    out: dict[str, Any] = {**s, "pg": pg.json(), "redis": rd.json(), "repo": repo, "builds": builds,
            "graphs": f"{s['project_url']}/graphs"}  # fmt: skip
    return out


async def _find(d: dict[str, Any], graph: str, q: str, **params: Any) -> dict[str, Any]:
    resp = await d["owner"].get(f"{graph}/nodes", params={"q": q, **params})
    assert resp.status_code == 200, resp.text
    items = [n for n in resp.json()["items"] if n["label"] == q]
    assert len(items) == 1, (q, params, resp.json()["items"])
    return items[0]


async def test_graph_is_built_automatically_with_real_inputs(demo: dict[str, Any]) -> None:
    # Each snapshot and the scan queued a build; builds ran one after another.
    assert len(demo["builds"]) == 3
    latest = (await demo["owner"].get(f"{demo['graphs']}/latest")).json()
    assert latest["version"] == 3 and latest["stale"] is False
    assert {i["kind"] for i in latest["inputs"]} == {"source_scan", "schema_snapshot"}
    assert len(latest["inputs"]) == 3
    stats = latest["stats"]
    assert stats["nodes_by_kind"]["endpoint"] >= 10
    assert stats["nodes_by_kind"]["table"] == 5
    assert stats["edges_by_kind"]["enqueues"] == 2
    assert (
        stats["facts"]
        == stats["facts_resolved"]
        + stats["facts_ambiguous"]
        + stats["facts_not_found"]
        + stats["facts_unresolvable"]
    )
    listed = (await demo["owner"].get(demo["graphs"])).json()["items"]
    assert [g["version"] for g in listed] == [3, 2, 1]
    assert any("MongoDB fields" in item for item in latest["limitations"])


async def test_resolution_and_certainty(demo: dict[str, Any]) -> None:
    g = f"{demo['graphs']}/latest"
    orders = await _find(demo, g, "orders", kind="table")
    assert orders["status"] == "present" and orders["attributes"]["engine"] == "postgresql"
    # No MongoDB snapshot in the project: the demo's collections are not found, not guessed.
    reviews = await _find(demo, g, "product_reviews", kind="collection")
    assert reviews["status"] == "not_found" and reviews["layer"] == "database"
    assert "no snapshot" in reviews["attributes"]["reason"]
    # Redis key patterns sampled from the real Redis match the code's patterns (inferred).
    pattern = await _find(demo, g, "order:*", kind="key_pattern", status="present")
    detail = (await demo["owner"].get(f"{g}/nodes/{pattern['id']}")).json()
    readers = [e for e in detail["incoming"] if e["kind"] in ("reads", "writes", "deletes")]
    assert readers and {e["certainty"] for e in readers} == {"inferred"}

    # Literal SQL naming an existing table exactly: confirmed, with evidence and a link.
    cancel = await _find(demo, g, "POST /orders/{order_id}/cancel", kind="endpoint")
    node = (await demo["owner"].get(f"{g}/nodes/{cancel['id']}")).json()
    to_orders = next(e for e in node["outgoing"] if e["dst"] == orders["id"])
    assert to_orders["kind"] == "writes" and to_orders["certainty"] == "confirmed"
    edge = (await demo["owner"].get(f"{g}/edges/{to_orders['id']}")).json()
    ev = edge["evidence"][0]
    assert ev["type"] == "source_fact" and ev["data"]["path"] == "orders-api/app/main.py"
    assert ev["url"].startswith(
        f"https://github.test/acme/shop/blob/{SHA}/orders-api/app/main.py#L"
    )
    assert ev["data"]["resolution"] == "exact"
    assert "query" not in ev["data"]  # query text is never copied into the graph

    # Endpoint -> job through .delay(): an inferred enqueue edge with the call's location.
    create = await _find(demo, g, "POST /orders", kind="endpoint")
    node = (await demo["owner"].get(f"{g}/nodes/{create['id']}")).json()
    enq = next(e for e in node["outgoing"] if e["kind"] == "enqueues")
    edge = (await demo["owner"].get(f"{g}/edges/{enq['id']}")).json()
    assert edge["target"]["label"] == "orders.send_receipt" and edge["certainty"] == "inferred"
    assert edge["evidence"][0]["type"] == "call" and "#L46" in edge["evidence"][0]["url"]

    # Database structure from the catalog: confirmed containment and foreign keys.
    fk = await _find(demo, g, "orders_customer_id_fkey", kind="foreign_key")
    detail = (await demo["owner"].get(f"{g}/nodes/{fk['id']}")).json()
    refs = {demo_label["label"] for demo_label in detail["neighbours"]}
    assert "customers" in refs


async def test_blast_radius_of_demo_change_matches_expected(demo: dict[str, Any]) -> None:
    """Acceptance: blast radius of the demo change matches the expected component set, and
    the evidence of every edge on every path can be inspected."""
    g = f"{demo['graphs']}/latest"
    owner = demo["owner"]
    status_col = next(
        n
        for n in (await owner.get(f"{g}/nodes", params={"q": "status", "kind": "column"})).json()[
            "items"
        ]
        if n["attributes"]["object_key"] == "column:public/orders/status"
    )
    resp = await owner.get(f"{g}/nodes/{status_col['id']}/blast-radius")
    assert resp.status_code == 200, resp.text
    radius = resp.json()
    got = {
        (i["category"], i["node"]["kind"], i["node"]["label"]): i["certainty"]
        for i in radius["items"]
        if i["category"] in ("component", "code", "service")
    }
    assert got == EXPECTED
    # Nothing else in the database covers orders.status (no index or constraint on it).
    assert not [i for i in radius["items"] if i["category"] == "database_object"]
    assert any("without a known column list" in n for n in radius["notes"])

    # send_receipt reads orders itself (direct); the endpoint that enqueues it is reached
    # directly too, its own write being as certain as the path through the job.
    receipt = next(i for i in radius["items"] if i["node"]["label"] == "orders.send_receipt")
    assert receipt["direct"] is True
    # Every edge on every path has evidence that can be opened.
    seen: set[int] = set()
    for item in radius["items"]:
        assert item["path"], item
        assert item["certainty"] == min(
            (s["certainty"] for s in item["path"]),
            key={"confirmed": 3, "inferred": 2, "uncertain": 1}.__getitem__,
        )
        for step in item["path"]:
            if step["edge_id"] in seen:
                continue
            seen.add(step["edge_id"])
            edge = (await owner.get(f"{g}/edges/{step['edge_id']}")).json()
            assert edge["evidence"], edge
    # The code locations behind the direct edges are listed with links.
    queries = {(q["path"], q["certainty"]) for q in radius["queries"]}
    assert ("storefront/db/reports.sql", "confirmed") in queries
    assert ("orders-api/app/main.py", "confirmed") in queries
    assert all(q["url"].startswith("https://github.test/") for q in radius["queries"])


async def test_table_blast_radius_dependencies_and_paths(demo: dict[str, Any]) -> None:
    g = f"{demo['graphs']}/latest"
    owner = demo["owner"]
    customers = await _find(demo, g, "customers", kind="table")
    radius = (await owner.get(f"{g}/nodes/{customers['id']}/blast-radius")).json()
    db_objects = {i["node"]["label"] for i in radius["items"] if i["category"] == "database_object"}
    # Its columns, indexes, constraints, and the foreign key in orders that references it.
    assert {"email", "customers_pkey", "orders_customer_id_fkey"} <= db_objects
    labels = {i["node"]["label"] for i in radius["items"]}
    assert {"GET /customers/top", "GET /customers/{customer_id}", "Customer"} <= labels

    # Dependencies: POST /orders writes orders directly; reaches activity_events both
    # directly and through the job it enqueues.
    create = await _find(demo, g, "POST /orders", kind="endpoint")
    deps = (await owner.get(f"{g}/nodes/{create['id']}/dependencies")).json()
    by_label = {i["node"]["label"]: i for i in deps["items"]}
    assert by_label["orders"]["direct"] is True
    assert by_label["orders.send_receipt"]["path"][0]["kind"] == "enqueues"
    assert by_label["activity_events"]["node"]["status"] == "not_found"

    # A dependency path from the cancel endpoint to a column it uses.
    cancel = await _find(demo, g, "POST /orders/{order_id}/cancel", kind="endpoint")
    status_col = next(
        n
        for n in (await owner.get(f"{g}/nodes", params={"q": "status", "kind": "column"})).json()[
            "items"
        ]
        if n["attributes"]["object_key"] == "column:public/orders/status"
    )
    path = (
        await owner.get(f"{g}/path", params={"from": cancel["id"], "to": status_col["id"]})
    ).json()
    assert path["found"] and path["certainty"] == "confirmed" and len(path["steps"]) == 1
    none = (
        await owner.get(f"{g}/path", params={"from": status_col["id"], "to": cancel["id"]})
    ).json()
    assert none["found"] is False

    sub = (await owner.get(f"{g}/nodes/{cancel['id']}/neighbourhood", params={"depth": 2})).json()
    ids = {n["id"] for n in sub["nodes"]}
    assert cancel["id"] in ids and all(e["src"] in ids and e["dst"] in ids for e in sub["edges"])
    assert (
        await owner.get(f"{g}/nodes/{cancel['id']}/neighbourhood", params={"limit": 301})
    ).status_code == 422


async def test_permissions_isolation_and_lifecycle(
    demo: dict[str, Any], make_user: Any, owner_engine: AsyncEngine
) -> None:
    g = demo["graphs"]
    viewer = await _member(make_user, demo, "viewer@example.com", "viewer")
    assert (await viewer.get(f"{g}/latest")).status_code == 200
    assert (await viewer.post(f"{g}/build")).status_code == 403
    analyst = await _member(make_user, demo, "analyst@example.com", "analyst")
    resp = await analyst.post(f"{g}/build")
    assert resp.status_code == 202
    again = await analyst.post(f"{g}/build")
    assert again.json()["id"] == resp.json()["id"]  # one active build per project
    await _run_all(demo["app"], resp.json())

    other = await make_user("mallory@example.com")
    await other.create_org("Other")
    assert (await other.get(f"{g}/latest")).status_code in (403, 404)

    # A new snapshot makes the latest graph stale until it is rebuilt.
    conn = demo["redis"]
    snap = await demo["owner"].post(
        f"{demo['project_url']}/connections/{conn['id']}/snapshots", json=None
    )
    outcome = await _run(demo["app"], snap.json()["id"], snap.json()["org_id"])
    assert outcome.follow_up  # a rebuild was queued...
    assert (await demo["owner"].get(f"{g}/latest")).json()["stale"] is True
    for job_id, org_id in outcome.follow_up:
        await _run(demo["app"], str(job_id), str(org_id))
    assert (await demo["owner"].get(f"{g}/latest")).json()["stale"] is False

    # Deleting a repository deletes its scans and every graph built from them; graphs
    # built before the scan existed (from the snapshots alone) remain.
    before = (await demo["owner"].get(g)).json()["items"]
    resp = await demo["owner"].delete(f"{demo['repos']}/{demo['repo']['id']}")
    assert resp.status_code == 204, resp.text
    after = (await demo["owner"].get(g)).json()["items"]
    assert [x["version"] for x in after] == [2, 1] and len(before) > len(after)
    for graph in after:
        detail = (await demo["owner"].get(f"{g}/{graph['id']}")).json()
        assert {i["kind"] for i in detail["inputs"]} == {"schema_snapshot"}
    async with owner_engine.connect() as conn:
        orphans = await conn.scalar(text(
            "SELECT count(*) FROM graph_nodes n WHERE NOT EXISTS "
            "(SELECT 1 FROM dependency_graphs d WHERE d.id = n.graph_id)"
        ))  # fmt: skip
        app_nodes = await conn.scalar(
            text("SELECT count(*) FROM graph_nodes WHERE layer = 'application'")
        )
    assert orphans == 0 and app_nodes == 0


async def test_rls_hides_graphs_from_other_tenants(
    demo: dict[str, Any], owner_engine: AsyncEngine
) -> None:
    tables = ("dependency_graphs", "graph_nodes", "graph_edges", "graph_inputs", "source_calls")
    async with owner_engine.connect() as conn:
        assert all([await conn.scalar(text(f"SELECT count(*) FROM {t}")) for t in tables])
        await conn.execute(text("SET ROLE dbchangelab_app"))
        await conn.execute(text("SELECT set_config('app.current_org_id', :o, false)"),
                           {"o": str(uuid.uuid4())})  # fmt: skip
        counts = [await conn.scalar(text(f"SELECT count(*) FROM {t}")) for t in tables]
        await conn.execute(text("RESET ROLE"))
        await conn.rollback()
    assert counts == [0] * len(tables)
