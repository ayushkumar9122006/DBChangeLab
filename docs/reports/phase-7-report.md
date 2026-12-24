# Phase 7 report: Cross-version compatibility

- **Date:** 2026-12-24
- **Status:** Complete, awaiting review. Phase 8 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Application version mapping | Per repository, a source scan for the running version and optionally one for the new version. |
| Schema version mapping | Current snapshot, proposed expanded schema, schema after the migration. |
| Compatibility matrix | Repository × version × schema, with findings linked to code. |
| Rolling deployment scenarios | Migrate-first, application-first and expand-and-contract, with background workers named. |
| Expand-and-contract analysis | Operations split into expand and contract; a step sequence; the expanded state is evaluated. |
| Mixed-version checks | Both versions against the same schema, across repositories that deploy separately. |

Also: the **Compatibility Simulator** page. See [compatibility.md](../compatibility.md).

## 2. Important files

- `backend/app/compatibility/{engine,service,router,models,schemas}.py`
- `backend/alembic/versions/0008_compatibility_reports.py`
- `backend/tests/{test_compatibility_engine,test_compatibility}.py`
- `frontend/src/features/compatibility/`, `frontend/tests/compatibility.test.tsx`
- `scripts/smoke-test.sh`

## 3. Decisions

See [ADR 0026](../architecture/adr/0026-compatibility-model.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 190 passed, 18 skipped: 17 MySQL rule cases (no MySQL server this time; CI runs them) and the live GitHub test. 10 tests are new. ruff, format, mypy and import-linter clean. |
| Migration 0008 | upgrade → downgrade → upgrade → `alembic check`: no drift. |
| Frontend | 49 passed (2 new); typecheck, lint and build OK. |
| Compose smoke test | OK with a real GitHub scan, including a compatibility report. A first attempt with GitHub enabled failed at a GitHub request (403). |
| Browser walkthrough | Real PostgreSQL snapshot of the demonstration database and a real GitHub scan of this repository. A rename of `orders.status` broke the running and new code after migration and passed on the expanded schema. |

The walkthrough found three defects, all fixed: schema-qualified names from other databases
were reported as ambiguous; the mismatch list dropped the schema name; and dynamic table names
were listed as if they were tables.

## 5. Real integrations verified

PostgreSQL 16 snapshot and GitHub scans; end-to-end tests use the protocol-level GitHub fake.

## 6. Not implemented

Document and key-value compatibility; splitting a monorepo into separately deployed services;
comparing queued message formats or query semantics; generated expand/contract SQL; CI status.

## 7. Known limitations

- MySQL and SQLite reports have no end-to-end or engine-specific compatibility test.
- The two application versions in the end-to-end test and walkthrough were the same code;
  differing versions are covered only by the engine tests.
- All code in a repository counts, including test fixtures and seed scripts. In the walkthrough
  this produced existing mismatches from the connector test fixtures.
- Writers are not split into inserts and updates.
- Everything in [compatibility.md](../compatibility.md#limitations).

## 8. Security

See [security.md](../security.md#compatibility-reports-phase-7).

## 9. Next objectives (Phase 8, pending approval)

Data contract engine: contract definitions and versions, engine-specific read-only execution,
validation reports, before-and-after comparison and violation evidence.

## 10. CI

GitHub Actions run 51659920424 on commit `e1174b5`: **all 10 jobs passed**. Backend: 207
passed, 1 skipped (including the MySQL rule cases). The Compose smoke test scanned this
repository through GitHub (419 findings) and created a compatibility report.

Run 51660457833 on commit `afabf3d` (report text only) **failed** in the smoke test: the API
answered 503 when the test started the GitHub scan. The likely cause is GitHub's anonymous rate
limit on the shared runner address; the job log does not include the API's error. The smoke
test depends on that limit, which makes it flaky.
