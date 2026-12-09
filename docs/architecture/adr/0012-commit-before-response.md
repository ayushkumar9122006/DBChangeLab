# ADR 0012: Request transactions commit before the response is sent

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

FastAPI dependencies with `yield` default to finishing *after* the response is sent. The database-session dependency is declared with `scope="function"`, so a request's transaction commits (or fails) before the client receives a response. Found by a test that read committed data immediately after a request.

## Where it lives

`backend/app/core/deps.py`.
