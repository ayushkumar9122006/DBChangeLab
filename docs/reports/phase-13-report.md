# Phase 13 report: Post-deployment verification

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 14 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Baseline comparison | Approval pins the latest snapshot, workload capture and contract run |
| Post-change monitoring | Repeatable checks, each kept; **user-triggered, not scheduled** |
| Regression detection | Query latency over the calls since the baseline; reported error rates |
| Contract verification | Newly and already violated, not checked |
| Prediction against outcome | Reported duration against the predicted range |

Also: whether each statement is visible in the schema, unexpected schema changes, a report and
the **Post-Deployment Verification** page. See
[post-deployment-verification.md](../post-deployment-verification.md).

## 2. Important files

- `backend/app/verification/`, `backend/alembic/versions/0014_verifications.py`
- `backend/tests/test_verification.py`
- `frontend/src/features/verification/`, `frontend/tests/verification.test.tsx`

## 3. Decisions

See [ADR 0032](../architecture/adr/0032-post-deployment-verification.md). Change analyses now
store their parsed operations; older analyses give "inconclusive".

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 212 passed, 18 skipped. ruff, format, mypy and import-linter clean. |
| Migration 0014 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 58 passed (1 new); typecheck, lint and build OK. |
| Compose smoke test | OK: an undeployed change is reported as failed. |
| Browser walkthrough | Demonstration data: an index deployed with psql was found; with `pg_stat_statements` temporarily enabled, its query went from 8.709 ms to 0.033 ms over 8 calls. |

The walkthrough found two vague messages, now specific. Its reported duration included the
time to start `psql`, so its "longer than predicted" warning says nothing about the estimate.

## 5. Real integrations verified

PostgreSQL 16 end to end. Connectors were not changed.

## 6. Not implemented

Scheduled or continuous monitoring; measuring error rates, locks or resources; using outcomes
to improve estimates; rollback; deploying changes.

## 7. Known limitations

- The query comparison on real statistics was verified by hand; automated tests use fixed
  figures, because the test database does not load `pg_stat_statements`.
- Verification was not exercised on SQLite or MySQL.
- Everything in
  [post-deployment-verification.md](../post-deployment-verification.md#limitations).

## 8. Security

See [security.md](../security.md#post-deployment-verification-phase-13).

## 9. Next objectives (Phase 14, pending approval)

Change passport: collect the evidence for a change with reproducibility metadata and export it
as JSON, Markdown, HTML and, where appropriate, PDF.

## 10. CI

GitHub Actions run 51742744331 on commit `32175a7`: **all jobs passed on the third attempt**,
including the Compose smoke test with a verification. Backend: 229 passed, 1 skipped.

The first two attempts failed only in the live GitHub source scan: the runners' shared address
had used up GitHub's anonymous rate limit (503). This can happen on any run and is not fixed.
