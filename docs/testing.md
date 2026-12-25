# Testing guide

## Principles

- Integration tests run against **real** PostgreSQL and Redis, with the real migrations and the
  real non-privileged application role, so row-level security is exercised exactly as in
  production. Nothing in the backend suite mocks the database.
- Mocked tests are never counted as evidence that a database connector works. From Phase 2, every
  connector must pass a shared conformance suite against real instances.
- Security properties have explicit tests (cross-tenant access, CSRF, session revocation, audit
  immutability, secret redaction, route protection).

## Backend (`backend/tests`)

Requires PostgreSQL and Redis (for example `docker compose up -d postgres redis`). The suite drops
and recreates `DBCL_TEST_DATABASE_URL` (its name must end in `_test`), applies all migrations, and
truncates tables between tests.

```bash
cd backend && uv run pytest -q
```

Unit tests only (no services needed):

```bash
cd backend && uv run pytest -q -m unit
```

| File | Covers |
|---|---|
| `test_unit_core.py` | UUIDv7, redaction patterns, password hashing, role/permission model, settings guards |
| `test_auth.py` | Registration, password policy, login, cookie flags, hashed storage, CSRF, logout, rate limiting, content-type enforcement |
| `test_organizations.py` | Organization lifecycle, membership rules, owner protections, permission denials (audited) |
| `test_projects.py` | Project CRUD, slugs, pagination, role matrix |
| `test_tenancy.py` | IDOR attempts on every org-scoped endpoint; RLS read/write isolation; application role privileges; no context leakage between transactions; append-only audit |
| `test_audit.py` | Audit trail content and access control, failed-login auditing without storing emails |
| `test_platform.py` | Problem-details errors, request ids, security headers, health/readiness, **every route is either explicitly public or requires authentication/permission** |
| `test_infra_integrations.py` | Redis rate limiter against real Redis; Celery task registration |
| `test_changes.py` | Change analysis end to end on the demo app: discovery, schema and application impact, inconclusive results, permissions, isolation |
| `test_compatibility_engine.py` | Matrix, scenario and expand-and-contract rules |
| `test_compatibility.py` | Reports end to end on the demo app: versions, permissions, isolation, deletion with scans |
| `test_assistant.py` | Retrieval, explanations, baseline, opt-in and the model boundary (stand-in; live test is opt-in and paid) |
| `test_passports.py` | Passport contents, hash, redaction, escaping and exports, on a real PostgreSQL database |
| `test_verification.py` | Comparisons, and a half-deployed then completed change on a real PostgreSQL database |
| `test_risk.py` | Verdict rules and estimates; an assessment from stored evidence, matching only identical statements |
| `test_experiments.py` | Experiments on a real PostgreSQL clone and SQLite copy: refusals, permissions, cancellation, cleanup; rehearsals with data contracts |
| `test_workload.py` | Recommendation and regression rules; capture, plan refusal, permissions and isolation on PostgreSQL |
| `test_contracts.py` | Verdicts and comparison; contracts end to end on PostgreSQL through the worker: versions, evidence report, permissions, isolation |
| `test_change_behaviour.py` | Lock, rewrite and refusal rules against real PostgreSQL, SQLite and (with `DBCL_TEST_MYSQL_URL` and `DBCL_TEST_MARIADB_URL`) MySQL and MariaDB |
| `test_connections.py` | Connections: encrypted secrets, validation, real connection tests, RBAC, tenancy |
| `test_source.py` | Repository registration against GitHub, end-to-end scans of `demo/` from a GitHub archive (served by a protocol-level fake that checks JWTs, token scoping and redirects), secret files absent from every table, query text stored only on opt-in, safe archive extraction, failures, retries (including rate limits), cancellation, GitHub App linking and private repositories, permissions, tenant isolation and RLS; plus a **live** scan of this repository through the real GitHub API (`DBCL_LIVE_GITHUB=1`, run in CI) |
| `test_graph_unit.py` | Name splitting and key-pattern overlap, resolution rules per family (exact, normalized, ambiguous, overlap, not found), certainty rules, column blast radius and path rules |
| `test_graph.py` | **Acceptance test:** creates the demonstration PostgreSQL schema and Redis keys (`scripts/demo_databases.py`), takes real snapshots, scans `demo/`, and checks the blast radius of `orders.status` against the expected components, certainties and services; resolution and evidence (including GitHub links); table blast radius, dependencies, paths and neighbourhoods; automatic follow-up builds, staleness, deletion with inputs; permissions, tenant isolation and RLS |
| `test_snapshots.py` | Snapshot jobs against a real PostgreSQL (and SQLite): capture, duplicate requests, cancel, retry with backoff, non-retryable failures, internal errors; explorer browsing/search/paging; versions, fingerprints and diffs after real DDL; cross-engine diff refusal; permissions; tenant isolation and RLS; secrets absent from jobs, snapshots and audit |

## Connectors (`connectors/tests`)

- `tests/unit`: SDK behaviour without databases (guards, policies, configs, registry, redaction).
- `tests/conformance`: one shared suite run against **real** instances of every claimed engine
  version (PostgreSQL 13–17, MySQL 8.0/8.4, MariaDB 10.11/11.4, CockroachDB 24.3/25.2,
  ClickHouse 24.8/25.8, Elasticsearch 8.17/9.1, OpenSearch 2.19/3.0, Neo4j 5.26/2025.10,
  Cassandra 4.1/5.0, ScyllaDB 2025.1, MongoDB 6.0/7.0/8.0,
  Redis 6.2/7.2/7.4, SQLite, DuckDB). Running all of them needs about 10 GB of memory and
  30 GB of images; `DBCL_CONFORMANCE_TARGETS=mariadb,duckdb` runs a subset:
  connection and version, TLS with a verified certificate and with a wrong CA, normalised and
  redacted authentication errors, connect and operation timeouts, reads, the adapter guard,
  server-side read-only enforcement with the guard bypassed, the permission probe, effective
  capabilities never exceeding declared ones, and engine traits (transactional DDL etc.).
  `test_discovery.py` seeds each engine with native objects and checks discovery (including
  objects only a privileged account sees, reported as limitations otherwise), sampled structure
  that holds no values, fingerprint stability and independence from options, snapshot
  reproducibility, diff detection of a real schema change and its revert, and progress and
  cancellation.
  `test_contracts.py` runs every data-contract rule type on each SQL engine.
  `test_workload.py` reads real statistics and plans on each SQL engine.
  `test_experiment.py` and `test_rehearsal.py` clone, change and drop a real PostgreSQL database.
  Each test records the capabilities it proves; the evidence drives the support matrix.

```bash
connectors/tests/containers/gen-certs.sh
```

```bash
docker compose -f connectors/tests/containers/compose.yml up -d --wait
```

```bash
cd connectors && uv run pytest
```

## Source analysis (`analysis/tests`)

No services needed. Parser, detector and SQL tests, plus a golden test that scans `demo/` and
compares every component and fact with `tests/golden/demo.json`. After an intended detector
change, regenerate it and review the diff:

```bash
cd analysis && uv run pytest -q
UPDATE_GOLDEN=1 uv run pytest -q tests/test_golden.py
```

## Frontend (`frontend/tests`)

Vitest + Testing Library, with the API mocked at the network level by MSW (the real API client,
including its CSRF middleware, runs in the tests).

```bash
cd frontend && pnpm test
```

## End-to-end smoke test

Against a running stack:

```bash
scripts/smoke-test.sh http://127.0.0.1:8080
```

CI runs it against a freshly built Docker Compose stack, with `SMOKE_GITHUB_REPO` set so that it
also scans this repository at the pushed commit through the real GitHub API.

## Not yet covered

- Browser end-to-end tests (Playwright) of the full UI are not automated in CI yet; each phase is
  walked through manually in a browser against the Compose stack, and the smoke test covers the
  API (including a snapshot captured by the real worker).
- No automated performance tests yet. Discovery scale was measured manually for Phase 3 (see
  the phase report); graph build and traversal time on a synthetic graph can be measured with
  `backend/scripts/bench_graph.py` (CI only checks that it runs; see
  [dependency-graph.md](dependency-graph.md#performance)); automated performance tests are planned with workload intelligence and
  benchmarks (Phases 9–10).

## Production drill

`python3 scripts/production_drill.py --build` starts the production stack under its own
Compose project on ports 8443 and 8081, checks the hardening, scales workers, scrapes
metrics, measures latency (reported, never judged), backs up, deletes the volumes, restores,
and removes everything. Set `DRILL_COMPOSE_OVERRIDE` to add a local override file.
