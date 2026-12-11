"""Create the Demo Shop's databases from the demo's own migrations (demonstration data only).

PostgreSQL: runs the orders-api Alembic migrations (``demo/orders-api/migrations``) and the
storefront Prisma migration (``demo/storefront/prisma/migrations``) unchanged, so the schema
is exactly what the demo code was written against. Redis: writes a few keys in the shapes
the demo code uses. MongoDB (optional): creates the demo's collections with one document.

Usage (the PostgreSQL database must exist and be empty)::

    uv run python scripts/demo_databases.py \\
        --postgres postgresql://user:pass@localhost:5432/demo_shop \\
        --redis redis://localhost:6379/3 [--mongo mongodb://localhost:27017]

Never point this at a database that holds anything else: it creates tables and keys.
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path
from typing import Any

DEMO = Path(__file__).resolve().parents[1] / "demo"
ALEMBIC_VERSIONS = DEMO / "orders-api" / "migrations" / "versions"
PRISMA_MIGRATIONS = DEMO / "storefront" / "prisma" / "migrations"

# Keys in the shapes the demo code reads and writes (see demo/*/app and demo/*/src).
REDIS_KEYS: dict[str, tuple[str, Any]] = {
    "order:1001": ("string", '{"id": 1001, "status": "pending", "total": "19.90"}'),
    "ratelimit:orders:7": ("string", "3"),
    "stats:pending_orders": ("string", "12"),
    "cart:9f2c41": ("hash", {"DEMO-SKU-1": "2"}),
    "checkout:9f2c41:status": ("string", "done"),
    "catalogue:all": ("string", "[]"),
}


def _load(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(f"demo_migration_{path.stem}", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _alembic_chain() -> list[Any]:
    modules = [_load(p) for p in sorted(ALEMBIC_VERSIONS.glob("*.py"))]
    by_parent = {m.down_revision: m for m in modules}
    chain, current = [], None
    while current in by_parent:
        module = by_parent[current]
        chain.append(module)
        current = module.revision
    if len(chain) != len(modules):
        raise RuntimeError("the demo's Alembic revisions do not form one chain")
    return chain


def create_postgres(url: str) -> list[str]:
    """Apply the demo migrations to an empty database. Returns what was applied."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect, text

    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url.removeprefix("postgresql://")
    engine = create_engine(url)
    applied: list[str] = []
    try:
        with engine.begin() as conn:
            if inspect(conn).get_table_names():
                raise RuntimeError("the demo PostgreSQL database is not empty")
            context = MigrationContext.configure(conn)
            with Operations.context(context):
                for module in _alembic_chain():
                    module.upgrade()
                    applied.append(f"alembic {module.revision}")
            for migration in sorted(PRISMA_MIGRATIONS.glob("*/migration.sql")):
                for statement in migration.read_text().split(";"):
                    sql = "\n".join(
                        line
                        for line in statement.splitlines()
                        if not line.strip().startswith("--")
                    ).strip()
                    if sql:
                        conn.execute(text(sql))
                applied.append(f"prisma {migration.parent.name}")
    finally:
        engine.dispose()
    return applied


def create_redis(url: str) -> list[str]:
    import redis

    client = redis.Redis.from_url(url)
    try:
        for key, (kind, value) in REDIS_KEYS.items():
            if kind == "hash":
                client.hset(key, mapping=value)
            else:
                client.set(key, value)
            client.expire(key, 86400)
    finally:
        client.close()
    return sorted(REDIS_KEYS)


def create_mongo(url: str) -> list[str]:
    from pymongo import MongoClient

    client: MongoClient[dict[str, Any]] = MongoClient(
        url, serverSelectionTimeoutMS=5000
    )
    try:
        db = client["demo_shop"]
        db["activity_events"].insert_one({"type": "order_created", "order_id": 1001,
                                          "customer_id": 7, "demo": True})  # fmt: skip
        db["product_reviews"].insert_one({"sku": "DEMO-SKU-1", "rating": 5, "approved": True,
                                          "demo": True})  # fmt: skip
    finally:
        client.close()
    return ["demo_shop.activity_events", "demo_shop.product_reviews"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--postgres", required=True)
    parser.add_argument("--redis")
    parser.add_argument("--mongo")
    args = parser.parse_args(argv)
    for item in create_postgres(args.postgres):
        print(f"postgres: {item}")
    if args.redis:
        print(f"redis: {len(create_redis(args.redis))} demo keys")
    if args.mongo:
        print(f"mongo: {', '.join(create_mongo(args.mongo))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
