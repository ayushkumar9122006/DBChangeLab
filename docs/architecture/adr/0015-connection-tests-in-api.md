# ADR 0015: Connection tests run in the API process, outside any request transaction

- **Status:** Accepted (Phase 2, 2026-12-10)

## Decision

Connection tests are interactive (a user waits for the answer), so they run synchronously in the
API, on a bounded thread pool (`DBCL_CONNECTION_TEST_CONCURRENCY`) with an overall deadline
(`DBCL_CONNECTION_TEST_TIMEOUT_S`), plus driver-level connect/operation timeouts and per-org and
per-user rate limits.

The endpoints that contact an external database do **not** use the request-scoped transaction:
authorization, loading and decryption happen in a short transaction, the external call happens
with no internal transaction open, and the result is stored in a second short transaction. This
avoids idle-in-transaction sessions on the metadata database while a remote server is slow
(SQLAlchemy forbids committing mid-way inside the request transaction, so this is structural).

## Consequences

Long-running adapter work (discovery, snapshots, experiments) will run in Celery workers from
Phase 3 onward; only short, bounded operations run in the API.
