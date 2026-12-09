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

## Code style

- Python: ruff (lint + format), mypy strict.
- TypeScript: eslint, strict `tsc`.

By contributing you agree that your contributions are licensed under the Apache License 2.0.
