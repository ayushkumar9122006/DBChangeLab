# ADR 0029: Experiment isolation

- **Status:** Accepted (Phase 10, 2026-12-25)

## Context

Trying a change needs write access, the most dangerous thing the platform can hold. Engines
isolate differently, and DBChangeLab provisions no infrastructure.

## Decision

- Each engine provides its own disposable copy, or the experiment is refused.
- PostgreSQL clones with `CREATE DATABASE … TEMPLATE` using a non-superuser that owns the
  source; the server's own privilege checks are the main barrier, the statement allow-list the
  second.
- SQLite works on a file copy.
- The write path lives only in `run_experiment`; ordinary sessions remain read-only.
- The copy's name is recorded before it is created, so leftovers can be found and dropped.

## Consequences

The user must supply a test database with data. MySQL needs another method and is refused
until one is designed.
