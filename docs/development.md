# Development guide

## Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- Node.js 22 and pnpm 10
- Docker with Compose v2 (for the full stack and for PostgreSQL/Redis during development)

## Run the backend and frontend from source

Start PostgreSQL and Redis only:

```bash
docker compose up -d postgres redis
```

Install backend dependencies and apply migrations (from `backend/`):

```bash
uv sync
```

```bash
uv run alembic upgrade head
```

Run the API with auto-reload (development settings: plain-HTTP cookies, readable logs):

```bash
DBCL_COOKIE_SECURE=false DBCL_LOG_JSON=false uv run uvicorn app.main:create_app --factory --reload
```

Run a worker (needed for schema snapshots; `-B` also runs the snapshot scheduler):

```bash
uv run celery -A app.jobs.celery_app worker -B -s /tmp/celerybeat-schedule -Q default --loglevel=INFO
```

Run the frontend (from `frontend/`); it proxies `/api` to `localhost:8000`, so the browser sees a
single origin exactly as in production:

```bash
pnpm install
```

```bash
pnpm dev
```

Open http://localhost:5173. Interactive API documentation is at http://localhost:8000/api/docs
(disabled in production).

## Everyday commands

Backend (from `backend/`):

```bash
uv run pytest -q
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run lint-imports
```

Frontend (from `frontend/`):

```bash
pnpm test && pnpm lint && pnpm typecheck && pnpm build
```

## Changing the API

The frontend's API types are generated from the backend's OpenAPI document. After changing an
endpoint or schema, regenerate both (CI fails if they are stale):

```bash
cd backend && uv run python scripts/export_openapi.py && cd ../frontend && pnpm generate:api
```

## Changing the internal database schema

1. Change or add SQLAlchemy models (and register new model modules in `backend/app/models.py`).
2. Generate a migration (from `backend/`):

   ```bash
   uv run alembic revision --autogenerate -m "describe the change"
   ```

3. Review it by hand. **For every new tenant-owned table**, add in the same migration:
   - `GRANT` statements for the `dbchangelab_app` role (no default privileges are configured, on
     purpose),
   - `ENABLE` and `FORCE ROW LEVEL SECURITY` plus a policy using `app_current_org_id()`.
   See `alembic/versions/0002_security_rls_audit.py` for the pattern.
4. Make sure `downgrade()` works; CI runs upgrade → downgrade → upgrade → `alembic check`.

## Module boundaries

`lint-imports` enforces:

- nothing under `backend/app` imports an external database driver (connectors only, Phase 2+);
- domain modules do not import the API composition layer (`app.api`, `app.main`);
- `app.core` does not import domain modules.

## Building images behind a corporate proxy

The Dockerfiles accept an optional BuildKit secret named `extra_ca` with a CA bundle for
TLS-intercepting proxies. It is mounted only during dependency installation and never stored in
an image layer:

```bash
docker build --secret id=extra_ca,src=/path/to/proxy-ca.pem \
  --build-arg HTTPS_PROXY=http://proxy.example:3128 \
  -f infrastructure/docker/backend.Dockerfile -t dbchangelab/backend:dev .
```

Build `infrastructure/docker/web.Dockerfile` the same way (tag `dbchangelab/web:dev`), then start
the stack without rebuilding:

```bash
docker compose up --no-build --wait
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Login works but every request returns 401 over plain HTTP | Secure cookies over HTTP. Set `DBCL_COOKIE_SECURE=false` for local HTTP only. |
| State-changing requests return 403 `csrf_failed` | The `X-CSRF-Token` header is missing or does not match the session. The web app sends it automatically; API clients must copy the `dbcl_csrf` cookie into that header. |
| 415 `unsupported_media_type` | Request bodies must be `application/json`. |
| Migrations fail with `permission denied to grant role` | The database user needs permission to create and grant the `dbchangelab_app` role (superuser, or `CREATEROLE` on PostgreSQL 16+). Managed services: use the instance's admin user for migrations. |
| `/readyz` returns 503 | One of the listed checks (`database`, `redis`) is unreachable from the API container. |
| Tests fail with "refusing to recreate a non-test database" | `DBCL_TEST_DATABASE_URL` must point at a database whose name ends in `_test`. |
