# ADR 0025: Static migration analysis

- **Status:** Accepted (Phase 6, 2026-12-24)

## Context

A migration must be assessed before it runs. Running it, even on a copy, belongs to the
experiment phases; many users will not give the platform write access at all.

## Decision

- Analysis is **static**: migrations are parsed, never executed or imported, and the target
  database is not contacted. Inputs are the stored snapshot and dependency graph.
- Migrations become engine-neutral **operations** in the analysis library, stored with each
  scan. Statements that are not understood become `opaque` operations, never dropped.
- A purpose-built DDL reader handles SQL. `sqlglot` does not keep enough of the
  engine-specific clauses (`CONCURRENTLY`, `NOT VALID`, `ALGORITHM`, `USING`) the rules need.
- Engine behaviour (locks, rewrites, refusals) is a rule table, verified against real engines
  where stated in [migration-analysis.md](../../migration-analysis.md).
- Each check reports `ran`, `partial` or `skipped`. An incomplete analysis is never "no risk".
- Proposed SQL text is **not stored**, in line with [ADR 0022](0022-source-privacy.md).
- Analysis runs synchronously in the API: it is bounded, pure work on stored data.

## Consequences

- No write or DDL privilege is needed on any database.
- Coverage is limited to the forms the readers know; gaps are visible as inconclusive results.
- Durations and data-dependent failures cannot be predicted here.
