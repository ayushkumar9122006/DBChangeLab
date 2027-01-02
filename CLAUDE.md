# DBChangeLab — notes for Claude sessions

Built phase by phase from the owner's master build prompt (Phases 0–18). The owner pastes that
prompt at the start of a session; it is not stored in the repository.

## Where things stand

- Phases 0–18 are done and approved; release 0.1.0 is tagged `v0.1.0`.
  Work after it: `docs/reports/post-0.1.0-report.md`,
  `docs/reports/post-0.1.0-round-2-report.md`,
  `docs/reports/post-0.1.0-round-3-report.md`,
  `docs/reports/post-0.1.0-round-4-report.md`,
  `docs/reports/post-0.1.0-round-5-report.md`,
  `docs/reports/post-0.1.0-round-6-report.md`,
  `docs/reports/post-0.1.0-round-7-report.md`,
  `docs/reports/post-0.1.0-round-8-report.md`,
  `docs/reports/post-0.1.0-round-9-report.md`,
  `docs/reports/post-0.1.0-round-10-report.md`,
  `docs/reports/post-0.1.0-round-11-report.md`.
  Current state: `docs/status.md`. Limits:
  `docs/release/known-limitations.md`.
- Architecture and decisions: `docs/architecture/phase-0-architecture-report.md`, `docs/architecture/adr/`.

## Working rhythm

- One phase at a time. After each phase: write `docs/reports/phase-N-report.md` (implemented,
  files, decisions, tests with results, real integrations verified, not implemented,
  limitations, security, next objectives, CI), update `docs/status.md` and README, then STOP
  and wait for approval.
- Never mark a phase done without its tests. Never fabricate results, benchmarks, connectors or
  dependency relationships; mocked tests are not evidence of a real integration. Label demo data.
- The owner has a limited weekly usage budget: keep sessions lean, prefer targeted reads.

## Commands

- Backend: `cd backend && uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run lint-imports && uv run pytest -q`
  (needs PostgreSQL and Redis: `docker compose up -d postgres redis`; unset `DBCL_DATABASE_URL` before tests).
- Analysis: `cd analysis && uv run pytest -q`. Connectors: `cd connectors && uv run pytest -q tests/unit`.
- Frontend: `cd frontend && pnpm typecheck && pnpm lint && pnpm test && pnpm build`.
  After API changes: `cd backend && uv run python scripts/export_openapi.py`, then regenerate
  `frontend/src/types/api.d.ts` (see `docs/development.md`).
- Migrations: add grants, RLS policies and same-org triggers like `0006_*`; check
  upgrade → downgrade → upgrade → `alembic check`.
- Production stack: `python3 scripts/production_drill.py` (deploys, checks, restores, rotates keys).
- Smoke test against the Compose stack: `scripts/smoke-test.sh http://127.0.0.1:8080`.

## Git

- Work on the repository's default branch `claude/lucid-einstein-983j6t`; no pull requests unless asked.
- Before every commit run gitleaks on staged changes and confirm "no leaks found":
  `git add -A && docker run --rm -v "$PWD:/repo" -w /repo zricethezav/gitleaks:v8.24.3 protect --staged --redact -v`
- Check the GitHub Actions run for the pushed SHA (a new push cancels the previous run).

## Cloud sandbox quirks

- Docker: start `dockerd` in the background if it is not running. Build images with
  `--network host`, the proxy build args and `--secret id=extra_ca,src=/root/.ccr/ca-bundle.crt`
  (see `infrastructure/docker/*.Dockerfile`). If Docker Hub rate-limits, override base images
  with `--build-context node:22-alpine=docker-image://public.ecr.aws/docker/library/node:22-alpine`
  (and similar) instead of editing Dockerfiles.
- Containers that call GitHub need the proxy CA (`SSL_CERT_FILE`) via a local, uncommitted
  Compose override. Anonymous GitHub API calls from containers share one IP and often hit the
  60/hour limit; CI's smoke test covers the real GitHub scan.
- `docker rm -f` may be blocked: use `docker stop` then `docker container rm`.
