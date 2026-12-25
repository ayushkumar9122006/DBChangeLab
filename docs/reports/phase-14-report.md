# Phase 14 report: Change passport

- **Date:** 2026-12-25
- **Status:** Complete, awaiting review. Phase 15 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Evidence collection | The evidence the latest risk assessment used, plus approvals and verifications |
| Reproducibility metadata | Content hash, fingerprints, commits, versions, steps to repeat |
| Passport generation | Stored copy with SHA-256; missing sections stated |
| JSON, Markdown, HTML export | Done |
| PDF export | **Not implemented**; print the HTML |

See [change-passport.md](../change-passport.md).

## 2. Important files

- `backend/app/passports/`, `backend/alembic/versions/0015_change_passports.py`
- `backend/tests/test_passports.py`
- `frontend/src/features/passports/`, `frontend/tests/passports.test.tsx`

## 3. Decisions

[ADR 0033](../architecture/adr/0033-change-passport.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 215 passed, 18 skipped. ruff, format, mypy and import-linter clean. |
| Migration 0015 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 59 passed (1 new); typecheck, lint and build OK. |
| Compose smoke test | OK: the export matches its hash; Markdown and HTML download. |
| Browser walkthrough | Demonstration data: passport created and HTML opened. |

The walkthrough found that HTML export failed (500) on a change with a verified deployment,
and that the change section printed as a raw data structure. Both were one renderer bug, fixed
with a regression test.

## 5. Real integrations verified

PostgreSQL 16 end to end. Connectors were not changed.

## 6. Not implemented

PDF; signing; embedding the schema or graph; comparing passports; importing one.

## 7. Known limitations

See [change-passport.md](../change-passport.md#limitations). Exports were not exercised for
SQLite or MySQL changes, or with benchmark or rehearsal evidence.

## 8. Security

See [security.md](../security.md#change-passports-phase-14).

## 9. Next objectives (Phase 15, pending approval)

AI and ML features from the build prompt. Calling a paid model service needs your approval and
a key; nothing has been provisioned.

## 10. CI

GitHub Actions run 51756053915 on commit `3ab027a`: all 10 jobs passed on the first attempt,
including the smoke test with a passport. Backend: 232 passed, 1 skipped. Conformance: 350
passed, 84 skipped.
