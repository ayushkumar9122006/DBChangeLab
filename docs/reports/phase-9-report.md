# Phase 9 report: Workload intelligence

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 10 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Workload collection | A background job on PostgreSQL and MySQL; SQLite captures definitions only. |
| Query fingerprinting | Values and comments removed; same shape, same fingerprint. |
| Query performance data | Calls, times, rows, cache and temporary-disk figures as each engine provides them. |
| Explain-plan integration | One `SELECT`, never executed, on all three engines. |
| Regression detection | Comparison of two captures, over the interval between them when possible. |
| Index analysis | Missing, redundant and unused indexes; functions on filtered columns. |
| Evidence-backed recommendations | Problem, evidence, change, benefit, downside, confidence, verification. |

Also: the **Workload Intelligence** page. See [workload-intelligence.md](../workload-intelligence.md).

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/workload.py`,
  `connectors/src/dbchangelab_connectors/relational/*_workload.py`
- `backend/app/workload/`, `backend/alembic/versions/0010_workload_captures.py`
- `backend/tests/test_workload.py`, `connectors/tests/{unit,conformance}/test_workload.py`
- `frontend/src/features/workload/`, `frontend/tests/workload.test.tsx`
- Conformance containers: PostgreSQL now preloads `pg_stat_statements`; the read-only accounts
  got the statistics grants.

## 3. Decisions

See [ADR 0028](../architecture/adr/0028-workload-evidence.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 195 passed, 18 skipped (17 MySQL rule cases without a server, and the live GitHub test). ruff, format, mypy and import-linter clean. |
| Connectors | 118 unit tests passed. Conformance on PostgreSQL 13, 16, 17, MySQL 8.0, 8.4 and SQLite: 143 passed, 221 skipped (other engines not started). |
| Migration 0010 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 53 passed (2 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including a capture and a plan (without the GitHub scan locally). |
| Browser walkthrough | PostgreSQL 16 with `pg_stat_statements` and 50 000 demonstration rows: a missing, a redundant and an unused index found; comparison and plan shown. |

The walkthrough showed removed values written as `%s` and `pg_*` function calls listed as
queries; both are fixed. Two existing tests that used `workload.capture` as an example of an
unimplemented capability now use `experiment.isolation`.

## 5. Real integrations verified

PostgreSQL 13, 16, 17 and MySQL 8.0, 8.4 statistics and plans (connector level); PostgreSQL 16
end to end through the worker.

## 6. Not implemented

MongoDB, Redis and other engines; scheduled captures; join, sort, partitioning and
schema-design advice; `EXPLAIN ANALYZE`; storing plans or detecting plan changes; links from
recommendations to application code.

## 7. Known limitations

- No backend end-to-end test with query statistics (the CI PostgreSQL service has no
  `pg_stat_statements`) or on MySQL.
- Regression detection is unit tested; no regression was induced on a real database.
- Three support-matrix rows were edited by hand; the file is normally generated from a full
  conformance run.
- Everything in [workload-intelligence.md](../workload-intelligence.md#limitations).

## 8. Security

See [security.md](../security.md#workload-intelligence-phase-9).

## 9. Next objectives (Phase 10, pending approval)

Experiment and benchmark engine: isolated environments, baselines, generated workloads,
comparison and cleanup. It needs a disposable database to run against; no paid infrastructure.

## 10. CI

GitHub Actions run 51727607497 on commit `c683491`: **all 10 jobs passed**, including the Compose
smoke test with a workload capture, a plan and the real GitHub scan. Backend: 212 passed,
1 skipped. Connector conformance across all engines: 325 passed, 39 skipped.
