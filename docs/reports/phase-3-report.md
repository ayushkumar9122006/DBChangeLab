# Phase 3 report — Database discovery and schema intelligence

- **Date:** 2026-12-10
- **Status:** Complete, awaiting review. Phase 4 has not been started.

## 1. What was implemented

| Phase 3 item | Delivered |
|---|---|
| Connection validation, version detection, permission detection | Built in Phase 2. Phase 3 adds discovery-specific permission handling: objects the account cannot see are reported as **limitations** in each snapshot (e.g. MySQL `SHOW VIEW`, routine, `TRIGGER` and `EVENT` privileges; PostgreSQL sequence values; Redis `FUNCTION LIST`), and effective capabilities lower discovery on MariaDB |
| Metadata discovery | `Session.discover()` in the SDK with progress, cancellation, a deadline and an object limit. Real implementations for all five engines, each in its own terms (below) |
| Universal metadata model (ADR 0017) | Flat list of `SchemaObject`s with engine-native kinds, stable keys, parent links, `catalog` vs `inferred` origin, and `definition` / `details` / `statistics` sections. Source text kept in details; its SHA-256 in the definition |
| Schema snapshots (ADR 0019) | Background job (ADR 0018) captures a snapshot. Snapshots are stored immutably and versioned per connection, one JSONB row per object, with RLS. Each records engine/server version, options, canonicalization rules, warnings and limitations |
| Fingerprints | `sha256/dbcl-canonical-v1` over catalog objects' canonical definitions. Independent of options (statistics, source, sampling) and proven stable and reproducible on every verified version |
| Schema diff | Key-matched diff with dotted attribute paths and a structural flag. Done in SQL with a JSONB prefilter and then by the SDK. Works within a connection or across connections of the same engine (e.g. staging vs production). Different engines are refused |
| Database explorer | API: roots, children by `parent_key`, name search, kind filter, cursor paging, object detail. UI: lazy tree, search, detail with the three sections and an *inferred* badge |
| Capability matrix | Adapter catalogue now carries, per capability, the engine versions on which conformance tests confirmed the declared level (`verified_on`). New Capability Matrix page with limitations and conditions per cell |
| Background jobs (spec part 14) | `background_jobs` table. Job state is held there; Celery is transport only. Covers progress, heartbeat, stale takeover, cancellation, retry with exponential backoff for retryable errors, one active job per connection, internal errors failing the job, and a jobs API |
| Frontend | Database Explorer, Schema Intelligence (history with fingerprints, changed/unchanged per version, compare with filters and attribute before/after, delete), Capability Matrix, capture with live progress and cancel, links from the connection page; overview updated |

Per-engine discovery:

| Engine | Objects (kinds) | How |
|---|---|---|
| PostgreSQL 13–17 | database, schema, extension, enum, domain, composite/range type, table, partitioned table (with partition bounds), view, materialized view, foreign table, column, index, primary key, unique / foreign key / check / exclusion constraint, sequence (owned-by, identity), function, procedure, aggregate, window function, trigger, policy, event trigger | `pg_catalog` in one `REPEATABLE READ READ ONLY` transaction; server `pg_get_*def` renderings; extension members collapsed into the extension |
| MySQL 8.0 / 8.4 | database, table (partitioning), system view, view, column, index (PK/unique as indexes), foreign key, check constraint, procedure, function (parameters), trigger, event | `information_schema`; privilege gaps reported; consistency limitation stated. MariaDB refused (not verified) |
| SQLite | database (encoding; pragmas as details), table, virtual / shadow table, view, column (incl. generated/hidden), index (partial, expression), foreign key, trigger | `sqlite_schema` + pragmas in one read transaction; requires SQLite ≥ 3.37 |
| MongoDB 6.0–8.0 | database, collection, capped / time-series collection, view, index (ordered keys, options), validator, and **inferred** field structure (paths, BSON types, frequency) | `listCollections`, `listIndexes`, `dbStats`, `$collStats`, bounded `$sample`; values never kept; data-like field names generalised |
| Redis 6.2–7.4 | server (maxmemory policy, persistence), module, keyspace, function library (7.0+), and **inferred** key patterns (type, TTL presence, memory) | `INFO`, `FUNCTION LIST`, bounded `SCAN` + pipelined `TYPE`/`PTTL`/`MEMORY USAGE`; data-like key segments become `*` |

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/metadata.py`, `sdk/schema_diff.py`: model, canonical JSON, fingerprint, builder, monitor, diff
- `connectors/src/dbchangelab_connectors/{relational,document,key_value}/*_discovery.py`: per-engine discovery
- `connectors/tests/conformance/test_discovery.py`, `discovery_fixtures.py`: discovery conformance
- `backend/app/jobs/`: job model, service, dispatcher, runner, Celery task, API
- `backend/app/snapshots/`: storage, explorer and diff service, executor, API
- `backend/alembic/versions/0004_jobs_and_schema_snapshots.py`
- `frontend/src/features/schemas/`: explorer, schema intelligence, capability matrix
- `docs/architecture/adr/0017…0019`

## 3. Architecture decisions

- **ADR 0017**: universal metadata model. Engine-native kinds, three attribute sections, and canonical fingerprints over catalog objects only. No rename guessing. Fingerprints are comparable within an engine major version.
- **ADR 0018**: job state lives in PostgreSQL, enqueued after commit. Uses heartbeats, cancel checkpoints, and retries only for errors the adapter marks retryable.
- **ADR 0019**: snapshots in PostgreSQL, one JSONB row per object. Diffs use a SQL prefilter. An object limit applies, and incomplete snapshots are flagged.
- The fingerprint ignores statistics and inferred objects, so sampling or table growth never changes it.
- Discovery runs on the existing connector thread pool in the worker. No new service was introduced.

## 4. Tests executed and results

| Suite | Result |
|---|---|
| Connector conformance (13 real containers: PostgreSQL 13–17, MySQL 8.0/8.4, MongoDB 6.0/7.0/8.0, Redis 6.2/7.2/7.4, plus SQLite) | **301 passed, 21 skipped**. Skips are not-applicable cases: SQLite TLS/auth/network; sampling on engines without sampling; Redis functions before 7.0 |
| Connector unit tests | **98 passed**; ruff, ruff format, mypy strict clean |
| Backend (real PostgreSQL + Redis; snapshot jobs run against a real external PostgreSQL with a read-only role, and SQLite) | **107 passed**; ruff, format, mypy strict, import-linter (3 contracts) clean. Migration downgrade → upgrade → `alembic check`: no drift. OpenAPI regenerated and stable |
| Frontend | **25 tests passed**; typecheck, lint, production build OK |
| Docker Compose smoke test | Images rebuilt, stack healthy. The smoke test now captures a snapshot **through the real Celery worker**, polls the job, and checks engine, fingerprint, browsable objects and password absence: **OK** |
| Browser walkthrough (Playwright, real stack) | Captured v1 of a seeded PostgreSQL database and browsed `shop.orders.total`. Ran real DDL (dropped a view, added a column, widened `numeric(10,2)` → `numeric(12,2)`, added a comment) and captured v2. The diff showed 1 added, 4 removed, 2 modified (the comment change flagged non-structural), with before/after values. Capability matrix rendered. No console errors |
| Secret scanning | gitleaks on the staged change: no leaks; CI secret scan passed |

Bugs found and fixed by these tests:

- The Celery worker did not load all ORM models, so foreign keys to `users` could not resolve and jobs stayed queued. Found by the extended smoke test, fixed, and covered by a regression test.
- Unexpected executor errors left jobs queued. They now fail with `internal_error` (tested).
- PostgreSQL 14+ implicit multirange constructors caused fingerprint drift between captures, so they are excluded.
- MySQL `information_schema` returned upper-case column keys, and the routine-privilege check was too lenient. Both fixed.

Scale check (manual, not a benchmark): PostgreSQL 16 conformance container, 2,000 tables × 10 columns + PK + 1 index = **28,003 objects**. Discovery took 6.6 s cold, then 2.2 s and 2.4 s warm. A self-diff in the SDK took 1.2 s. Peak RSS was 178 MB, on 4 vCPUs. Storing that snapshot in the backend was not timed.

## 5. Real integrations verified

| Engine | Versions | metadata.discovery | metadata.sampling | schema.snapshot | schema.fingerprint | schema.diff |
|---|---|---|---|---|---|---|
| PostgreSQL | 13, 14, 15, 16, 17 | supported | unsupported (not needed: full catalog) | supported | supported | supported |
| MySQL | 8.0, 8.4 | partial (privileges) | unsupported | partial (privileges; no consistent snapshot) | supported | supported |
| SQLite | 3.53.1 | supported | unsupported (not needed: full catalog) | supported | supported | supported |
| MongoDB | 6.0, 7.0, 8.0 | supported | supported | partial (no consistent snapshot) | supported | supported |
| Redis | 6.2, 7.2, 7.4 | partial | supported | partial | partial (inferred patterns are excluded) | supported |

Every level above was confirmed by the conformance suite on every listed version. The table is generated into `docs/database-support-matrix.md` and `verified.json`. No mocked test was counted as evidence.

## 6. Not implemented (by design for this phase)

- Scheduled or periodic snapshots and drift alerts.
- Rename detection: a rename shows as removed plus added.
- Snapshot export and retention policies.
- MariaDB discovery.
- Dependency analysis (Phase 5) and change impact (Phase 6) on top of snapshots.
- Automated performance tests.
- Playwright tests in CI.

## 7. Known limitations

- **MySQL and MongoDB:** the catalog cannot be read in one consistent snapshot. Each snapshot says so.
- **MySQL privileges:** objects the account lacks privileges for are absent, and listed as limitations.
- **Inferred structure (MongoDB fields, Redis key patterns):** comes from bounded samples. It can miss rare shapes, and it is not fingerprinted.
- **Version rendering:** engine-rendered text such as view definitions can differ between major versions. Compare fingerprints within the same major version.
- **Large objects:** source text over 100,000 characters is clipped in details, but still fingerprinted in full.
- **Object limit:** snapshots stop at 200,000 objects and are marked incomplete.
- **Hung drivers:** if a driver ignores its own timeouts, the worker stops waiting after the hard deadline. The driver thread may linger until the connection times out.
- **SQLite:** stays disabled in the default Compose setup (no allowed directories).
- **CI:** `verified.json` is regenerated in CI from evidence; the committed copy reflects the last local run.

## 8. Security notes

- Discovery is read-only, using the Phase 2 session layers.
- Snapshots contain metadata only; sampled values are never stored, and conformance asserts that a seeded secret is absent.
- Credentials are decrypted only inside the worker run, and adapter messages are redacted before they are stored.
- New tables have forced RLS and same-organization triggers.
- New permissions: `schema.snapshot` (analyst+) and `schema.delete` (maintainer+). Capture, cancel and delete are audited, and capture is rate limited.
- Backend tests assert the password is absent from jobs, snapshots, objects and audit rows.

## 9. Next objectives (Phase 4, pending approval)

Application source analysis and GitHub integration: repository connection with least-privilege GitHub App access, and source scanning to find database usage (ORM models, queries, migrations). This feeds the Phase 5 dependency graph, which links code to the snapshot objects introduced here.

## 10. CI

GitHub Actions run 48494041660 on commit `2954f0a`: all 8 jobs passed — Connectors SDK (3.12, 3.13),
Connector conformance against real databases, Backend (3.12, 3.13), Frontend, dependency and secret
scanning, Docker Compose smoke test (which now captures a snapshot through the real worker).
