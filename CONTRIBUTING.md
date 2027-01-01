# Contributing to DBChangeLab

Thanks for your interest. The project follows a phase-by-phase roadmap
([docs/status.md](docs/status.md)); please open an issue to discuss larger changes first.

## Ground rules

- Never claim a capability that is not implemented and tested. User interfaces for unbuilt
  features must be marked as planned.
- Never add a database connector that has not been tested against a real instance of that
  database.
- Never commit secrets, `.env` files or real customer data.
- Every change keeps CI green: lint, types, module boundaries, migrations, tests.

## Workflow

1. Read the [development guide](docs/development.md) and [testing guide](docs/testing.md).
2. Add tests with your change. Security-relevant behaviour (authorization, tenancy, secrets)
   needs explicit tests.
3. If you change the API, regenerate `backend/openapi.json` and the frontend types.
4. If you add a tenant-owned table, add grants and row-level security policies in its migration.
5. Record significant design decisions as an ADR in `docs/architecture/adr/`.
6. Update `docs/status.md` (and from Phase 2, the support matrix) when capabilities change.

## Set up

You need Python 3.12 or newer with [uv](https://docs.astral.sh/uv/), Node.js 22 with pnpm 10, and
Docker with Compose v2.

```bash
uv sync --all-packages --all-extras
```

```bash
docker compose up -d postgres redis
```

## Checks

Run what CI runs for the part you touched.

Backend (from `backend/`):

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy app && uv run lint-imports && uv run pytest -q
```

Source analysis (from `analysis/`):

```bash
uv run pytest -q
```

Connectors (from `connectors/`):

```bash
uv run pytest -q tests/unit
```

Frontend (from `frontend/`):

```bash
pnpm typecheck && pnpm lint && pnpm test && pnpm build
```

## What CI does

```mermaid
flowchart LR
    subgraph first[On every push]
        BE[Backend<br/>lint, types, boundaries,<br/>migrations, tests]
        CO[Connector SDK]
        AN[Source analysis]
        CF[Conformance against<br/>real databases]
        FE[Frontend]
        SEC[Dependency and<br/>secret scanning]
        PROD[Production drill<br/>and image scan]
    end
    BE --> SMOKE[Docker Compose smoke test]
    CO --> SMOKE
    FE --> SMOKE
```

## Adding a database connector

1. Read [adapter development](docs/adapter-development.md).
2. Add the adapter under `connectors/src/dbchangelab_connectors/` and its entry point in
   `connectors/pyproject.toml`.
3. Add a disposable test server to `connectors/tests/containers/compose.yml` and put it in one CI
   conformance group.
4. Run the conformance suite against it. A capability is only claimed where the suite confirmed it.
5. Update the [support matrix](docs/database-support-matrix.md).

## Good places to start

Nothing here is built yet. Open an issue before a large one.

- Alerts when drift or a failed check is found (today it is only recorded).
- Rename detection in schema diffs.
- Snapshot export and retention.
- GitHub webhooks, and GitLab or Bitbucket as sources.
- SSH tunnels, mutual TLS and cloud IAM for database connections.
- A path finder in the dependency graph's interface (the API has it).
- Data contracts and workload analysis for document and key-value databases.

The full list is in [docs/status.md](docs/status.md).

## Code style

- Python: ruff (lint + format), mypy strict.
- TypeScript: eslint, strict `tsc`.

By contributing you agree that your contributions are licensed under the Apache License 2.0.
