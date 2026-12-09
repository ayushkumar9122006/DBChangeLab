# DBChangeLab

**Know the Impact. Rehearse the Failure. Verify the Change.**

DBChangeLab is an open-source, application-aware database change intelligence platform. It is
being built to connect application code, database structure, migrations, compatibility, data
contracts, workload evidence, safe experiments, deployment risk and post-deployment verification
into one workflow, across many database engines (relational, document, key-value, search,
analytical, graph and time-series), without forcing them into a single relational model.

> **Status: Phase 1 (core foundation) complete, awaiting review.**
> No database connector exists yet, and none of the change-intelligence features are implemented.
> See [docs/status.md](docs/status.md) for exactly what works today and
> [docs/database-support-matrix.md](docs/database-support-matrix.md) for connector status.

## What works today

- Accounts with secure server-side sessions (Argon2id, HttpOnly cookies, CSRF protection,
  rate-limited login, session revocation).
- Organizations, membership and role-based access control (owner, admin, maintainer, analyst,
  viewer), and projects.
- Tenant isolation, enforced in the service layer **and** by PostgreSQL row-level security.
- An append-only audit log of security-relevant actions, viewable by organization admins.
- A React web app for all of the above. Sections that are not built yet are shown as *planned*,
  with the roadmap phase that delivers them.
- Docker Compose stack (API, worker, web, PostgreSQL, Redis), CI, and about 80 automated tests.

## Quick start (Docker)

```bash
cp .env.example .env
```

```bash
docker compose up --build --wait
```

Open http://localhost:8080 and create an account. To check the running stack from the command
line:

```bash
scripts/smoke-test.sh
```

Behind a TLS-intercepting corporate proxy, image builds need that proxy's CA bundle; see
[docs/development.md](docs/development.md#building-images-behind-a-corporate-proxy).

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI modular monolith (API, worker and migration roles), Alembic migrations, tests |
| `frontend/` | React + TypeScript + Vite single-page app, tests |
| `infrastructure/docker/` | Container images and the nginx configuration |
| `scripts/` | Smoke test and developer scripts |
| `docs/` | Architecture, decisions, guides, phase reports |

`connectors/`, `demo/` and deployment manifests arrive in later phases; they are not created as
empty placeholders.

## Documentation

- [Phase 0 architecture report](docs/architecture/phase-0-architecture-report.md)
- [Architecture decision records](docs/architecture/adr/)
- [Implementation status](docs/status.md)
- [Development guide](docs/development.md) · [Testing guide](docs/testing.md)
- [Configuration reference](docs/configuration.md)
- [Security model](docs/security.md)
- [Phase reports](docs/reports/)
- [Contributing](CONTRIBUTING.md)

## Licence

[Apache License 2.0](LICENSE)
