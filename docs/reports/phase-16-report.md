# Phase 16 report: additional database connectors

## 1. What was implemented

Six connectors, taking the platform from five to eleven. Each has a real connection with its
official or protocol-standard driver, TLS where the engine has it, a permission probe, metadata
discovery, fingerprints and diffs, declared capabilities and conformance tests.

| Connector | Driver | Verified against | Data contracts | Plans |
|---|---|---|---|---|
| MariaDB | PyMySQL | 10.11, 11.4 | yes | yes |
| CockroachDB | psycopg | 24.3, 25.2 | yes | no |
| DuckDB | duckdb | 2.0.1 | yes | no |
| ClickHouse | clickhouse-connect | 24.8, 25.8 | yes | no |
| Elasticsearch | elasticsearch | 8.17, 9.1 | no | no |
| OpenSearch | opensearch-py | 2.19, 3.0 | no | no |

The dependency graph matches code to the new SQL engines. The contracts page offers them.

## 2. Important files

- `connectors/.../relational/{mariadb,cockroachdb,cockroachdb_discovery,duckdb,duckdb_discovery}.py`
- `connectors/.../analytical/{clickhouse,clickhouse_discovery}.py`
- `connectors/.../search/{base,discovery,elasticsearch,opensearch}.py`
- `connectors/tests/conformance/{targets,discovery_fixtures}.py`, `tests/containers/`
- `docs/database-support-matrix.md` (generated)

## 3. Decisions

[ADR 0035](../architecture/adr/0035-derived-and-search-connectors.md).

## 4. Tests and results (local)

- Conformance, all engines together: 596 passed, 229 skipped (skips are tests that do not apply
  to an engine or capabilities it does not declare).
- Connector unit tests: 170 passed. Backend: 220 passed, 19 skipped. Frontend: 60 passed;
  typecheck, lint and build pass.
- Docker Compose smoke test passed with the new drivers in the backend image (checked before
  the last connector commit).

## 5. Real integrations verified

All eleven connectors against real server containers (DuckDB and SQLite against real files).
None of the new ones was tested against a managed cloud service or a multi-node cluster.

## 6. Not implemented

- **Microsoft SQL Server** (group 2): needs your approval to accept Microsoft's licence for the
  test server.
- **Group 3** (Oracle, Cassandra, ScyllaDB, Neo4j, DynamoDB, Snowflake, BigQuery) and the
  remaining databases. Snowflake and BigQuery need paid accounts.
- For the new engines: workload capture, change-impact analysis, compatibility and experiments.

## 7. Known limitations

- CockroachDB: functions, triggers and locality settings are not discovered.
- ClickHouse: only the engine name is kept for non-MergeTree tables; privileges from roles are
  not expanded. Reference contracts use `NOT IN`, because 24.8 rejects correlated subqueries.
- DuckDB: a file cannot be open for writing while DBChangeLab reads it, and the reverse.
- MariaDB: a SELECT-only account cannot see foreign-key delete and update rules.
- OpenSearch: discovering all indices needs read access to all indices (or limit the discovery
  to named ones); the probe cannot tell whether an account can write.

## 8. Security

See [security.md](../security.md). Search engines have no read-only mode, so the account's
privileges are the real protection there. DuckDB parses untrusted files inside the server
process. CockroachDB and Elasticsearch test images are under their vendors' own licences.

## 9. Next objectives (Phase 17, pending approval)

Cloud production hardening: deployment configuration, observability, backup and restore, secret
management, rate limiting and the known gaps in security.md. No paid infrastructure without
approval.

## 10. CI

Run 51773536968 (the last connector commit): nine jobs passed, including the Compose smoke test;
conformance failed with 592 passed, 4 failed. Cause: an older cleanup bug from Phase 10. On
PostgreSQL 13, `DROP DATABASE ... WITH (FORCE)` is refused to the non-superuser experiment
account while an autovacuum worker is in the disposable copy, so the copy was left behind and
later tests saw it. The cleanup now falls back to a plain `DROP DATABASE`, which cancels such
workers. The fallback is covered by a unit test with a stand-in; the race itself was not
reproduced on demand.

Run 51774846497 (commit 3ca7a6f, with that fix): all ten jobs passed. The smoke test passed on
its second attempt; the first got HTTP 503 from the live GitHub scan (the known anonymous rate
limit).
