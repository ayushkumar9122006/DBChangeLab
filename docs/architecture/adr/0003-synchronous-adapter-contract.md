# ADR 0003: Synchronous adapter contract, executed in workers

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Most official drivers across the target ecosystem are synchronous (cassandra-driver, snowflake-connector, google-cloud-bigquery, pyodbc). A synchronous contract keeps every adapter uniform. Adapters run in worker processes; the API calls them only for short operations through a bounded thread pool with hard timeouts.

## Where it lives

Applies from Phase 2 (`connectors/`).
