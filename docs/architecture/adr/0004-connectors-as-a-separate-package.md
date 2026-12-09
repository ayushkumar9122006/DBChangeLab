# ADR 0004: Connectors as a separate package

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

External database adapters live in a separate Python distribution (`dbchangelab-connectors`, a uv workspace member) and register through entry points. The backend never imports a database driver directly; an import-linter contract enforces this already in Phase 1.

## Where it lives

`backend/pyproject.toml` `[tool.importlinter]`.
