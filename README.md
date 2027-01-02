# DBChangeLab

**Know the Impact. Rehearse the Failure. Verify the Change.**

DBChangeLab is an open-source, application-aware database change intelligence platform. It is
being built to connect application code, database structure, migrations, compatibility, data
contracts, workload evidence, safe experiments, deployment risk and post-deployment verification
into one workflow, across many database engines (relational, document, key-value, search,
analytical, graph and time-series), without forcing them into a single relational model.

> **Status: release 0.1.0.**
> Thirty-four real connectors exist (VictoriaMetrics, Apache Pinot, JanusGraph, H2, Aerospike,
> PostgreSQL, MySQL, MariaDB, CockroachDB, YugabyteDB, TiDB,
> SQLite, DuckDB, ClickHouse, TimescaleDB, MongoDB, CouchDB, Redis, Valkey, Elasticsearch,
> OpenSearch, Neo4j, Cassandra, ScyllaDB, Trino, ArangoDB, InfluxDB, Firebird, QuestDB, Prometheus, Solr, Memgraph, Presto, Apache Druid) for connecting, testing,
> read-only access, metadata discovery, schema snapshots, fingerprints and diffs. Python,
> JavaScript, TypeScript, Java, Kotlin, Go, C#, Ruby and PHP code from GitHub, GitLab and Bitbucket can be analysed for database usage, and the
> results are joined with schema snapshots into a dependency graph with blast-radius analysis.
> Migrations can be analysed statically for their impact and for compatibility across
> application versions, data contracts can be run against SQL engines and MongoDB, and workload statistics, plans and
> index advice are available for PostgreSQL, MySQL and SQLite.
> Changes can be tried on disposable copies of PostgreSQL, MySQL, MariaDB and SQLite test databases. Lost connections and lock
> timeouts can be rehearsed there too. An analysed change gets a
> verdict from that evidence. After deployment the result is
> compared with the baseline and the prediction. The evidence can be exported as a change
> passport. An assistant explains a change
> from that evidence. Other databases are not implemented.
> See [docs/status.md](docs/status.md) for exactly what works today and
> [docs/database-support-matrix.md](docs/database-support-matrix.md) for connector status.

## Screenshots

The database is demonstration data: a fictional shop ("Demo Shop"). The application code is
this repository, scanned from GitHub, including its [`demo/`](demo/) services and test SQL.

**Drift found by the scheduler:** a column and an index were added behind the platform's back.

![Snapshot history and the difference between two versions](docs/images/drift.png)

**What a change breaks:** dropping `orders.status`, with the code that depends on it.

![Change impact analysis listing the dependent code](docs/images/change-impact.png)

**The verdict:** blocked, and it says which evidence is still missing.

![Deployment risk verdict BLOCK with its reasons](docs/images/risk.png)

**The dependency graph** around the `orders` table.

![Dependency graph of code and database objects](docs/images/dependency-graph.png)

## How it works

A change goes through evidence before it gets a verdict, and is checked again after it ships:

```mermaid
flowchart LR
    DB[(Your database)] -->|read-only| SNAP[Schema snapshot]
    SNAP -->|scheduled| DRIFT[Drift detection]
    REPO[Code repository] --> SCAN[Source analysis]
    SNAP --> GRAPH[Dependency graph]
    SCAN --> GRAPH
    CHANGE[Proposed migration or SQL] --> IMPACT[Impact analysis]
    GRAPH --> IMPACT
    IMPACT --> COMPAT[Compatibility]
    IMPACT --> EXP[Experiments on disposable copies]
    COMPAT --> RISK{Deployment risk<br/>PASS · WARNING · BLOCK · INCONCLUSIVE}
    EXP --> RISK
    RISK --> DEPLOY[You deploy]
    DEPLOY --> VERIFY[Post-deployment verification]
    VERIFY --> PASSPORT[Change passport]
```

The moving parts:

```mermaid
flowchart LR
    B[Browser] --> N[nginx: React app and /api proxy]
    N --> API[FastAPI]
    API --> PG[(PostgreSQL<br/>row-level security)]
    API -->|job id| R[(Redis)]
    R --> W[Worker and scheduler]
    W --> PG
    W -->|read-only| T[(Target databases)]
    W --> GH[GitHub, GitLab, Bitbucket]
```

Drift detection: pick a connection in the database explorer and turn on **Automatic snapshots**
(every hour to every 30 days through the API). The database is read on that schedule; a new
version is stored, and recorded in the audit log as `schema.drift_detected`, only when the
schema differs from the latest one. No alert is sent: look at the history or the audit log.

## What works today

- Accounts with secure server-side sessions (Argon2id, HttpOnly cookies, CSRF protection,
  rate-limited login, session revocation).
- Two-factor login, which an organization can require, and invitations by link or email.
- Organizations, membership and role-based access control (owner, admin, maintainer, analyst,
  viewer), and projects.
- Tenant isolation, enforced in the service layer **and** by PostgreSQL row-level security.
- Sign-in with a password and two-factor authentication, or through an OpenID Connect provider.
- An append-only audit log of security-relevant actions, viewable by organization admins.
- Database connections for all 34 engines (not every feature works on every engine, see the
  [support matrix](docs/database-support-matrix.md)): a pluggable adapter
  SDK with engine-specific capabilities, read-only sessions enforced on the server where the
  engine allows it, TLS, client certificates and SSH tunnels (main engines), SSRF protection, envelope-encrypted credentials and connection tests
  that report version, permissions and effective capabilities. Every claimed engine version is
  verified by a conformance suite against real instances.
- Metadata discovery in each engine's own terms (PostgreSQL schemas, tables, partitions,
  indexes, constraints, routines, policies...; MySQL tables, indexes, routines, triggers, events;
  SQLite tables, indexes, triggers; MongoDB collections, indexes, validators and sampled field
  structure; Redis server settings, modules, keyspaces, functions and sampled key patterns), run
  as cancellable background jobs with progress and retries.
- Versioned, immutable schema snapshots with canonical fingerprints, a database explorer,
  schema diffs (also across environments of the same engine), scheduled drift checks with alerts
  by email or webhook, and a capability matrix showing
  on which engine versions each capability level was confirmed.
- Static source analysis of public GitHub, GitLab and Bitbucket repositories (private GitHub ones through a
  least-privilege GitHub App, GitLab and Bitbucket ones with an access token), by hand or on every push: which endpoints, background jobs, ORM models and migrations touch
  which tables, collections and Redis key patterns. Each finding has a certainty
  (exact / inferred / uncertain) and links to the lines at the scanned commit. Code is not stored.
  Supported languages and libraries, and what is not covered, are listed in
  [docs/source-analysis.md](docs/source-analysis.md).
- An application–database dependency graph built from those scans and the schema snapshots:
  blast radius ("what may break if `orders.status` changes"), dependencies and paths, with
  confirmed / inferred / uncertain edges and the evidence behind each one, drawn with React
  Flow. See [docs/dependency-graph.md](docs/dependency-graph.md).
- Migration intelligence: static analysis of SQL, Alembic, Django, Rails, Laravel, Doctrine, EF Core, Knex, Sequelize and TypeORM migrations (or proposed
  SQL) against a schema snapshot: data loss, breaking renames and type changes, lock and
  rewrite behaviour, and the code that depends on what changes. Nothing is executed. See
  [docs/migration-analysis.md](docs/migration-analysis.md).
- Cross-version compatibility: running and new application versions against the current,
  expanded and migrated schema, with rollout scenarios and an expand-and-contract sequence. See
  [docs/compatibility.md](docs/compatibility.md).
- Data contracts: versioned rules on the data, run read-only, with violation counts, redacted
  samples, before-and-after comparison and an evidence report. See
  [docs/data-contracts.md](docs/data-contracts.md).
- Workload intelligence: captured query statistics with values removed, regression comparison,
  index recommendations with their evidence, and query plans without execution. See
  [docs/workload-intelligence.md](docs/workload-intelligence.md).
- Experiments: a change applied to a disposable copy of a test database, with query latency and
  plans before and after, and a report; the copy can be filled with made-up rows. See [docs/experiments.md](docs/experiments.md).
- Failure rehearsal: interrupt a change or block it with a lock on copies, try the recovery and
  check schema, data and contracts. See [docs/failure-rehearsal.md](docs/failure-rehearsal.md).
- Deployment risk: PASS, WARNING, BLOCK or INCONCLUSIVE for an analysed change, with duration
  ranges, locking and confidence. See [docs/deployment-risk.md](docs/deployment-risk.md).
- Post-deployment verification: whether the change arrived, what else changed, query latency,
  contracts and prediction against outcome. See
  [docs/post-deployment-verification.md](docs/post-deployment-verification.md).
- Change passports: the evidence about a change, sealed with a hash, optionally signed, exported as JSON,
  Markdown, HTML or PDF. See [docs/change-passport.md](docs/change-passport.md).
- An assistant that answers questions about a change from stored evidence, with citations; an
  optional, off-by-default Claude layer for free-form questions. See
  [docs/assistant.md](docs/assistant.md).
- A React web app for all of the above.
- Docker Compose stack (API, worker, web, PostgreSQL, Redis), a production stack with
  backup, restore and key rotation, [Kubernetes manifests](infrastructure/kubernetes/README.md)
  (tried on a local cluster only), and CI. Test results are in the
  [test report](docs/release/test-report.md).

## Quick start (Docker)

```bash
cp .env.example .env
```

```bash
docker compose up --build --wait
```

Open http://localhost:8080 and create an account. To check the running stack from the command
line:

```bash
scripts/smoke-test.sh
```

Behind a TLS-intercepting corporate proxy, image builds need that proxy's CA bundle; see
[docs/development.md](docs/development.md#building-images-behind-a-corporate-proxy).

## Production

[`infrastructure/production`](infrastructure/production) is a separate Compose stack with TLS,
secrets in files, backups and monitoring. See [deployment](docs/deployment.md) and
[operations](docs/operations.md).

## Repository layout

| Path | Contents |
|---|---|
| `backend/` | FastAPI modular monolith (API, worker and migration roles), Alembic migrations, tests |
| `connectors/` | Adapter SDK, database connectors, conformance suite and its test containers |
| `analysis/` | Source analysis library (tree-sitter, sqlglot), detectors, golden tests |
| `demo/` | Demonstration application (Python and TypeScript services; demonstration data only) |
| `frontend/` | React + TypeScript + Vite single-page app, tests |
| `infrastructure/docker/` | Container images and the nginx configuration |
| `infrastructure/production/` | Production Compose stack and its scripts |
| `infrastructure/kubernetes/` | Kubernetes manifests |
| `scripts/` | Smoke test and developer scripts |
| `docs/` | Architecture, decisions, guides, phase reports |

## Documentation

- After release 0.1.0: [reports](docs/reports/)
- Release 0.1.0: [checklist](docs/release/release-checklist.md) ·
  [known limitations](docs/release/known-limitations.md) · [tests](docs/release/test-report.md) ·
  [security](docs/release/security-report.md) · [performance](docs/release/performance-report.md) ·
  [architecture](docs/architecture/final-architecture-report.md)
- [Deployment](docs/deployment.md) and [operations](docs/operations.md)
- [Phase 0 architecture report](docs/architecture/phase-0-architecture-report.md)
- [Architecture decision records](docs/architecture/adr/)
- [Implementation status](docs/status.md)
- [Development guide](docs/development.md) · [Testing guide](docs/testing.md)
- [Configuration reference](docs/configuration.md)
- [Security model](docs/security.md)
- [Supported databases](docs/database-support-matrix.md) · [Adapter development](docs/adapter-development.md)
- [Source analysis: coverage and limitations](docs/source-analysis.md)
- [Dependency graph](docs/dependency-graph.md)
- [Migration intelligence and change impact](docs/migration-analysis.md)
- [Cross-version compatibility](docs/compatibility.md)
- [Data contracts](docs/data-contracts.md)
- [Workload intelligence](docs/workload-intelligence.md)
- [Experiments and benchmarks](docs/experiments.md)
- [Failure rehearsal and recovery](docs/failure-rehearsal.md)
- [Deployment risk](docs/deployment-risk.md)
- [Post-deployment verification](docs/post-deployment-verification.md)
- [Change passport](docs/change-passport.md)
- [Assistant and duration baseline](docs/assistant.md)
- [Phase reports](docs/reports/)
- [Contributing](CONTRIBUTING.md)

## Contributing

Contributions are welcome. [CONTRIBUTING.md](CONTRIBUTING.md) covers setting up, the checks CI
runs, adding a database connector, and what would be most useful to build next.

## Licence

[Apache License 2.0](LICENSE)
