# ADR 0011: API process: uvicorn with --workers instead of gunicorn

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Phase 0 proposed gunicorn with uvicorn workers. Current uvicorn manages worker processes itself, which removes a dependency and a deprecated worker class. Horizontal scaling happens at the container level anyway.

## Where it lives

`infrastructure/docker/backend.Dockerfile`.
