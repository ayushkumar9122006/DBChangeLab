# Phase 17 report: production hardening

Date: 2026-12-25. No cloud resources were created and nothing was purchased.

## Implemented

- Production Compose stack (`infrastructure/production`): TLS and HSTS, only the web ports
  published, secrets as files, non-root read-only containers without capabilities, resource
  limits, health checks, graceful stop periods, database owner without superuser. Staging is
  the same file with its own name, secrets and ports.
- Worker scaling; a scheduler that requeues jobs lost with the broker or a dead worker.
- Per-organization quotas (projects, connections, repositories, active jobs) and a limit on
  organizations per user. Closed registration.
- `python -m app.admin`: `create-user`, `rewrap-keys`, `reap`.
- Token-protected `/metrics`, optional Prometheus, example alert rules.
- `backup.sh`, `restore.sh`, `init-secrets.sh`.
- `scripts/production_drill.py`; a CI job that runs it and scans both images.
- [Deployment](../deployment.md), [operations](../operations.md), ADR 0036.

## Defects found and fixed

- On PostgreSQL 16 with a non-superuser owner (the usual managed setup), migrations succeeded
  but the application could not switch to its restricted role, so nothing would have worked
  (migration 0017).
- The web image's base was out of date: 78 high or critical findings with published fixes.
  It now uses `nginx-unprivileged:1.31-alpine-slim` and applies Alpine updates at build time.
- The web server appended to a client's `X-Forwarded-For`, which the API trusts. It now
  overwrites it, in the development stack as well.

## Main files

`infrastructure/production/*`, `scripts/production_drill.py`, `backend/app/admin.py`,
`backend/app/core/{quotas,config}.py`, `backend/app/observability/metrics.py`,
`backend/alembic/versions/0017_managed_postgres_set_role.py`, `backend/tests/test_operations.py`,
`infrastructure/docker/{web.Dockerfile,nginx.conf}`, `.github/workflows/ci.yml`.

## Decisions

See [ADR 0036](../architecture/adr/0036-single-host-production-deployment.md).

## Tests and results (local)

- Backend: ruff, mypy, import contracts clean; 230 passed, 19 skipped, including 10 new tests
  in `test_operations.py`; migration downgrade cycle passed.
- Production drill: passed, 23 checks.
- Development stack smoke test: passed with the new web image and proxy configuration.
- Trivy 0.58.1, fixable high and critical: 0 in both images.
- Frontend: unchanged, not rerun locally.

### Performance

Measured by the drill on the 4 CPU sandbox, client on the same machine, one API container with
2 processes, 20 concurrent requests, a new TLS connection each, 2000 requests per endpoint:

| Endpoint | Requests/s | p50 | p95 | p99 | Errors |
|---|---|---|---|---|---|
| `/readyz` | 501 | 39 ms | 64 ms | 78 ms | 0 |
| project list (authenticated, one row) | 225 | 91 ms | 114 ms | 177 ms | 0 |

A second run gave 429 and 193 requests/s (p95 78 ms and 165 ms), so expect this much variation.
The database was nearly empty. These are not a capacity estimate.

## Real integrations verified

The production stack's own PostgreSQL 16, Redis 7, Celery workers, nginx TLS and Prometheus;
backup and restore against real volumes. No cloud platform, real certificate authority,
alert receiver or trace collector.

## Not implemented

High availability, point-in-time recovery, alert delivery, host and database exporters, cloud
manifests or a cloud deployment, cloud KMS, object storage (the application stores nothing
there), storage quotas, data retention or pruning, MFA and password reset.

## Limitations

- Single host; upgrades interrupt service.
- The recovery drill uses a tiny database and restores on the same machine with the same
  secrets.
- Example alert rules were loaded by Prometheus but never made to fire.
- Lost-job requeue is covered by a test with a recording dispatcher, not by killing a broker.
- Quotas added here have no screen in the frontend; a refusal shows as an API error message.

## Security

See "Production hardening (Phase 17)" and "Known gaps" in [security.md](../security.md). No
penetration test or external review has been done.

## Next phase (18): final validation and release

Validate everything; final architecture report, support matrix, test, security and performance
reports, known limitations, deployment guide, release checklist.

## CI

Code commit `2e8da69`, [run 51779848994](https://github.com/ayushkumar9122006/DBChangeLab/actions/runs/51779848994):
all 11 jobs passed, including the production drill and image scan.
