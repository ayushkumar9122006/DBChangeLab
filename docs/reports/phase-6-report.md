# Phase 6 report: Migration intelligence and change impact

- **Date:** 2026-12-24
- **Status:** Complete, awaiting review. Phase 7 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62` (the branch assigned to this session, not the
  default branch).

## 1. What was implemented

| Item | Delivered |
|---|---|
| Migration discovery | Migrations from the latest scans, ordered into chains; multiple heads, missing parents, cycles and duplicate versions reported. |
| Static migration analysis | SQL (and proposed SQL), Alembic and Django migrations read into operations (analyser 0.6.0). Anything not understood is kept as `opaque`. Nothing is executed or imported. |
| Schema impact | Each operation checked against the latest snapshot, in order: applies, already applied, conflict, new object, unknown. Foreign keys and indexes that depend on dropped objects. |
| Application impact | Blast radius of every changed table and column from the Phase 5 graph, with code links. |
| Risk classification | Severity and confidence per finding; a risk level per analysis; `ran` / `partial` / `skipped` per check. Incomplete analyses are inconclusive, never "none". |
| Destructive change detection | Drops, truncates, data changes, renames, type narrowing and conversion, `NOT NULL` without default, constraints on existing data; lock, rewrite and refusal behaviour for PostgreSQL, MySQL and SQLite. |
| Recommendations | A fixed recommendation per finding, shown with the evidence used. |

Also: the **Change Impact Lab** page, and the capability `change.parse` is now declared (partial)
for PostgreSQL, MySQL and SQLite. See [migration-analysis.md](../migration-analysis.md).

## 2. Important files

- `analysis/src/dbchangelab_analysis/migrations/{model,lexer,sql,python,chains}.py`
- `backend/app/changes/{types,behaviour,schema,analyzer,impact,service,router,models,schemas}.py`
- `backend/alembic/versions/0007_change_analyses.py`
- Tests: `analysis/tests/test_migrations.py`, `backend/tests/{test_changes,test_change_behaviour}.py`,
  `frontend/tests/changes.test.tsx`
- `frontend/src/features/changes/`
- `scripts/smoke-test.sh`, `.github/workflows/ci.yml` (MySQL 8.4 service for the rule tests)
- `docs/database-support-matrix.md`: the "Migration analysis" row was edited by hand. The file
  is normally generated from conformance runs, which were not run locally.

## 3. Decisions

See [ADR 0025](../architecture/adr/0025-static-change-analysis.md): static only; own DDL
reader; unknown input stays visible; proposed SQL text is not stored; synchronous analysis.

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Analysis | 56 passed (8 new); ruff and mypy clean. Golden scan regenerated for 0.6.0. |
| Connectors, unit | 98 passed; ruff and mypy clean. |
| Backend (PostgreSQL 16, Redis, MySQL 8.4) | 197 passed, 1 skipped (opt-in live GitHub). ruff, format, mypy (100 files), import-linter (4 contracts) clean. |
| of which engine rules | 62 cases. MySQL cases also passed on 8.0. |
| Migration 0007 | upgrade → downgrade → upgrade → `alembic check`: no drift. |
| Frontend | 47 passed (3 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including analysis of proposed SQL. The repository-migration step was **skipped** locally (no `SMOKE_GITHUB_REPO`); it ran in CI (section 10). |
| Browser walkthrough | Real stack and a real PostgreSQL snapshot of the demo database (demonstration data). Four proposed statements gave seven findings, with application impact shown as skipped (no source scan) and the result as inconclusive. Code-side impact was not walked through in the browser; `test_changes.py` covers it. |

Writing the engine tests corrected two assumptions: PostgreSQL `TRUNCATE` moves the scan
counter the tests used, and newer SQLite versions accept several `ALTER TABLE` forms that
older ones refuse (the rules now depend on the version).

## 5. Real integrations verified

PostgreSQL 16, MySQL 8.0 and 8.4 and SQLite, for engine behaviour; PostgreSQL snapshots and the
demo scan (GitHub served by the protocol-level fake) for the end-to-end analysis.

## 6. Not implemented

- Analysis of Knex, Sequelize and TypeORM migration builders.
- Migration analysis for MongoDB and Redis.
- Triggers, views, rules, replication; duration estimates.
- CI status reporting (PASS/WARNING/BLOCK) on pull requests.

## 7. Known limitations

- PostgreSQL rules are verified on 16 only; not every rule has its own engine test (for
  example, the lock mode of `CREATE INDEX CONCURRENTLY` is not asserted for every variant).
- The SQL reader covers common DDL forms; other statements make the result inconclusive.
- Snapshot differences from the real target, and estimated row counts, affect the results.
- Repositories scanned before 0.6.0 must be scanned again.

## 8. Security

No execution, no database contact, no SQL text or literals stored; forced RLS, same-project
trigger, no update grant; `change.read` / `change.analyze`; audit and rate limit. See
[security.md](../security.md#change-analysis-phase-6).

## 9. Next objectives (Phase 7, pending approval)

Cross-version compatibility: old and new application versions against old and new schemas,
using these operations and the source scans; identify unsafe deployment orders and propose
expand-and-contract sequences.

## 10. CI

GitHub Actions run 51657001828 on commit `d2106f2`: **all 10 jobs passed**, including connector
conformance against real databases and the Compose smoke test. That test scanned this repository
through GitHub (405 findings), built a graph (386 nodes), analysed proposed SQL and analysed a
migration found by the scan.

The first run (51656652725, commit `05aa996`) **failed**: one string in the connectors package
was not formatted (`ruff format --check` had not been run there locally). Conformance and smoke
were skipped in that run. `d2106f2` fixes it.
