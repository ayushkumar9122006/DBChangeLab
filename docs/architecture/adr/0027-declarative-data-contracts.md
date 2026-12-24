# ADR 0027: Declarative data contracts

- **Status:** Accepted (Phase 8, 2026-12-24)

## Context

Contracts must check real data on several engines without giving users a way to run arbitrary
SQL, and without copying sensitive data into the platform.

## Decision

- A contract is a small **typed rule**, compiled per engine with sqlglot and run through the
  existing read-only session (guard plus server-enforced read-only).
- The connector SDK owns execution and redaction, so raw values never reach the backend.
- Versions are immutable; a run stores the definitions and results together.
- A rule that cannot be evaluated is an error, and a run containing one is never a pass.

## Consequences

Invariants spanning several rows of another table cannot be written yet. A custom-SQL rule type
would need its own review of guard strength, permissions and redaction.
