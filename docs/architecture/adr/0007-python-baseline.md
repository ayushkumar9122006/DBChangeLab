# ADR 0007: Python 3.12 baseline, CI on 3.12 and 3.13

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Some drivers in the target ecosystem lag new Python releases. Container images use 3.12.

## Where it lives

`.github/workflows/ci.yml`, `infrastructure/docker/backend.Dockerfile`.
