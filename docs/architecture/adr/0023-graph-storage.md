# ADR 0023: Dependency graphs as immutable versions in PostgreSQL

- **Status:** Accepted (Phase 5, 2026-12-11)

## Context

The dependency graph joins source scans and schema snapshots. It must be explainable (which
inputs produced this edge?), tenant-isolated like everything else, and fast enough to traverse
interactively. A graph database (Neo4j and similar) would add a second stateful service to run,
secure and back up; Phase 0 ruled out unnecessary services.

## Decision

- Graphs are stored in the internal PostgreSQL, in four tables: `dependency_graphs` (version,
  stats, warnings, limitations), `graph_inputs` (exactly which scans and snapshots it was built
  from), `graph_nodes` and `graph_edges`. Evidence is inline JSONB on the edge, capped at 50
  items plus a total count.
- Each build writes a **new immutable version**; nothing is updated in place. The application
  role has SELECT, INSERT and DELETE only. A graph is `stale` when newer inputs exist.
- Inputs reference scans and snapshots with `ON DELETE CASCADE`, and a trigger deletes the
  graph when any of its inputs goes, so no graph outlives the data that explains it.
- All five tables (including `source_calls`) have row-level security on `org_id` and
  same-organization triggers, like the rest of the schema ([ADR 0006](0006-tenant-isolation.md)).
- Traversals run in the API process on an in-memory copy of the graph, loaded once and kept in
  a small LRU cache keyed by organization and graph id (safe because versions never change).
- Builds run in the worker as jobs ([ADR 0018](0018-job-state-in-database.md)), one per project
  at a time; a build that sees its inputs change queues a follow-up.

## Consequences

- No new service. Backups, isolation and auditing cover graphs automatically.
- Every version is stored in full, so storage grows with build count. Retention (keeping the
  last N versions) is not implemented yet.
- Very large graphs are bounded by API-process memory; the measured synthetic graph of 29 000
  nodes and 75 000 edges builds in under a second in memory (see
  [dependency-graph.md](../../dependency-graph.md#performance)). Graphs much larger than that
  have not been measured.
