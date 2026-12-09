# Supported database matrix

**No external database connector is implemented yet.** Connectors arrive in Phase 2 (first
group) and Phase 16 (the rest). From Phase 2 onward this file will be generated from adapter
metadata and real-instance conformance results; a connector is marked *Supported* only after its
conformance suite passes against a real database instance, with the CI run linked as evidence.

Statuses: Supported · Partially supported · Experimental · Planned · Unsupported.

| Database | Family | Status | Planned phase |
|---|---|---|---|
| PostgreSQL | Relational | Planned | 2 |
| MySQL | Relational | Planned | 2 |
| SQLite | Relational | Planned | 2 |
| MongoDB | Document | Planned | 2 |
| Redis | Key-value | Planned | 2 |
| MariaDB, Microsoft SQL Server, CockroachDB | Relational | Planned | 16 (group 2) |
| Elasticsearch, OpenSearch | Search | Planned | 16 (group 2) |
| ClickHouse, DuckDB | Analytical | Planned | 16 (group 2) |
| Oracle Database | Relational | Planned | 16 (group 3) |
| Apache Cassandra, ScyllaDB | Wide-column | Planned | 16 (group 3) |
| Neo4j | Graph | Planned | 16 (group 3) |
| Amazon DynamoDB | Key-value | Planned | 16 (group 3) |
| Snowflake, Google BigQuery | Analytical | Planned (needs paid cloud accounts to test; requires approval) | 16 (group 3) |
| All other databases listed in the Phase 0 report | — | Planned | 16 |

Note: the PostgreSQL instance DBChangeLab uses for its *own* metadata is not a connector and
does not count as PostgreSQL support.
