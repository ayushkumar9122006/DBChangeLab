# ADR 0002: Background jobs: Celery with a Redis broker

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Celery provides named queues with per-queue workers (default, scan, experiment), soft and hard time limits that kill hung work, revocation and a beat scheduler. RQ is simpler but weaker on time limits and routing; Dramatiq has a smaller ecosystem. Celery is used only as a transport: user-visible job state will live in DBChangeLab's own `background_jobs` table (Phase 3), so the broker can be replaced.

## Where it lives

`backend/app/jobs/`. Phase 1 ships the worker role and a `ping` task only.
