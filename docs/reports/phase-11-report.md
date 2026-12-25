# Phase 11 report: Failure rehearsal and recovery

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 12 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

Rehearsals on disposable copies: an uninterrupted reference run, a run with a lost connection
or a held lock, recovery by rerun or given statements, comparison of schema, data and data
contracts, a Markdown report and the **Failure Rehearsal** page. See
[failure-rehearsal.md](../failure-rehearsal.md).

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/rehearsal.py`,
  `connectors/src/dbchangelab_connectors/relational/{postgresql,sqlite}_experiment.py`
- `backend/app/experiments/`, `backend/alembic/versions/0012_rehearsals.py`
- `connectors/tests/{unit,conformance}/test_rehearsal.py`, `backend/tests/test_experiments.py`
- `frontend/src/features/experiments/RehearsalPage.tsx`

## 3. Decisions

See [ADR 0030](../architecture/adr/0030-failure-rehearsal.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 196 passed, 18 skipped. ruff, format, mypy and import-linter clean. |
| Connectors | 153 unit tests passed. Rehearsal and experiment conformance passed on PostgreSQL 13, 16 and 17 (three runs); the rest of the conformance suite was not run locally. |
| Migration 0012 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 56 passed (1 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including refusal of a superuser account. |
| Browser walkthrough | Demonstration data: without a transaction the rerun failed on the existing column; a lock timeout was recovered by rerun; no copy was left. |

The walkthrough found that an added empty column was reported as changed data. Fixed, with
tests on both engines.

## 5. Real integrations verified

PostgreSQL 13, 16, 17 and SQLite (connector); PostgreSQL 16 end to end through the worker.

## 6. Not implemented

Interruption inside a running statement; disk, memory, CPU, server crash, network latency and
replication failures; MySQL, MongoDB and Redis; running migration tools or their rollback
scripts; rehearsals built from a discovered migration.

## 7. Known limitations

- SQLite rehearsals are not part of the end-to-end or conformance suites.
- On SQLite a held lock covers the whole database, not one table.
- Two support-matrix rows are edited by hand.
- Everything in [failure-rehearsal.md](../failure-rehearsal.md#limitations).

## 8. Security

See [security.md](../security.md#experiments-phase-10). Nothing is injected outside the copy.

## 9. Next objectives (Phase 12, pending approval)

Deployment risk analysis: combine change impact, compatibility, contracts, experiments and
rehearsals into an explainable verdict with its evidence and what was not checked.

## 10. CI

GitHub Actions run 51735729089 on commit `4b59c25`: **all 10 jobs passed**, including the Compose
smoke test with the refused experiment and rehearsal. Backend: 213 passed, 1 skipped.
Connector conformance across all engines: 350 passed, 84 skipped.
