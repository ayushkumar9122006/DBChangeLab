# Phase 15 report: AI and machine learning

- **Date:** 2026-12-25
- **Status:** Complete except a live model call, awaiting review. Phase 16 has not been started.
- **Branch:** `claude/youthful-thompson-h6jf62`.

## 1. What was implemented

| Item | Delivered |
|---|---|
| Context retrieval | The change's passport evidence as numbered, linked items |
| Explanation generation | Seven prepared questions answered by rules, no model |
| Evidence-grounded assistant | Also free-form questions through Claude, off by default |
| ML baseline | Median duration ratio per connection, API only |
| Prediction evaluation | Within-range count and leave-one-out error |
| Model provenance | Model, prompt version, evidence hash; sample ids for the baseline |

See [assistant.md](../assistant.md).

## 2. Important files

- `backend/app/assistant/`, `backend/alembic/versions/0016_organization_ai_opt_in.py`
- `backend/tests/test_assistant.py`
- `frontend/src/features/assistant/`, `frontend/tests/assistant.test.tsx`
- New dependency: `anthropic`. New settings in `docker-compose.yml` and `.env.example`.

## 3. Decisions

[ADR 0034](../architecture/adr/0034-assistant.md).

## 4. Tests and results (local)

| Suite | Result |
|---|---|
| Backend (PostgreSQL 16, Redis) | 220 passed, 19 skipped (one is the paid live test). ruff, format, mypy, import-linter clean. |
| Migration 0016 | upgrade, downgrade, upgrade, `alembic check`: no drift. |
| Frontend | 60 passed (1 new); typecheck, lint and build OK. |
| Compose smoke test | OK: an explanation cites evidence without a model. |
| Browser walkthrough | Demonstration data: all seven questions and a citation link. |

One earlier local run had a single failure (`401 == 429` in the login rate-limit test of
`test_auth.py`); the next runs passed. That test can probably fail when it straddles a rate
limit window. It was not changed.

## 5. Real integrations verified

PostgreSQL 16. **The Anthropic API was not called**: there is no key and no approval to spend.
The provider tests use a stand-in, which is not evidence that the integration works.

## 6. Not implemented

Other ML models; applying the duration correction; a page for the baseline; questions across
changes or projects; conversation history; storing answers; other providers.

## 7. Known limitations

- The free-form request has never been accepted by the real API.
- Citation checking confirms that an item exists, not that it supports the statement.
- The baseline has no real samples yet; its tests use made-up numbers.

## 8. Security

See [security.md](../security.md#assistant-phase-15).

## 9. Next objectives (Phase 16, pending approval)

Further database connectors with discovery, capability declarations, conformance and
integration tests.

## 10. CI

GitHub Actions run 51763991871 on commit `356dfaf`: all 10 jobs passed on the first attempt.
Backend: 237 passed, 2 skipped. Conformance: 350 passed, 84 skipped.
