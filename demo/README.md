# DBChangeLab demonstration application

> **Demonstration data only.** Everything under `demo/` is a fictional shop ("Demo Shop")
> built to exercise DBChangeLab. It contains no real customer information, and its names,
> e-mail addresses and amounts are invented.

The demo shows how one product touches several database technologies:

| Service | Language | Stack | Databases |
|---|---|---|---|
| `orders-api/` | Python | FastAPI, SQLAlchemy, Alembic, Celery, redis-py, PyMongo | PostgreSQL (orders, customers), Redis (cache, rate limits), MongoDB (activity events) |
| `storefront/` | TypeScript | Express, Prisma, ioredis, MongoDB driver, BullMQ | PostgreSQL (catalogue, via Prisma), Redis (sessions, carts, queue), MongoDB (reviews) |

Both services share the PostgreSQL database: `orders-api` owns `customers`, `orders` and
`order_items` through Alembic migrations, and `storefront` owns `products` and
`inventory` through Prisma migrations, while also reading `orders`.

## Status in this phase

Phase 4 uses this source tree as the **golden fixture** of the source analyser: the expected
scan result is checked in at `analysis/tests/golden/demo.json` and compared in CI. The
services are written to be realistic and syntactically valid. The containers, seed data,
workload generator, frontend and the risky migration used for the end-to-end story arrive in
the later phases that need them (impact analysis, experiments, Change Passport). This README
will say so when they do.
