# Phase 12 report: Deployment risk simulator

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 13 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Duration estimation | Ranges: measured on a copy, or size over assumed throughput, or unknown |
| Resource budget | Extra disk only; CPU, memory, connections and replication are **not estimated** |
| Locking analysis | Lock and what it blocks per statement; optional write-blocking limit |
| Workload-based risk | Recorded queries that would wait, from average call rates |
| Confidence | high / medium / low with reasons |
| Recommendations | Strategy and rule-based advice |

Also: PASS / WARNING / BLOCK / INCONCLUSIVE, stored assessments, a Markdown report and the
**Deployment Risk** page. See [deployment-risk.md](../deployment-risk.md).

## 2. Important files

- `backend/app/risk/`, `backend/app/changes/statements.py`
- `backend/alembic/versions/0013_risk_assessments.py`, `backend/tests/test_risk.py`
- `frontend/src/features/risk/`, `frontend/tests/risk.test.tsx`

## 3. Decisions

See [ADR 0031](../architecture/adr/0031-deployment-risk.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 209 passed, 18 skipped. ruff, format, mypy and import-linter clean. |
| Migration 0013 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 57 passed (1 new); typecheck, lint and build OK. |
| Compose smoke test | OK, including an assessment. |
| Browser walkthrough | Demonstration data: an index build was estimated at 0.13–1.34 s, then 0.04–0.11 s from an experiment; inconclusive both times for missing evidence. |

Connectors were not changed.

## 5. Real integrations verified

PostgreSQL 16 end to end (snapshot, analysis, contract run, assessment, experiment).

## 6. Not implemented

Calibrated cost models; scaling experiment results to production data sizes; CPU, memory,
connection, replication and error-rate estimates; stored team policies; CI status checks.

## 7. Known limitations

- Throughput assumptions have not been validated against any hardware.
- Duration rules other than index builds are covered by unit tests only, not measured.
- Everything in [deployment-risk.md](../deployment-risk.md#limitations).

## 8. Security

See [security.md](../security.md#deployment-risk-phase-12).

## 9. Next objectives (Phase 13, pending approval)

Post-deployment verification: capture after the change, compare with the baseline, detect
regressions, run contracts, and record prediction against outcome.

## 10. CI

GitHub Actions run 51739123374 on commit `4eafe60`: **all 10 jobs passed**, including the Compose
smoke test with an assessment. Backend: 226 passed, 1 skipped. Connector conformance:
350 passed, 84 skipped.
