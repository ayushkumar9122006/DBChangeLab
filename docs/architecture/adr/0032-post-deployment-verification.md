# ADR 0032: Post-deployment verification

- **Status:** Accepted (Phase 13, 2026-12-25)

## Context

The platform does not deploy changes and has no monitoring agent in the target database.

## Decision

- Compare the snapshots, workload captures and contract runs users already take; add no new
  database access.
- Pin the baseline at approval; accept only evidence captured after the stated deployment time.
- Query latency after deployment is the difference of the cumulative statistics.
- Runs are appended, never overwritten.
- Never roll back.

## Consequences

Monitoring is manual, and errors are only as good as what the user reports.
