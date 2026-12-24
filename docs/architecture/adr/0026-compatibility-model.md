# ADR 0026: Cross-version compatibility model

- **Status:** Accepted (Phase 7, 2026-12-24)

## Context

A migration can suit the new application and break the old one that still runs during a
rollout. The platform has static scans and schema snapshots, not running applications.

## Decision

- An application version is a stored **source scan**; a schema version is **derived** by
  applying migration operations to a snapshot.
- Compatibility is checked from the scan's facts directly, not from the dependency graph, which
  is built from one version of the code.
- Three schema versions, including a proposed **expand** state, so expand-and-contract is
  evaluated rather than only suggested.
- The best status is `no_issue_found`, never "compatible". A rollout order is recommended only
  when every step has no issue found.
- Reports are immutable and deleted with any snapshot or scan they used.
