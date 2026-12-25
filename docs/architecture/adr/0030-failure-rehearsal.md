# ADR 0030: Failure rehearsal

- **Status:** Accepted (Phase 11, 2026-12-25)

## Context

The architecture report planned fault injection (kill, network, lock, disk) in sandboxes.
The sandboxes of ADR 0029 are database copies, not servers or machines.

## Decision

- Inject only what can really be produced on a copy: a lost session and a held lock.
- Compare against an uninterrupted run on a second copy, not against a guess of the result.
- Store rehearsals with experiments, sharing job, limits, permissions and cleanup tracking.

## Consequences

Disk, resource and server failures need disposable database servers and remain unimplemented.
