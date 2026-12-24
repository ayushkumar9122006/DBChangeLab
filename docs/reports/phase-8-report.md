# Phase 8 report: Data contract engine

- **Date:** 2026-12-24
- **Status:** Complete, awaiting review. Phase 9 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Contract definitions | Eight typed rule types with filters and severity. |
| Contract versioning | Immutable versions, history, archive. |
| Engine-specific execution | Read-only statements on PostgreSQL, MySQL and SQLite, as a background job. |
| Validation reports | Verdict, per-contract results and a Markdown evidence report. |
| Before-and-after comparisons | Any two runs of a project, including different connections. |
| Violation evidence | Counts, the statement, redacted sample rows. |

Also: the **Data Contracts** page. See [data-contracts.md](../data-contracts.md).

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/contracts.py`
- `backend/app/contracts/`
- `backend/alembic/versions/0009_data_contracts.py`
- `backend/tests/test_contracts.py`, `connectors/tests/{unit,conformance}/test_contracts.py`
- `frontend/src/features/contracts/`, `frontend/tests/contracts.test.tsx`
- `scripts/smoke-test.sh`

## 3. Decisions

See [ADR 0027](../architecture/adr/0027-declarative-data-contracts.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 192 passed, 18 skipped (17 MySQL rule cases without a server, and the live GitHub test). ruff, format, mypy and import-linter clean. |
| Connectors | 110 unit tests passed. The new contract conformance test passed on PostgreSQL 16, MySQL 8.4 and SQLite; the rest of the conformance suite was not run locally. |
| Migration 0009 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 51 passed (2 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including a contract run by the real worker (without the GitHub scan locally). |
| Browser walkthrough | Demonstration PostgreSQL database with inserted demonstration rows: verdict BLOCK, violation counts, redacted samples, report download. |

The walkthrough showed that a run over empty tables passes; the page and report now say that
nothing was tested.

## 5. Real integrations verified

PostgreSQL 16 (worker, end to end), MySQL 8.4 and SQLite (connector level).

## 6. Not implemented

MongoDB and Redis contracts; custom SQL; invariants across rows of another table; relative time
bounds; scheduled runs or a CI gate; executing a migration to validate it (the user applies it
to a test database and compares runs); choosing single contracts in the UI (the API supports it).

## 7. Known limitations

- MySQL and SQLite have no backend end-to-end test.
- Comparison is tested end to end on the same database; different connections are not.
- The "Data contracts" row of the support matrix was edited by hand; it is normally generated
  from a full conformance run.
- Everything in [data-contracts.md](../data-contracts.md#limitations).

## 8. Security

See [security.md](../security.md#data-contracts-phase-8).

## 9. Next objectives (Phase 9, pending approval)

Workload intelligence: query plan and workload evidence from the supported engines.

## 10. CI

GitHub Actions run 51665947726 on commit `27f499a`: **all jobs passed**, including the Compose
smoke test with the contract run and the real GitHub scan. Backend: 209 passed, 1 skipped.

The two earlier runs (51664664897 on `76f40b2`, 51665294050 on `4c5480f`) failed only in the
smoke test: the API answered 503 when the test registered this repository through the anonymous
GitHub API, likely the rate limit of the shared runner address (not confirmed; the API log does
not include the cause). The contract step now runs before the GitHub steps. That dependency
still makes the smoke test flaky.
