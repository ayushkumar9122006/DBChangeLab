# Phase 1 report — Core foundation

- **Date:** 2026-12-09
- **Status:** Complete, awaiting review. Phase 2 has not been started.

## 1. What was implemented

| Area | Delivered |
|---|---|
| Repository foundation | uv workspace (Python), pnpm (frontend), Apache-2.0 licence, `.gitignore`/`.dockerignore`, ADRs 0001–0012 |
| Backend | FastAPI app factory; typed settings (`DBCL_*`, `*_FILE` secrets, production guards); RFC 9457 problem-details errors; cursor pagination over UUIDv7 ids; request-id middleware; security headers; JSON-only request bodies |
| Internal database | PostgreSQL via SQLAlchemy 2 (async) + Alembic. Migration `0001` (users, sessions, organizations, memberships, projects, audit events), migration `0002` (application role, grants, row-level security, append-only audit trigger) |
| Authentication | Register, login, logout, logout everywhere, current user. Argon2id, hashed opaque session tokens, idle and absolute expiry, synchronizer-token CSRF, rate limiting (Redis) |
| Organizations & RBAC | Organizations, memberships, 5 roles → explicit permissions, owner protections, 404 for non-members, audited permission denials |
| Projects | CRUD with slugs and pagination |
| Audit log | Append-only (privileges + trigger), viewable by admins |
| Observability | structlog JSON logs with secret redaction and request ids; optional OpenTelemetry tracing (OTLP) |
| Worker role | Celery app (Redis broker), `ping` task; queues planned: default, scan, experiment |
| Frontend | React 19 + TS + Vite + Tailwind 4 + React Router + TanStack Query + RHF/Zod; typed API client generated from OpenAPI; login/registration, onboarding, org switcher, overview (honest empty states), projects, members, audit log; all 18 navigation sections, unbuilt ones marked *planned* with their phase |
| Containers | Backend image (one image, roles by command, non-root) and web image (nginx, same-origin `/api` proxy, strict CSP); Compose stack with health checks, migration job, resource limits |
| CI | Backend (3.12 + 3.13, real PostgreSQL + Redis): ruff, format, mypy strict, import contracts, migration round-trip + drift check, OpenAPI freshness, tests. Frontend: generated-types freshness, eslint, tsc, tests, build. Compose smoke test. pip-audit, pnpm audit, gitleaks |
| Docs | README, status, support matrix, configuration reference, development, testing, security, contributing, ADRs, this report |

## 2. Important files

- `backend/app/core/db.py` — internal DB access, `SET ROLE`, transaction-local tenant context
- `backend/alembic/versions/0002_security_rls_audit.py` — RLS policies, grants, audit immutability
- `backend/app/auth/` — sessions, CSRF, permissions model
- `backend/app/organizations/deps.py` — org context resolution and `require_permission`
- `backend/app/core/redaction.py`, `backend/app/observability/` — redaction, logging, tracing
- `backend/tests/test_tenancy.py`, `test_platform.py` — isolation and route-protection guarantees
- `frontend/src/lib/api.ts` — typed client, CSRF middleware, problem-details errors
- `frontend/src/app/navigation.ts` — navigation with honest *planned* markers
- `docker-compose.yml`, `infrastructure/docker/*`, `.github/workflows/ci.yml`, `scripts/smoke-test.sh`

## 3. Architecture decisions

All Phase 0 recommendations were applied (ADRs 0001–0010). Two decisions were made during
implementation:

- **ADR 0011:** uvicorn's own process manager instead of gunicorn + uvicorn workers.
- **ADR 0012:** the request database session uses FastAPI's `scope="function"`, so the transaction
  commits **before** the response is sent. With the default scope, a client could receive success
  for a write that had not committed yet (and could still fail). A test caught this.

Deferred from the Phase 0 plan for Phase 1, with reasons:

- **GitHub OAuth sign-in** → Phase 4, together with the GitHub App (one integration, one review).
- **MinIO / object storage** → Phase 3, when snapshots first need it (no unused services in the stack).
- **OpenTelemetry collector container** → tracing is wired and opt-in; a collector profile comes with
  the monitoring work in Phase 17.

## 4. Tests executed and results

| Suite | Result |
|---|---|
| Backend pytest (real PostgreSQL 16 + Redis 7, migrations applied, RLS active) | **68 passed** |
| Frontend Vitest (component + routing, MSW network mocks) | **12 passed** |
| ruff lint + format, mypy strict (50 files), import-linter (3 contracts) | Pass |
| Alembic upgrade → downgrade → upgrade, `alembic check` (no model/schema drift) | Pass |
| eslint, `tsc` strict, production build | Pass (one bundle-size warning, see limitations) |
| pip-audit (locked runtime deps), pnpm audit (prod deps, high+) | No known vulnerabilities |
| Docker images build; Compose stack starts healthy (postgres, redis, migrate, api, worker, web) | Pass |
| `scripts/smoke-test.sh` through nginx (readiness, SPA, register, CSRF enforcement, org + project, audit, logout revocation) | Pass |
| Headless browser walkthrough (login → projects → create → audit log) under production CSP | Pass, no unexpected console errors |

Notable security tests: IDOR attempts against every organization-scoped endpoint (all 404); RLS
blocks reads and writes across tenants even with explicit ids and without service-layer filters;
the application role is verified to be non-superuser and non-`BYPASSRLS`; tenant context does not
leak between pooled transactions; audit rows cannot be updated or deleted; CSRF tokens are bound to
their session; a revoked session cannot be replayed; every API route is either explicitly public or
protected.

GitHub Actions: the first run exposed two CI-only problems, both fixed: a settings test that
depended on `DBCL_DATABASE_URL` being unset, and gitleaks flagging the synthetic secrets used by the
redaction tests (now annotated line by line, not allow-listed by file). The second run passed every
job: backend on Python 3.12 and 3.13, frontend, the Docker Compose smoke test, and dependency and
secret scanning.

## 5. Real integrations verified

PostgreSQL 16 (internal metadata DB), Redis 7 (rate limiting, Celery broker), Celery worker
executing a task, nginx reverse proxy, Docker Compose. **No external database connector exists**,
so no connector integration is claimed.

## 6. Not yet implemented

Everything from Phase 2 onward: connectors and the adapter SDK, database connections and credential
encryption, discovery, source analysis, the graph, change analysis, compatibility, contracts,
workloads, experiments, rehearsal, risk, verification, passports, GitHub integration, AI. Also not in
Phase 1: password reset, email verification/invitations, MFA, GitHub/OIDC sign-in, user-visible job
tracking, object storage, Kubernetes manifests, cloud deployment guides.

## 7. Known limitations

- The frontend ships as a single ~505 KB (minified, uncompressed) JavaScript bundle; route-level code
  splitting is a small follow-up.
- Registration is open to anyone who can reach the instance; there is no invite-only mode.
- Members can only be added if they already have an account.
- `users` and `user_sessions` are not covered by RLS (they are needed before an organization is
  known); access goes only through the authentication service.
- Migrations need a database user allowed to create and grant the `dbchangelab_app` role.
- Very new major versions are in use (React 19, React Router 8, Vite 8, Tailwind 4, Zod 4, MSW 3,
  FastAPI 0.166, SQLAlchemy 2.1). TypeScript is pinned to 6.0 because typescript-eslint does not
  support TypeScript 7 yet.

## 8. Security considerations

See [docs/security.md](../security.md). Main points: hashed session tokens and passwords;
synchronizer CSRF; same-origin deployment without CORS; two-layer tenant isolation; append-only
audit; redaction in logs, errors and audit details; strict CSP; non-root containers; host ports bound
to localhost; production configuration guards. The local Compose defaults (database password,
`DBCL_COOKIE_SECURE=false`) are for local use only and are documented as such. The Dockerfiles accept
an optional build-time CA secret for corporate proxies; it is never written into an image layer.

## 9. Environment notes

Docker works in this development environment (the daemon was started for this phase), so Phase 2
connector conformance tests can run against real PostgreSQL, MySQL, MongoDB and Redis containers
here as well as in CI.

## 10. Next phase objectives (Phase 2 — universal adapter foundation)

- `connectors/` package: adapter SDK (contract, capability model, config schemas → JSON Schema with
  secret markers, error normalisation, redaction), entry-point registry with per-adapter failure
  isolation.
- Database connections in the backend: CRUD, environment classes, envelope-encrypted secrets
  (per-organization data keys, pluggable key provider), RLS policies, test-connection endpoint.
- Real connectors: PostgreSQL, MySQL, SQLite, MongoDB, Redis — connection, version and permission
  probes, health, read-only enforcement.
- Shared conformance suite run against real containers for each engine and version in CI; generated
  support matrix.
- Frontend: adapter catalogue and dynamically generated connection forms.
