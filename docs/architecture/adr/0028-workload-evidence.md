# ADR 0028: Workload evidence

- **Status:** Accepted (Phase 9, 2026-12-25)

## Context

Engines expose different, cumulative statistics; raw statements can contain personal data; and
advice that looks certain without a trial would mislead.

## Decision

- A capture is an immutable copy of what the engine reports, with what it could not read.
- Statements are normalised in the connector SDK; raw text never reaches the backend.
- Analysis is computed when read, from the stored capture, so rules can improve.
- Recommendations carry evidence and a verification step, are never applied, and never claim
  high confidence.
- Plans are estimates only (`EXPLAIN` without `ANALYZE`).

## Consequences

Claims about speed need the isolated experiments of Phase 10.
