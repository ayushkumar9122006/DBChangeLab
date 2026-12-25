# ADR 0035: Group 2 connectors

- **Status:** Accepted (Phase 16, 2026-12-25). Extends [ADR 0013](0013-capability-model.md) and
  [ADR 0016](0016-read-only-layers.md).

## Decision

- Protocol-compatible engines are **separate adapters**. MariaDB reuses the MySQL session and
  CockroachDB the PostgreSQL session, but each has its own catalog handling, capability
  declaration and conformance targets, and refuses a server of the other engine.
- Capabilities not implemented for a new engine (workload capture, plans, experiments, change
  analysis) are declared unsupported; nothing is inherited from the base adapter.
- DuckDB is opened read-only with external access disabled and its configuration locked, in the
  same allowed directories as SQLite.
- ClickHouse runs every statement with `readonly=1`.
- Elasticsearch and OpenSearch have no read-only mode: the adapter exposes only search and
  count and refuses server-side scripts; the account's privileges are the real protection.
- One adapter per search engine, each with its official client.
- Microsoft SQL Server is not built: running its server to test it means accepting Microsoft's
  licence, which is the owner's decision. A connector without that test would not be listed.

## Consequences

The conformance job now starts about two dozen database containers and needs roughly 30 GB of
images. CockroachDB is tested as a single node from Cockroach Labs' image, under their licence.
