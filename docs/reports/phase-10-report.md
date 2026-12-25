# Phase 10 report: Experiment and benchmark engine

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 11 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Experiment orchestration | Authorised background job with limits, cancellation and audit. |
| Baseline capture | Latency, rows, plans and database size before the change. |
| Isolated execution | PostgreSQL database clone; SQLite file copy; other engines refused. |
| Workload generation | **Not generated**: the user's `SELECT` statements are replayed. |
| Benchmarking | Warm-up and repeated timed runs per query. |
| Performance comparison | Per query and overall outcome. |
| Cleanup and reporting | Copy always deleted or flagged; Markdown report. |

Also: the **Experiments & Benchmarks** page. See [experiments.md](../experiments.md).

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/experiment.py`,
  `connectors/src/dbchangelab_connectors/relational/{postgresql,sqlite}_experiment.py`
- `backend/app/experiments/`, `backend/alembic/versions/0011_experiments.py`
- `backend/tests/test_experiments.py`, `connectors/tests/{unit,conformance}/test_experiment.py`
- `frontend/src/features/experiments/`, `frontend/tests/experiments.test.tsx`

## 3. Decisions

See [ADR 0029](../architecture/adr/0029-experiment-isolation.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 196 passed, 18 skipped (17 MySQL rule cases without a server, and the live GitHub test). ruff, format, mypy and import-linter clean. |
| Connectors | 145 unit tests passed. The experiment conformance test passed on PostgreSQL 13, 16 and 17; the rest of the conformance suite was not run locally. |
| Migration 0011 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 55 passed (2 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including a refused experiment with a superuser account (without the GitHub scan locally). |
| Browser walkthrough | 200 000 demonstration rows: adding an index took one lookup from 6.13 ms to 0.34 ms and its plan from a sequential to an index scan; no copy was left. |

The walkthrough figures describe that demonstration data on this sandbox only.

## 5. Real integrations verified

PostgreSQL 13, 16, 17 (connector); PostgreSQL 16 and SQLite end to end through the worker.

## 6. Not implemented

MySQL and other engines; generated data or workloads; write and concurrency benchmarks; CPU,
memory or I/O measurement; running migration tools; experiments built from a discovered
migration or a workload capture; separate experiment servers managed by DBChangeLab.

## 7. Known limitations

- Removing a copy left by a crashed worker is implemented but not tested.
- SQLite isolation is tested by unit and end-to-end tests, not the conformance suite.
- One support-matrix row was edited by hand.
- Everything in [experiments.md](../experiments.md#limitations).

## 8. Security

See [security.md](../security.md#experiments-phase-10).

## 9. Next objectives (Phase 11, pending approval)

Failure rehearsal and recovery on the disposable copies: interrupted and partial migrations,
lock timeouts and lost connections, recovery steps and data consistency checks.

## 10. CI

GitHub Actions run 51730287831 on commit `92e2b75`: **all 10 jobs passed**, including the Compose
smoke test with the refused experiment and the real GitHub scan. Backend: 213 passed,
1 skipped. Connector conformance across all engines: 335 passed, 57 skipped.

The next run (51730926438, on the report commit `da02f33`) failed in one connector unit test of
mine: it required a SQLite query on 50 000 rows to become measurably slower, which is not true
on a fast runner. The test now checks the plan change, and the thresholds are tested with fixed
figures. The backend and conformance tests that expect "slower" use a PostgreSQL scan of
100 000 rows and also depend on timing.
