# DBChangeLab — Phase 0 Architecture and Implementation Report

> **Status:** Phase 0 (planning only). No product code has been written.
> **Approval required:** Yes. Implementation (Phase 1) starts only after review and approval of this document, including the decisions in §14.
> **Date:** 2026-12-09

---

## Table of contents

1. [Repository inspection](#1-repository-inspection)
2. [Proposed system architecture](#2-proposed-system-architecture)
3. [Universal database adapter design](#3-universal-database-adapter-design)
4. [Database-family support strategy](#4-database-family-support-strategy)
5. [Initial connector implementation plan](#5-initial-connector-implementation-plan)
6. [Application source-code intelligence architecture](#6-application-source-code-intelligence-architecture)
7. [Cloud-native deployment architecture](#7-cloud-native-deployment-architecture)
8. [Security and multi-tenancy design](#8-security-and-multi-tenancy-design)
9. [Backend and frontend architecture](#9-backend-and-frontend-architecture)
10. [Internal data model](#10-internal-data-model)
11. [Testing strategy](#11-testing-strategy)
12. [Development roadmap](#12-development-roadmap)
13. [Technical risks and trade-offs](#13-technical-risks-and-trade-offs)
14. [Decisions that need your approval](#14-decisions-that-need-your-approval)
15. [Initial repository structure](#15-initial-repository-structure)

---

## 1. Repository inspection

### 1.1 Findings

| Item | Finding |
|---|---|
| Repository contents | **Empty.** No files, no commits. |
| Git | Local branch `claude/lucid-einstein-983j6t`, no commits. Remote `origin` → `github.com/ayushkumar9122006/DBChangeLab`; GitHub reports default branch `main`, size 0, **public** visibility. |
| Existing framework / dependencies / config / tests | None. Nothing to preserve or migrate. |
| Python | 3.13.x installed; `uv` and `poetry` available. |
| Node | Node 22 LTS, npm 10, pnpm 10. |
| Java / Go | OpenJDK 21, Go 1.24 (useful for testing Java/Go source parsers later). |
| Docker | CLI 29.x and Compose v5 plugin installed; `dockerd`/`containerd` binaries present but **the daemon is not running** in this session container. |
| Local database binaries | PostgreSQL 16 client/server binaries and Redis 7.0 server are installed. MySQL and MongoDB are **not** installed. |
| Resources | 4 vCPU, ~15 GiB RAM, ample disk. |

### 1.2 Implications

- There is no existing work to overwrite; the structure in §15 can be created cleanly.
- **The repository is public.** Anything pushed is world-readable. This reinforces the rule that no credentials, `.env` files, or customer data ever enter the repository. If you intended it to be private, change the visibility on GitHub before Phase 1.
- **Real-instance connector testing in this environment:** the Docker daemon is not running yet. In Phase 1 I will try to start `dockerd` here (the binaries exist and the session runs as root). If that fails, the fallback is:
  - PostgreSQL and Redis: use the locally installed binaries for integration tests.
  - MySQL and MongoDB: run real-instance tests in GitHub Actions service containers, which is where the authoritative conformance evidence should live anyway.
  I will not mark a connector as supported until its conformance suite has passed against a real instance somewhere and the evidence (CI run link) is recorded in the support matrix.

---

## 2. Proposed system architecture

### 2.1 Architectural style

**Modular monolith + independently scalable workers.**

- One backend codebase (`backend/`) with strictly bounded modules (auth, projects, connections, discovery, schema, source_analysis, dependency_graph, migrations, compatibility, contracts, workloads, experiments, recovery, risk, verification, passports, ai, jobs).
- The same codebase runs in different **process roles**: `api`, `worker` (several queues), `scheduler`. Each role is a separate container in deployment and scales independently.
- **Connectors are a separate Python package** (`connectors/`, distribution `dbchangelab-connectors`) that the backend depends on. The backend core never imports a database driver directly. This is the enforcement mechanism for "not tied to one database engine".

Microservices are deliberately not introduced. The two places where a real process boundary *is* justified are kept as worker roles, not services:
1. **Repository scanning** (untrusted source code, CPU-heavy) → `scan` queue, isolated workers.
2. **Experiments / failure rehearsal** (needs a container runtime, potentially dangerous) → `experiment` queue, dedicated workers with access to a sandbox provider.

### 2.2 Component diagram

```
                              ┌──────────────────────────────┐
  Browser ── HTTPS ──────────▶│  web (React SPA, static)     │
                              └──────────────┬───────────────┘
                                             │ /api/v1 (JSON, cookie session + CSRF)
                              ┌──────────────▼───────────────┐
                              │  api  (FastAPI, stateless)   │
                              │  auth · RBAC · tenancy       │
                              │  domain modules (read paths, │
                              │  short operations)           │
                              └───┬──────────┬───────────┬───┘
                     enqueue jobs │          │ SQL       │ presigned URLs
                              ┌───▼───┐  ┌───▼──────────────┐  ┌─────────────────┐
                              │ Redis │  │ Internal Postgres│  │ Object storage  │
                              │broker │  │ (DBChangeLab's   │  │ (S3-compatible: │
                              └───┬───┘  │  own metadata)   │  │ snapshots, repo │
                                  │      └───▲──────────────┘  │ indexes, passport│
          ┌───────────────────────┼──────────┼─────────────┐   │ exports, logs)  │
          │                       │          │             │   └───────▲─────────┘
   ┌──────▼──────┐  ┌─────────────▼┐  ┌──────┴──────────┐  │           │
   │ worker:     │  │ worker:      │  │ worker:         │  │           │
   │ default     │  │ scan         │  │ experiment      │──┼───────────┘
   │ (discovery, │  │ (git clone,  │  │ (sandbox        │  │
   │ analysis,   │  │ parsing)     │  │ orchestration,  │  │
   │ passports)  │  │              │  │ failure inject) │  │
   └──────┬──────┘  └──────────────┘  └───────┬─────────┘  │
          │ dbchangelab-connectors            │ SandboxProvider (Docker / Kubernetes)
          ▼                                   ▼
   ┌────────────────────────────┐   ┌──────────────────────────────┐
   │ External databases          │   │ Ephemeral experiment         │
   │ (customer-owned; read-only  │   │ instances (same engine/ver.) │
   │  by default)                │   │ + Toxiproxy for net faults   │
   └────────────────────────────┘   └──────────────────────────────┘

   All roles → OpenTelemetry (traces, metrics, logs) → OTel Collector → backend of choice
```

### 2.3 Internal vs external databases (hard separation)

| | Internal metadata DB | External databases |
|---|---|---|
| Purpose | DBChangeLab's own users, orgs, projects, connection metadata, snapshots, graph, jobs, audit | The customer's databases being analysed |
| Engine | PostgreSQL only | Any engine with an adapter |
| Access layer | SQLAlchemy 2.0 + Alembic, in `backend/app/core/db` | `dbchangelab-connectors` adapters only, native drivers |
| Credentials | Platform config (env / secret manager) | Encrypted per-connection secrets (§8.3) |
| Code rule | Domain modules use repositories over SQLAlchemy | Domain modules never import drivers; they call adapter protocols |

An import-linter rule (enforced in CI) will forbid `backend/app/**` from importing `psycopg`, `pymongo`, `redis`, etc. except in `core/db` (internal Postgres) and `jobs` (Redis broker).

### 2.4 The central workflow and where each differentiator lives

```
Project ─▶ Connections ─▶ Discovery ─▶ SchemaSnapshot ─┐
   │                                                   ├─▶ Dependency Graph (D1)
   └─▶ Repositories ─▶ Source Scan ─▶ AccessFacts ─────┘           │
                                                                   ▼
Migration / proposed change ─▶ ChangeSet (parsed per engine) ─▶ Change Analysis
                                                                   │
        ┌──────────────┬──────────────┬──────────────┬─────────────┼───────────────┐
        ▼              ▼              ▼              ▼             ▼               ▼
  Compatibility   Data contracts  Experiments &   Failure       Deployment     (evidence)
  simulator (D2)  (D3)            benchmarks      rehearsal(D4) risk (D5)
        └──────────────┴──────────────┴──────────────┴─────────────┘
                                       ▼
                       Approval ─▶ Deployment record ─▶ Post-deploy verification (D6)
                                       ▼
                               Change Passport (D7)
```

Every analysis step produces **Findings** that carry `evidence[]`, `confidence`, and an explicit outcome (`pass | warning | block | inconclusive`). This uniform finding/evidence model is what makes the AI assistant, CI status checks and Change Passport possible without bespoke glue for each feature.

---

## 3. Universal database adapter design

### 3.1 Design principles

1. **No universal relational model.** Adapters expose their engine's *native* object model. Cross-engine code operates on a small generic envelope (object kind, path, attributes) plus family-specific vocabularies.
2. **Capabilities are declared and verified, not assumed.** Each feature is an optional protocol; a capability is "supported" only if the adapter implements the protocol *and* the conformance suite proves it.
3. **Static declaration + runtime probe.** What the adapter *can* do (static) is distinguished from what it *can do on this connection* (depends on server version, edition, privileges, extensions such as `pg_stat_statements`).
4. **Failure containment.** An adapter that fails to import, connect, or behave correctly degrades to `unavailable` for that adapter only.
5. **Native errors are preserved.** Normalised error classes wrap — never replace — native codes.

### 3.2 Package layout

```
connectors/
  pyproject.toml                       # distribution: dbchangelab-connectors
  src/dbchangelab_connectors/
    sdk/                               # the contract (stable, versioned)
      adapter.py                       # Adapter base, AdapterInfo
      capabilities.py                  # Capability keys, levels, CapabilityProfile
      config.py                        # ConnectionConfig base, secret field marker
      protocols.py                     # optional feature protocols (below)
      catalog.py                       # CatalogObject envelope, family vocabularies
      changes.py                       # ChangeOperation model
      errors.py                        # normalised error hierarchy
      redaction.py                     # secret redaction utilities
      auth.py / transport.py           # pluggable auth providers & transports
      registry.py                      # discovery via entry points
    relational/{postgresql,mysql,sqlite,...}/
    document/{mongodb,...}/
    key_value/{redis,...}/
    search/  analytical/  graph/  time_series/
  conformance/                         # reusable pytest conformance suite
```

Each engine's driver is an **optional extra** (`dbchangelab-connectors[postgresql]`, `[mongodb]`, …) so a missing or broken driver only disables that adapter.

### 3.3 Registration and discovery

- Adapters register via Python **entry points** (`[project.entry-points."dbchangelab.adapters"]`). Third-party adapters can be installed without modifying the core.
- The registry loads entry points lazily, catches import errors per adapter, and records `{adapter_id, status: available|unavailable, reason}`.
- `GET /api/v1/adapters` returns the registry, including unavailable adapters with reasons, so the frontend lists engines dynamically.

### 3.4 Adapter metadata

```python
class AdapterInfo(BaseModel):
    id: str                    # "postgresql", "mongodb", "redis"
    display_name: str
    family: DatabaseFamily     # relational | document | key_value | wide_column | search
                               # | analytical | graph | time_series
    engine: str                # wire/engine identity
    derived_from: str | None   # e.g. "cockroachdb" derived_from "postgresql" (protocol reuse only)
    driver: DriverInfo         # package, version, licence
    tested_versions: list[VersionRange]   # filled from conformance evidence, not by hand
    query_languages: list[str] # ["sql:postgresql"], ["mql"], ["redis-commands"], ["cypher"]
    sdk_version: str           # contract version the adapter targets
    support_status: SupportStatus  # supported | partial | experimental | planned | unsupported
```

### 3.5 Connection configuration schemas → dynamic forms

Each adapter defines a Pydantic model for its configuration. The backend exports it as **JSON Schema** with UI hints; the frontend renders forms from it.

```python
class PostgresConfig(ConnectionConfig):
    host: str
    port: int = 5432
    database: str
    username: str
    password: SecretField[str] | None = None          # x-secret: true, write-only
    sslmode: Literal["disable","require","verify-ca","verify-full"] = "verify-full"
    ssl_root_cert: SecretField[str] | None = None
    application_name: str = "dbchangelab"
    connect_timeout_s: int = Field(10, ge=1, le=120)
    statement_timeout_ms: int = Field(30_000, ge=100)
    auth: AuthMethod = Field(discriminator="kind")    # password | aws_rds_iam | gcp_iam | azure_ad | cert
    transport: Transport = Direct()                   # direct | ssh_tunnel | cloud_connector
```

- Fields marked `SecretField` are emitted with `"x-secret": true`, `"writeOnly": true`. They are split off on save into the encrypted secret store and never returned by the API.
- UI hints (`x-ui-group`, `x-ui-order`, `x-ui-widget`) keep forms usable without hard-coding a form per engine.
- Auth methods and transports are **shared, pluggable components** composed into adapter configs — this is how managed services are supported without duplicate engines (§4.3).

### 3.6 Core contract (every adapter)

```python
class Adapter(ABC):
    info: ClassVar[AdapterInfo]
    config_model: ClassVar[type[ConnectionConfig]]
    declared_capabilities: ClassVar[CapabilityProfile]

    def open(self, config, secrets, *, mode: AccessMode = READ_ONLY) -> Session: ...
    # Session is a context manager: guaranteed cleanup, idempotent close.

class Session(Protocol):
    def health(self) -> HealthReport: ...                 # latency, server reachable
    def server_info(self) -> ServerInfo: ...              # version, edition, flavour (e.g. "aurora")
    def probe_capabilities(self) -> CapabilityProfile: ...# runtime-effective capabilities
    def check_permissions(self) -> PermissionReport: ...  # which features the account can use, and why not
    def close(self) -> None: ...
```

### 3.7 Optional feature protocols

A capability is backed by a protocol. The registry checks (via `isinstance` on runtime-checkable protocols) that every declared capability has an implementation; the conformance suite then exercises it.

| Protocol | Purpose | Example engine-native implementation |
|---|---|---|
| `MetadataDiscovery` | Enumerate native objects into `CatalogObject`s | PG `pg_catalog`; Mongo `listCollections` + `$sample`; Redis `SCAN`/`TYPE`/`TTL` |
| `SchemaCanonicalizer` | Engine-specific canonical form for fingerprints | Strip OIDs, normalise default expressions, sort index keys |
| `ChangeParser` | Parse a migration/command artefact into `ChangeOperation`s | sqlglot dialect parse; Mongo migration JSON/JS ops |
| `ChangeAnalyzer` | Engine-specific semantics of a change (locking, rewrite, online/offline) | PG: "ADD COLUMN with volatile default rewrites table"; MySQL: `ALGORITHM=INSTANT/INPLACE/COPY` |
| `QueryExecutor` | Bounded, permission-checked execution of read queries | `SELECT` with statement timeout & row cap; Mongo `find` with `maxTimeMS` |
| `PlanExplainer` | Native explain output + normalised summary | PG `EXPLAIN (FORMAT JSON)`; MySQL `EXPLAIN FORMAT=JSON`; Mongo `explain("queryPlanner")` |
| `WorkloadSource` | Read workload evidence | `pg_stat_statements`; `performance_schema.events_statements_summary_by_digest`; Mongo profiler; Redis `INFO commandstats` / `SLOWLOG` |
| `IndexAnalyzer` | Index usage/size/redundancy | `pg_stat_user_indexes`; `$indexStats`; `sys.schema_unused_indexes` |
| `ContractExecutor` | Compile & run data contracts natively | SQL `WHERE NOT (...)`; Mongo aggregation `$match` |
| `ExperimentIsolation` | Strategies the engine supports for safe experiments | `ephemeral_instance`, `transaction_rollback` (PG DDL only), `scratch_database`, `snapshot_clone` |
| `FailureInjection` | Supported failure scenarios for the engine | lock contention, connection kill, statement timeout |
| `SizeEstimator` | Object sizes/row counts for risk estimates | `pg_class.reltuples`, `pg_total_relation_size`; `collStats`; `MEMORY USAGE` sampling |

### 3.8 Capability model

```python
class CapabilityLevel(StrEnum):
    SUPPORTED = "supported"; PARTIAL = "partial"; UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"            # not probed yet / probe failed

class CapabilityStatus(BaseModel):
    key: str                       # "metadata.discovery", "workload.capture", "plan.explain", ...
    level: CapabilityLevel
    conditions: list[Condition]    # min server version, edition, extension, privilege
    limitations: list[str]         # human-readable, shown in UI and passports
    evidence: list[EvidenceRef]    # conformance run ids that prove it
```

Capability keys are hierarchical and granular, e.g.:

```
connection.tls  connection.ssh_tunnel  connection.read_only_enforced
metadata.discovery  metadata.relational.foreign_keys  metadata.document.inferred_fields
metadata.document.validators  metadata.kv.key_patterns
schema.snapshot  schema.fingerprint  schema.diff
change.parse  change.analysis.locking  change.analysis.online_ddl
transactions  transactions.ddl
plan.explain  plan.explain_analyze_isolated
workload.capture  workload.fingerprint  index.analysis
contracts.execute  experiment.isolation.ephemeral_instance  experiment.isolation.transaction_rollback
failure.connection_loss  failure.lock_timeout  failure.process_kill  failure.disk_exhaustion
recovery.rehearsal  verification.post_deploy
```

Three layers are combined for display:

1. **Declared** (static, in code) — what the adapter implements.
2. **Proven** (from conformance evidence) — on which engine versions it passed.
3. **Effective** (runtime probe per connection) — e.g. `workload.capture = unsupported` because `pg_stat_statements` is not installed, with the remediation text.

The UI and APIs only ever show the *effective* level, and every feature checks it server-side before running. A button being visible is never treated as proof of support (Part 0.3).

### 3.9 Native metadata representation (no forced relational model)

The generic envelope:

```python
class CatalogObject(BaseModel):
    kind: str                       # namespaced vocabulary: "relational.table", "document.collection",
                                    # "kv.key_pattern", "search.index", "graph.label", "ts.measurement",
                                    # or engine-specific "postgresql.sequence", "mongodb.validator"
    path: tuple[str, ...]           # native identity: ("appdb","public","orders","email")
    native_type: str | None         # "varchar(255)", "BSON string (inferred, 98%)", "hash"
    structural: dict[str, Any]      # attributes that define the object → included in fingerprint
    statistical: dict[str, Any]     # row counts, sizes, sampled distributions → excluded from fingerprint
    native: dict[str, Any]          # raw engine metadata, preserved losslessly
    children: list[CatalogObject]
    provenance: Provenance          # declared (catalog) | inferred (sampling, with sample size/confidence)
```

Key points:

- **Declared vs inferred structure is explicit.** A PostgreSQL column is `declared`. A MongoDB field discovered by sampling 1,000 documents is `inferred` with presence ratio and type distribution; a Redis key pattern (`user:{id}:session`) is `inferred` from bounded `SCAN` sampling.
- **`native` is never discarded**, so canonicalisation does not destroy engine-specific detail (Part 4.3).
- Family vocabularies are documented sets of `kind` values with expected `structural` attributes, so cross-engine features (graph, diff UI) know how to render them, while engine-specific kinds still flow through untouched.

### 3.10 Change operations

Migrations are parsed into a typed list of operations, namespaced the same way:

```
relational.drop_column  relational.rename_column  relational.alter_column_type
relational.add_not_null  relational.create_index  relational.add_foreign_key ...
document.drop_field  document.rename_field  document.update_validator  document.create_index
kv.rename_key_pattern  kv.change_ttl_policy
search.update_mapping  search.reindex
<engine>.<op> for engine-specific operations
unknown.unparsed   # anything that cannot be parsed → analysis becomes INCONCLUSIVE, never PASS
```

Each operation records the source artefact, byte/line span, and parser confidence.

### 3.11 Error normalisation

```
AdapterError
 ├─ ConfigurationError
 ├─ ConnectionFailed ── DnsFailure, ConnectionRefused, TlsError
 ├─ AuthenticationFailed
 ├─ PermissionDenied          (+ required_privilege when determinable)
 ├─ TimeoutExceeded           (+ phase: connect | query | lock)
 ├─ ReadOnlyViolation         (adapter refused or server refused a write in read-only mode)
 ├─ UnsupportedOperation      (+ capability key)
 ├─ QueryError                (+ position when available)
 └─ ResourceExhausted
Every error carries: native_code, native_class, sqlstate (if any), retryable: bool,
redacted_message, adapter_id, server_version.
```

### 3.12 Execution model, timeouts and lifecycle

- **Synchronous adapter contract** (see decision D3, §14). Most official drivers for the target ecosystem are synchronous (cassandra-driver, snowflake-connector, google-cloud-bigquery, neo4j has both, oracledb has both). A sync contract keeps every adapter uniform.
- Adapters run inside **worker processes**. The API only performs short calls (e.g. "test connection") through a bounded thread pool with hard timeouts.
- Three timeout layers: driver/server-side (`statement_timeout`, `maxTimeMS`, socket timeouts) → adapter-level deadline → Celery hard time limit that kills the process. A hung driver cannot block the platform.
- Sessions are context managers; the conformance suite checks that no connections leak after success, error and timeout paths.

### 3.13 Read-only enforcement (defence in depth)

| Layer | Mechanism |
|---|---|
| Account | Docs and permission probe recommend a least-privilege read-only role per engine (PG `pg_read_all_stats` + `SELECT`; Mongo `read` + `clusterMonitor`; Redis ACL user with `+@read -@write -@dangerous`). |
| Session | Engine session settings where available: PG `default_transaction_read_only = on`; MySQL `SET SESSION TRANSACTION READ ONLY`; Mongo read preference + no write commands. |
| Adapter | `AccessMode.READ_ONLY` sessions refuse write operations client-side (SQL statement classification via sqlglot; Redis/Mongo command allowlists). |
| Platform | Write modes require an explicit, audited authorisation and are only allowed for connections whose environment class is `experiment` or `ephemeral` (§8.5). |

The permission probe reports *which* layers are effective, e.g. "account has write privileges; read-only enforced at session and adapter level only".

---

## 4. Database-family support strategy

### 4.1 Per-family model, and why it is not forced into SQL

| Family | Native model kept by adapters | Change model | Workload/plan source | Typical isolation for experiments |
|---|---|---|---|---|
| Relational (PG, MySQL, MariaDB, SQL Server, Oracle, SQLite, Db2, HANA, Firebird, H2) | Schemas, tables, columns, constraints, indexes, views, routines, sequences, engine-specific objects | DDL parsed per dialect (sqlglot; engine-specific fallbacks) | Statement digests, native explain | Ephemeral instance; PG/SQL Server also transactional DDL rollback; SQLite file copy |
| Distributed SQL (CockroachDB, TiDB, YugabyteDB) | As relational + ranges/regions/zone configs | Dialect + *online schema change* semantics differ from PG/MySQL | Engine statement statistics | Ephemeral instance (single-node) |
| Document (MongoDB, Couchbase, CouchDB, DocumentDB, Firestore) | Databases, collections, indexes, validators, **inferred** field structure | Field add/drop/rename via migrations, validator & index changes | Profiler, `$indexStats`, explain | Ephemeral instance / emulator; scratch database |
| Key-value (Redis, Valkey, DynamoDB, Aerospike) | Key patterns (sampled), data types, TTL policy, memory; DynamoDB tables/keys/GSIs/capacity | Key-pattern & TTL changes, table/GSI changes | `commandstats`, `SLOWLOG`; CloudWatch for DynamoDB | Ephemeral instance; DynamoDB Local |
| Wide-column (Cassandra, ScyllaDB) | Keyspaces, tables, partition & clustering keys, replication, consistency | CQL schema changes; partition-key changes are not alterable | Tracing, system tables | Ephemeral single-node |
| Search (Elasticsearch, OpenSearch, Solr) | Indices, mappings, settings, analyzers, shards, aliases | Mapping updates (mostly additive; field type change ⇒ reindex) | Profile API, slow logs | Ephemeral node; alias swap |
| Analytical (ClickHouse, Snowflake, BigQuery, Redshift, Databricks SQL, DuckDB, Druid, Pinot, Trino, Presto) | Datasets/schemas/tables, partitioning, clustering/sort keys, engines (MergeTree), warehouses | DDL per dialect; table-engine/partition semantics | `system.query_log`, `INFORMATION_SCHEMA.JOBS`, `QUERY_HISTORY` | ClickHouse/DuckDB ephemeral; cloud warehouses: zero-copy clone / scratch dataset (cost-gated) |
| Graph (Neo4j, Neptune, ArangoDB, JanusGraph, Memgraph) | Labels, relationship types, property keys, indexes, constraints | Cypher/Gremlin schema & constraint changes | `PROFILE`/`EXPLAIN`, query logs | Ephemeral instance |
| Time-series (InfluxDB, TimescaleDB, QuestDB, VictoriaMetrics, Prometheus sources, OpenTSDB) | Buckets/measurements/tags/fields, retention, hypertables, series cardinality | Retention, schema-on-write changes, continuous aggregates | Engine query stats | Ephemeral instance |

### 4.2 Code reuse without merging engines

- **Protocol reuse ≠ engine reuse.** CockroachDB and YugabyteDB speak the PostgreSQL wire protocol, so their adapters reuse the PG *driver plumbing*, but they are separate adapters with their own catalog queries, capability declarations and change semantics (`derived_from` metadata). Same for MariaDB vs MySQL, Valkey vs Redis, ScyllaDB vs Cassandra, OpenSearch vs Elasticsearch, Trino vs Presto.
- **Extensions on a host engine:** TimescaleDB is a PostgreSQL extension. It is implemented as a PG adapter *profile* that adds hypertable/continuous-aggregate discovery when the extension is detected, rather than as an independent engine.

### 4.3 Managed services (no duplicate engines)

A managed service = **engine adapter + auth provider + transport + deployment profile**.

| Service | Engine adapter | Added components |
|---|---|---|
| Amazon RDS / Aurora (PG, MySQL) | postgresql / mysql | `aws_rds_iam` auth, `aurora` profile (no superuser, extension allowlist, Aurora-specific metrics) |
| Google Cloud SQL | postgresql / mysql / sqlserver | `gcp_cloudsql_connector` transport, `gcp_iam` auth |
| Azure SQL / Azure DB for PG/MySQL | sqlserver / postgresql / mysql | `azure_ad_token` auth |
| Neon, Supabase, Aiven, DigitalOcean, CockroachDB Cloud | postgresql / cockroachdb / … | profile only (TLS defaults, pooler awareness, e.g. PgBouncer transaction mode limitations) |
| PlanetScale | mysql (Vitess profile) | profile: no FK constraints by default, deploy-request workflow, online DDL semantics |
| MongoDB Atlas, Amazon DocumentDB | mongodb | `mongodb+srv` transport, Atlas profile; DocumentDB profile declaring its MongoDB-API gaps |
| Redis Cloud | redis | profile (ACL, TLS, restricted commands) |
| DynamoDB, Firestore, BigQuery, Snowflake, Redshift, Databricks SQL, Neptune | their own adapters | cloud auth providers (AWS SigV4/IAM, GCP service account / ADC, Snowflake key-pair, Databricks token) |

Profiles can *lower* capabilities (e.g. "`EXPLAIN ANALYZE` disabled on this provider", "`pg_stat_statements` not available on this tier").

---

## 5. Initial connector implementation plan

### 5.1 Group 1 (Phase 2–3): PostgreSQL, MySQL, SQLite, MongoDB, Redis

| | PostgreSQL | MySQL | SQLite | MongoDB | Redis |
|---|---|---|---|---|---|
| Driver | `psycopg` 3 | `PyMySQL` (pure Python; `mysqlclient` optional) | stdlib `sqlite3` | `pymongo` 4.x | `redis-py` 5.x |
| Versions to test | 13, 14, 15, 16, 17 | 8.0, 8.4 LTS | 3.40+ | 6.0, 7.0, 8.0 | 6.2, 7.2+ (and Valkey later) |
| Metadata | `pg_catalog`, `information_schema`: schemas, tables, columns, constraints, indexes, views, matviews, functions, sequences, triggers, extensions, partitions | `information_schema`: tables, columns, indexes, FKs, views, routines, triggers, partitions, engines | `sqlite_schema`, `PRAGMA table_info/index_list/foreign_key_list` | `listDatabases`, `listCollections` (incl. validators, options), `listIndexes`, `$sample` field inference (bounded) | `INFO`, `CONFIG GET` (when permitted), bounded `SCAN` + `TYPE`/`TTL`/`MEMORY USAGE` sampling → key-pattern inference, module list |
| Read-only | role + `default_transaction_read_only` + adapter | role + `TRANSACTION READ ONLY` + adapter | open URI with `mode=ro` | `read` role + command allowlist | ACL + command allowlist |
| Transactions / transactional DDL | yes / yes | yes / **no** (implicit commit) | yes / yes | multi-doc txn on replica sets / n.a. | `MULTI` (not rollback) / n.a. |
| Explain | `EXPLAIN (FORMAT JSON)`; `ANALYZE` only in isolated experiments | `EXPLAIN FORMAT=JSON`; `EXPLAIN ANALYZE` (8.0.18+) only isolated | `EXPLAIN QUERY PLAN` | `explain` (`queryPlanner`; `executionStats` only isolated) | n.a. (declared unsupported) |
| Workload | `pg_stat_statements` (optional ext.) | `performance_schema` digests | none (declared unsupported) | profiler (opt-in; perf cost) / `$currentOp` | `INFO commandstats`, `SLOWLOG`, `LATENCY` |
| Experiment isolation | ephemeral container; transaction-rollback for DDL | ephemeral container | file copy | ephemeral container (replica set for txns) | ephemeral container |
| Notable risk semantics | table rewrites, `ACCESS EXCLUSIVE` locks, `CREATE INDEX CONCURRENTLY`, NOT VALID constraints | `ALGORITHM=INSTANT/INPLACE/COPY`, metadata locks | table rebuild for most `ALTER`s | index builds, validator `validationLevel` | `KEYS`/large-key blocking, eviction policy |

**SQLite security note:** SQLite connects to files. To prevent the server from reading arbitrary local files, SQLite connections are restricted to (a) files uploaded into object storage and materialised in a worker scratch directory, or (b) paths inside an administrator-configured allowlist. Arbitrary paths are refused.

**MySQL experiments:** DDL is non-transactional, so rollback-based isolation is *declared unsupported*; only ephemeral instances are offered.

### 5.2 Definition of "supported" for a connector

A connector is marked **Supported** in `docs/database-support-matrix.md` only when:

1. The common conformance suite passes against a real instance of each listed version (CI evidence linked).
2. Engine-specific integration tests pass (native objects, error mapping, read-only enforcement, timeouts, cleanup, redaction).
3. Every declared capability has a test; anything else is `partial`/`unsupported` with stated limitations.

Statuses: **Supported · Partially supported · Experimental · Planned · Unsupported**. The matrix is generated from adapter metadata + conformance results (a script in `scripts/`), so documentation cannot drift from code.

### 5.3 Later groups

| Group | Engines | Testing approach | Notes |
|---|---|---|---|
| 2 | MariaDB, SQL Server, CockroachDB, Elasticsearch, OpenSearch, ClickHouse, DuckDB | All available as official containers → CI service containers | SQL Server: driver choice (`pymssql` vs ODBC `msodbcsql18`, which has a Microsoft licence) is a decision for Phase 16. |
| 3 | Oracle, Cassandra, ScyllaDB, Neo4j, DynamoDB, Snowflake, BigQuery | Oracle Free / Cassandra / Scylla / Neo4j containers; **DynamoDB Local** emulator; **Snowflake & BigQuery have no faithful local instance** | Snowflake/BigQuery require real cloud accounts ⇒ **cost approval needed** before testing; until then they can at most be `experimental (emulator-tested)` or `planned`. `python-oracledb` thin mode avoids Instant Client. |
| Remaining | TiDB, YugabyteDB, Db2, Firebird, H2, SAP HANA, Couchbase, CouchDB, Firestore, DocumentDB, Valkey, Aerospike, Solr, Redshift, Databricks SQL, Druid, Pinot, Trino, Presto, Neptune, ArangoDB, JanusGraph, Memgraph, InfluxDB, TimescaleDB, QuestDB, VictoriaMetrics, Prometheus, OpenTSDB | Container where available; managed-only services gated on approval | H2 is JVM-embedded (needs a JDBC bridge or PG-mode server); SAP HANA (`hdbcli`) has restrictive licensing — both may stay `planned` with a documented reason. |

---

## 6. Application source-code intelligence architecture

### 6.1 Pipeline

```
Repository (GitHub App installation / uploaded archive / local path in dev)
  → shallow clone at a specific commit into an ephemeral worker scratch dir (scan queue)
  → file inventory + language detection (extension + shebang + content heuristics; linguist-like rules)
  → per-language parse (tree-sitter concrete syntax trees)
  → detectors (framework plugins) emit AccessFacts with SourceLocation
  → SQL/query extraction → engine-dialect parse (sqlglot / native) → referenced objects
  → resolver links facts to catalog objects (names, ORM table mapping, connection binding)
  → persist facts + evidence; delete clone
```

### 6.2 Parser and detector plugins

- **Language parsers** (one per language): Python, JavaScript, TypeScript, Java, SQL in Phase 4; Go, C#, PHP, Ruby, Kotlin later via the same `LanguageParser` interface. Tree-sitter is used uniformly (one technology, incremental, error-tolerant on broken code). Python's stdlib `ast` may be used additionally where precision matters (decorators, class bodies).
- **Detectors** (one per framework/driver), each declaring which languages and libraries it handles:
  - Python: SQLAlchemy (Core + ORM), Django ORM, psycopg/asyncpg/PyMySQL raw SQL, pymongo/motor, redis-py; FastAPI/Flask/Django URL endpoints; Celery/RQ jobs.
  - JS/TS: Prisma (`schema.prisma` + client calls), TypeORM, Sequelize, Drizzle, Knex, `pg`/`mysql2`, Mongoose / mongodb driver, ioredis/node-redis; Express/Fastify/NestJS endpoints; BullMQ jobs.
  - Java: JPA/Hibernate annotations (`@Entity`, `@Table`, `@Column`), Spring Data repositories, JDBC strings, Spring MVC endpoints, `@Scheduled`.
  - SQL: migration files (Flyway `V*__*.sql`, Liquibase, Alembic, Django migrations, Prisma migrations, Knex, golang-migrate), views/procedures in `.sql`.

### 6.3 AccessFact model

```python
class AccessFact(BaseModel):
    component: ComponentRef     # endpoint / job / repository fn / ORM model / service
    target: TargetRef           # unresolved name path + hinted engine/connection
    operation: Literal["read","write","delete","ddl","unknown"]
    fields: list[str] | None    # columns / document fields / key segments when determinable
    evidence: SourceLocation    # repo, commit sha, path, line/col span, symbol, extractor id+version
    certainty: Literal["exact","inferred","uncertain"]
    reason: str                 # e.g. "literal SQL passed to cursor.execute",
                                # "f-string SQL with interpolated table name → uncertain"
```

Rules for certainty:
- **exact**: literal query text or ORM mapping that statically names the object.
- **inferred**: resolved via conventions (e.g. Django default table name `app_model`), naming similarity, or cross-file symbol resolution.
- **uncertain**: dynamic SQL, string building, reflection, unresolved symbol. Shown, never presented as confirmed.

### 6.4 Privacy of source code

- Clones live only in the worker's scratch directory for the duration of the scan and are deleted afterwards (success or failure).
- Persisted: derived facts, file paths, line spans, symbol names, and **content hashes**; short snippets (≤ 5 lines around the evidence) are stored only if the project setting allows it (default: on for the demo, configurable per project).
- Secrets: the scanner skips known secret files (`.env*`, `*.pem`, key stores) and runs a secret-pattern filter over any snippet before persisting.
- GitHub: a **GitHub App** with minimal permissions (`contents:read`, `metadata:read`, `pull_requests:read`, `checks:write`, `statuses:write`), short-lived installation tokens, never stored long-term.

---

## 7. Cloud-native deployment architecture

### 7.1 Deployable units

| Unit | Image | Scaling | Notes |
|---|---|---|---|
| `web` | Nginx serving built SPA (or CDN/object storage) | horizontal / CDN | Strict CSP headers |
| `api` | `backend` image, `gunicorn -k uvicorn.workers.UvicornWorker` | horizontal (stateless) | `/healthz` (liveness), `/readyz` (DB + broker) |
| `worker-default` | `backend` image, `celery worker -Q default` | horizontal by queue depth | discovery, analysis, passports |
| `worker-scan` | `backend` image, `-Q scan` | horizontal, CPU-bound | no network egress except git host; tmp volume size-limited |
| `worker-experiment` | `backend` image, `-Q experiment` | small, quota-limited | only role with sandbox-provider access |
| `scheduler` | `celery beat` (single replica) | 1 | periodic health checks, cleanup sweeps, verification windows |
| `migrate` | `backend` image, `alembic upgrade head` | one-shot job | runs before API rollout |
| Internal PostgreSQL | managed (RDS/Cloud SQL/Azure) or container in dev | — | PITR backups in production |
| Redis | managed (ElastiCache/Memorystore/Azure Cache) or container | — | broker + rate limits + short-lived cache; not a system of record |
| Object storage | S3 / GCS / Azure Blob; **MinIO** locally | — | S3-compatible API behind a storage interface |
| Observability | OpenTelemetry Collector → Prometheus/Grafana/Tempo/Loki (local) or vendor of choice | — | provider-agnostic OTLP |

### 7.2 Experiment sandbox provider

```python
class SandboxProvider(Protocol):
    def launch(self, spec: InstanceSpec) -> SandboxInstance   # engine image+version, cpu/mem/disk limits, ttl
    def inject(self, instance, fault: FaultSpec) -> None      # kill, pause, network cut/latency, disk fill
    def destroy(self, instance) -> None                       # idempotent; also swept by TTL reaper
```

- **Local / single VM:** Docker provider (Docker Engine API). Network faults via **Toxiproxy** sidecar; disk exhaustion via size-limited tmpfs volumes; process failure via `SIGKILL`/`docker pause`.
- **Kubernetes:** provider that creates namespaced Pods with ResourceQuotas, NetworkPolicies (no egress), and TTLs.
- Managed-service clone strategies (Aurora clone, Snowflake zero-copy clone, BigQuery scratch dataset) are separate *opt-in* providers, disabled by default because they incur cost.

> **Security note:** access to the Docker socket is root-equivalent. Only `worker-experiment` gets it, on a dedicated node/VM, never the API. In Kubernetes, the provider uses a narrowly scoped ServiceAccount instead of a socket.

### 7.3 Environments

- **Development:** `docker compose up` — api, workers, scheduler, web (Vite dev server), Postgres, Redis, MinIO, OTel collector; optional profiles `demo` (demo app + its DBs) and `connectors-test` (test instances of each engine).
- **Staging / production:** same images; configuration purely through environment variables and mounted secrets (12-factor). Kubernetes manifests/Helm chart in Phase 17, plus guides for AWS (EKS or ECS + RDS + ElastiCache + S3 + KMS), GCP (GKE/Cloud Run for api + Cloud SQL + Memorystore + GCS + KMS), Azure (AKS/Container Apps + Azure DB + Azure Cache + Blob + Key Vault). Note: `worker-experiment` cannot run on serverless container platforms (no nested containers); it needs Kubernetes or a VM.
- Graceful shutdown: SIGTERM handling in api (drain) and workers (`acks_late`, finish or re-queue; experiment workers tear down sandboxes).
- **No cloud resources will be provisioned, and no paid services used, without your explicit approval.** All development and integration testing defaults to local Docker Compose and GitHub Actions.

### 7.4 Configuration

Pydantic Settings with a single typed settings object; `.env.example` documents every variable; secrets are read from env or files (`*_FILE` convention) so they work with Docker/K8s secrets. A full environment-variable reference is generated from the settings model into `docs/`.

---

## 8. Security and multi-tenancy design

### 8.1 Identity and sessions

- Built-in accounts (email + password, **Argon2id** hashing) and **GitHub OAuth** sign-in in Phase 1; generic **OIDC SSO** later.
- Server-side sessions: opaque session id in an `HttpOnly; Secure; SameSite=Lax` cookie, session state in Postgres (revocable, auditable); CSRF protection via double-submit token for state-changing requests. No JWTs in `localStorage`.
- API tokens (for CI) are scoped to a project, hashed at rest, shown once, expire.

### 8.2 Authorisation (RBAC)

- Hierarchy: **Organization → Project → resources**.
- Roles: `owner`, `admin`, `maintainer`, `analyst`, `viewer` (org-level, optionally overridden per project).
- Fine-grained permissions behind roles, e.g. `connection.create`, `connection.use_write_mode`, `experiment.run`, `failure_rehearsal.run`, `deployment.approve`, `passport.export`, `audit.read`.
- Enforced in the service layer via a policy function `authorize(actor, action, resource)`; every route declares its required permission; a CI test asserts no route lacks one.

### 8.3 Secret management (external DB credentials, tokens)

- **Envelope encryption**: each organisation has a data-encryption key (DEK); secrets are encrypted with AES-256-GCM using the DEK; the DEK is encrypted by a key-encryption key (KEK) held by a `KeyProvider`:
  - `local` (development): KEK from an env/file secret.
  - `aws_kms`, `gcp_kms`, `azure_keyvault`, `vault_transit` (production) — selected by configuration, not hard-coded.
- Secrets live in a dedicated `connection_secrets` table (ciphertext, nonce, key version, AAD bound to `org_id`+`connection_id` so ciphertext cannot be moved between tenants). Key rotation supported via key versions.
- Decryption only happens inside workers (and the API's bounded "test connection" path), in memory, for the life of a session.
- Secret fields are write-only in the API; responses show `"password": {"set": true}`.

### 8.4 Redaction

A central redactor is applied to: structured logs (structlog processor), exception messages from adapters, API error bodies, job payloads (jobs reference connection ids, never secrets), OpenTelemetry span attributes, AI prompts, and Change Passports. It combines (a) a registry of values known to be secret in the current context, (b) DSN/URL password stripping, (c) pattern detection (AWS keys, private keys, bearer tokens). Redaction has its own test suite and is part of connector conformance.

### 8.5 Database safety controls

- Every connection has an **environment class**: `production`, `staging`, `development`, `experiment`. Classification is set by a user with `admin` rights and is audited.
- Discovery/analysis sessions are read-only by default (§3.13).
- **Failure injection and write-mode experiments are refused server-side for anything other than ephemeral sandbox instances or connections classified `experiment`.** There is no override flag for `production`.
- `EXPLAIN ANALYZE`/`executionStats` (which execute the query) only run in isolated experiments.
- Post-deployment verification against production is read-only; no automatic rollback.

### 8.6 Multi-tenancy

- Every tenant-owned row has `org_id` (and `project_id` where applicable).
- Repository layer requires a `TenantContext`; queries without it fail to construct.
- **Defence in depth:** PostgreSQL Row-Level Security policies keyed on a per-transaction `app.current_org_id` setting (decision D6). Even a buggy query cannot read across tenants.
- Object-storage keys are prefixed by org/project; access is via short-lived presigned URLs generated after authorisation.
- Cross-tenant access tests (IDOR attempts on every resource type) are part of the backend suite from Phase 1.

### 8.7 Other controls

Rate limiting (Redis token bucket, per user/org/IP); request size limits; input validation via Pydantic/Zod; parameterised queries for internal DB; SSRF protection on connection hosts (configurable deny of link-local/metadata IPs such as `169.254.169.254`, optional allowlist); secure file handling (archive extraction with path-traversal and size/zip-bomb limits); dependency scanning (`pip-audit`, `pnpm audit`, GitHub Dependabot) and SAST (`bandit`, `semgrep` optional) in CI; container images run as non-root; append-only audit log for security-relevant actions.

### 8.8 Quotas and resource limits

Per org/project quotas on concurrent jobs, concurrent experiments, sandbox CPU/memory/disk, scan repository size and file count, and retained snapshots. Enforced when enqueuing (DB-backed counters) and in the sandbox provider.

---

## 9. Backend and frontend architecture

### 9.1 Backend

- **Stack:** Python 3.12 baseline (tested on 3.13), FastAPI, Pydantic v2, SQLAlchemy 2.0 (async, `asyncpg`) for the **internal** DB only, Alembic, Celery + Redis, structlog, OpenTelemetry SDK, `uv` workspace (backend + connectors).
- **Module layout** (each module owns its models, schemas, service, repository, router):

```
backend/app/
  main.py                # app factory, middleware, router registration
  core/                  # settings, db (internal PG), security primitives, errors, pagination, tenancy
  auth/  organizations/  projects/
  adapters/              # bridge to dbchangelab-connectors: registry API, capability views
  connections/           # CRUD, secret storage, test-connection, environment classes
  discovery/  schema/    # snapshots, fingerprints, diffs, explorer
  source_analysis/       # repo connections, scan jobs, parsers/detectors orchestration
  dependency_graph/      # nodes/edges, traversal, blast radius
  migrations/            # migration discovery, ChangeSets, change analysis
  compatibility/  contracts/  workloads/  experiments/  recovery/
  risk/  verification/  passports/  ai/
  findings/              # shared Finding + Evidence model used by all analysis modules
  jobs/                  # Celery app, job records, progress, cancellation, quotas
  observability/         # logging, tracing, metrics
```

- **Layering rule:** router → service → repository. Services depend on other modules only through their service interfaces (checked with `import-linter` contracts).
- **Errors:** RFC 9457 `application/problem+json` with stable error codes.
- **API:** versioned under `/api/v1`, cursor pagination, filtering, OpenAPI generated and published to `docs/api/`.
- **Jobs:** a `background_jobs` table is the source of truth for status/progress (`queued → running → succeeded | failed | cancelled | timed_out`), with progress %, messages, result reference, and error. Celery is the transport only. Tasks are idempotent (keyed by job id), use `acks_late`, retries with exponential backoff for retryable errors only, soft+hard time limits, cooperative cancellation checks plus revoke-with-terminate as last resort. Frontend gets progress via polling (TanStack Query) initially; Server-Sent Events later if needed.

### 9.2 Frontend

- **Stack:** React 18+, TypeScript (strict), Vite, Tailwind CSS, React Router, TanStack Query, React Hook Form + Zod, React Flow (`@xyflow/react`) with ELK layout (`elkjs`) for the dependency graph, Recharts for charts (Plotly reserved for heavy analytical views if needed — decision D9), Monaco editor for SQL/migration viewing.
- **API client:** TypeScript types generated from the backend OpenAPI (`openapi-typescript` + `openapi-fetch`) so the contract is type-checked end to end.
- **Dynamic connection forms:** a small JSON-Schema → React Hook Form renderer that understands our `x-secret`/`x-ui-*` hints, discriminated unions (auth methods, transports) and validation, built in-house (keeps control of UX; avoids heavyweight form generators).
- **Structure:** `src/app` (providers, router), `src/features/<feature>` (pages, components, hooks, api), `src/components` (design system: buttons, tables, status badges with PASS/WARNING/BLOCK/INCONCLUSIVE semantics, evidence panels, empty states), `src/lib`.
- **UX principles:** every analysis view shows outcome, evidence, confidence and limitations; capabilities that are unsupported are visibly disabled *with the reason*; no placeholder statistics — meaningful empty states instead; dark-mode-first developer-tool look.

---

## 10. Internal data model

All tables carry `id` (UUIDv7), `created_at`, `updated_at`; tenant tables carry `org_id` (+ `project_id`). JSONB is used where the structure is engine-specific; relational columns are used where we query/join.

### 10.1 Identity and tenancy
| Entity | Key fields |
|---|---|
| `users` | email (unique, citext), password_hash (nullable for OAuth), display_name, is_active |
| `identities` | user_id, provider (github/oidc), subject |
| `sessions` | user_id, token_hash, expires_at, ip, user_agent |
| `organizations` | name, slug, encrypted_dek, key_version |
| `memberships` | org_id, user_id, role |
| `projects` / `project_members` | org_id, name, slug, settings (JSONB) / project role overrides |
| `api_tokens` | project_id, token_hash, scopes, expires_at |
| `audit_events` | org_id, actor, action, resource_type/id, outcome, ip, details (redacted JSONB); append-only |

### 10.2 Connections and catalog
| Entity | Key fields |
|---|---|
| `database_connections` | project_id, adapter_id, name, environment_class, config (non-secret JSONB), last_health, effective_capabilities (JSONB), adapter_version |
| `connection_secrets` | connection_id, ciphertext, nonce, key_version, aad_hash |
| `database_instances` | connection_id, engine, server_version, edition/flavour, detected_at |
| `schema_snapshots` | connection_id, taken_at, fingerprint (sha256), canonical_version, object_count, storage_key (full catalog in object storage), summary (JSONB) |
| `schema_objects` | snapshot_id, kind, path (text[]), parent_id, structural_hash, attributes (JSONB) — indexed for explorer and graph resolution |
| `schema_diffs` | from_snapshot, to_snapshot, changes (JSONB) |

### 10.3 Source and graph
| Entity | Key fields |
|---|---|
| `repositories` | project_id, provider, external_id, default_branch, installation_id |
| `source_scans` | repository_id, commit_sha, status, parsers/detectors versions, stats |
| `application_components` | scan_id, kind (service/endpoint/job/orm_model/repository_fn/file/class/function/query/migration), name, location |
| `access_facts` | scan_id, component_id, target (JSONB), operation, fields, certainty, evidence (JSONB) |
| `graph_nodes` | project_id, node_type (db object or app component), ref (snapshot object / component), label |
| `graph_edges` | project_id, src, dst, edge_type (reads/writes/maps_to/executes/references/changes/depends_on), certainty, confidence_score, evidence_ids, valid_from_scan/snapshot |

Graph storage: adjacency tables in Postgres with recursive CTEs for blast-radius traversal; NetworkX in workers for heavier analyses. A dedicated graph database is not needed at expected sizes (≤ ~10⁶ edges per project) and would add an extra stateful dependency (trade-off §13).

### 10.4 Change lifecycle
| Entity | Key fields |
|---|---|
| `migrations` | project_id, repository_id?, source (file/PR/manual), path, content_hash, engine_dialect, raw_storage_key |
| `change_sets` / `change_operations` | migration_id / op kind, target path, params, span, parser confidence |
| `change_analyses` | change_set_id, connection_id, snapshot_id, scan_id, outcome, summary |
| `findings` | analysis_id (polymorphic: analysis_type), rule_id, severity, outcome, confidence, title, explanation, recommendation |
| `evidence` | finding_id, kind (catalog_object/source_location/query_stat/experiment_metric/contract_result), ref, payload (redacted JSONB) |
| `compatibility_runs` / `compatibility_results` | app versions × schema versions matrix cells with outcome + findings |
| `data_contracts` / `contract_versions` / `contract_executions` | definition (JSONB DSL or native), severity, version; execution: counts, redacted samples, outcome |
| `workload_fingerprints` / `query_observations` | connection_id, captured_at, fingerprint, normalised text hash, calls, total/mean/p95 time, rows, plan hash |
| `experiments` / `experiment_runs` / `failure_scenarios` | spec, isolation strategy, sandbox ids, baseline/after metrics, logs storage key, cleanup status |
| `risk_assessments` | change_analysis_id, risk class, estimates (ranges), assumptions, confidence, evidence |
| `deployment_records` | change id, approvals, deployed_at, app version, environment |
| `verification_results` | deployment_record_id, window, expected vs actual metrics, findings |
| `prediction_outcomes` | risk_assessment_id, metric, predicted range, observed value (feeds future estimates) |
| `change_passports` | change id, schema_version, content_hash, storage_keys per export format, generated_at |
| `background_jobs` | org_id, project_id, type, status, progress, attempts, timeout, cancel_requested, result_ref, error |

---

## 11. Testing strategy

| Layer | Tools | What | Runs |
|---|---|---|---|
| Unit (backend) | pytest, hypothesis | services, canonicalisation, fingerprints, diff, change parsing, rules, redaction, policy | every push |
| API | pytest + httpx `AsyncClient`, real Postgres (container/local) | endpoints, authN/authZ, **cross-tenant IDOR tests**, validation, error format | every push |
| Connector unit | pytest | config schemas, error mapping, statement classification | every push |
| **Connector conformance** | reusable pytest plugin in `connectors/conformance`, parametrised over adapters × versions; testcontainers / CI service containers | registration, connect, auth failure, version detection, permission probe, metadata discovery, native objects, error normalisation, timeouts, cleanup/leaks, redaction, declared-capability verification, read-only enforcement | every push for Group 1 (CI matrix); nightly for wider version matrix |
| Source analysis | golden-file tests on fixture repositories per framework | facts, locations, certainty | every push |
| Frontend | Vitest + Testing Library + MSW | components, dynamic forms, loading/error/empty states, routing, permission-gated UI | every push |
| E2E | Playwright against docker-compose stack with demo app | full Change Impact Lab workflow, connection flow, graph view | main + nightly |
| Performance | pytest-benchmark, Locust/k6 | graph build/traversal, discovery time, API latency, worker throughput | on demand / nightly; results published with environment details, never estimated |
| Security | bandit, pip-audit, pnpm audit, secret scanning (gitleaks), Dependabot | | every push |
| Quality gates | ruff, mypy (strict for `sdk` and core), eslint, tsc, import-linter, coverage thresholds | | every push |

Markers: `unit`, `integration`, `conformance`, `e2e`, `slow`. Mocked tests are never counted as connector evidence; the support matrix links only to real-instance conformance runs.

---

## 12. Development roadmap

Phases follow your specification (1 → 18), each ending with a report and your approval. Summary of scope and the acceptance gate I will hold myself to:

| Phase | Deliverable | Acceptance gate (abridged) |
|---|---|---|
| 1 Core foundation | uv workspace, FastAPI app factory, settings, internal PG + Alembic, auth (password + sessions + CSRF), orgs/projects/memberships/RBAC, audit log, problem+json errors, structlog/OTel, React shell with auth + routing, Docker Compose (api, worker, scheduler, web, pg, redis, minio), CI (lint, type, tests) | Can register, log in, create org/project; cross-tenant tests pass; compose stack healthy; CI green |
| 2 Adapter foundation + Group 1 | SDK contract, registry, capability model, config schemas → dynamic forms, secret store (envelope encryption), connection manager, conformance framework; PG, MySQL, SQLite, MongoDB, Redis adapters | Each adapter passes conformance against real instances (CI evidence); frontend lists adapters dynamically; broken adapter does not affect others |
| 3 Discovery & schema intelligence | Version/permission probes, discovery jobs, snapshots, canonical fingerprints, diff, explorer UI, generated capability matrix | Snapshot/fingerprint stable across runs; diff detects seeded changes on all 5 engines |
| 4 Source analysis | GitHub App integration, scan jobs, Python/JS/TS/Java/SQL parsers, detectors, migration file detection; **demo app (§16 of spec) started here** to serve as fixture | Golden tests per detector; demo repo produces expected facts |
| 5 Dependency graph | Graph model, resolver, certainty scoring, React Flow view, blast radius | Blast radius of demo change matches expected component set; evidence viewable per edge |
| 6 Migration intelligence | ChangeSet parsing per engine, rule engine, findings with evidence, impact analysis | Destructive/locking/compat findings on demo migrations; unparsed → INCONCLUSIVE |
| 7 Compatibility simulator | App-version expectations × schema versions matrix, rolling/expand-contract scenarios | Demo rename shows old-app/new-DB failure with evidence and safe sequence |
| 8 Data contracts | Contract DSL + native escape hatch, versioning, SQL & Mongo compilers, redacted samples | Violations detected on demo data; before/after comparison |
| 9 Workload intelligence | Collection per engine, fingerprinting, explain integration, regressions, index analysis | Real stats from demo workload generator |
| 10 Experiments | SandboxProvider (Docker), baseline, run, compare, cleanup | Experiment reproducible; sandbox always destroyed (incl. on failure) |
| 11 Failure rehearsal | Fault injection (kill, network, lock, disk), recovery procedures, consistency checks | Scenarios run only in sandboxes; prod-class refusal tested |
| 12 Deployment risk | Per-engine cost models + experiment extrapolation, ranges, confidence, assumptions | Estimates show ranges and assumptions; prediction stored |
| 13 Verification | Baseline vs post-deploy comparison, regressions, contract re-run, prediction vs outcome | Demo deploy verified end to end |
| 14 Change Passport | Versioned JSON schema, hashing, Markdown/HTML (Jinja), PDF (WeasyPrint) | Passport contains no secrets (tested); reproducibility metadata present |
| 15 AI & ML | Evidence-grounded assistant (tool-based retrieval, citation validation), optional provider; baseline duration model only if data suffices | Answers cite existing evidence ids; uncited claims flagged |
| 16 More connectors | Groups 2 and 3, then the rest | Same conformance gate per connector |
| 17 Production hardening | Helm/K8s manifests, quotas, backups/restore drill, observability dashboards, security review | Documented deploy works from scratch on a clean cluster |
| 18 Release | Final reports, matrix, release checklist | All gates re-verified |

CI/GitHub PR integration (spec Part 8) lands incrementally: status-check plumbing in Phase 6, full PASS/WARNING/BLOCK/INCONCLUSIVE policy evaluation after Phase 8.

---

## 13. Technical risks and trade-offs

| # | Risk / trade-off | Mitigation |
|---|---|---|
| R1 | **Scope.** ~60 engines × 7 differentiators is far beyond any single release. | Universal contract first; depth on Group 1; matrix states exactly what exists. Engines without a feasible test path stay `planned` with a reason. |
| R2 | **Static source analysis is inherently incomplete** (dynamic SQL, metaprogramming, query builders). | Explicit certainty levels; uncertain facts never produce PASS; runtime workload evidence (query digests) used to corroborate edges. |
| R3 | **Schemaless engines** (Mongo, Redis) have no authoritative schema. | Inferred structure with sample size + confidence; application code (ORM/Mongoose schemas, key templates) as a second evidence source; validators when present. |
| R4 | **Risk estimation precision.** Duration/lock estimates depend on hardware, load, and data distribution. | Ranges + assumptions + confidence; calibrate with sandbox experiments on sampled data; record prediction vs outcome. Never single-point precision without evidence. |
| R5 | **Experiment sandbox security** (Docker socket ≈ root, untrusted migrations). | Isolated worker role/host, resource limits, no egress, TTL reaper, Kubernetes provider for production. |
| R6 | **Representative data for experiments** — copying production data raises privacy issues. | Default to schema + synthetic data generated from catalog statistics; sampled copies only with explicit authorisation and masking rules. |
| R7 | **Cloud-only engines** (Snowflake, BigQuery, Redshift, Databricks, Neptune, Firestore, DynamoDB) cannot be fully tested locally. | Emulators where they exist, clearly labelled; real-account testing only with your cost approval. |
| R8 | **Driver licensing** (MS ODBC driver, SAP `hdbcli`, Oracle client, MongoDB SSPL server images used only for tests). | Prefer permissive/pure-Python drivers (`pymssql`, `python-oracledb` thin); driver licence recorded in adapter metadata; restrictive ones opt-in extras. |
| R9 | **Sync adapter contract vs async API.** | API calls adapters only for short operations via a bounded thread pool with hard timeouts; heavy work in workers. |
| R10 | **Postgres as graph store** vs a graph DB. | Adequate for expected scale and keeps operations simple; graph access goes through a repository interface so it can be swapped later. |
| R11 | **Celery operational complexity** (vs RQ). | Use a narrow subset (queues, time limits, acks_late, beat); job state in our own table so the transport is replaceable. |
| R12 | **AI hallucination / data leakage.** | Assistant answers only through tools over stored evidence; citations validated server-side; off by default; provider and data-sharing configurable per org; prompts redacted. |
| R13 | **Public repository.** | Secret scanning in CI, `.gitignore` for env files, no real customer data in fixtures. |
| R14 | **Local environment** (Docker daemon not running here; no MySQL/Mongo binaries). | Start `dockerd` in Phase 1 or rely on GitHub Actions service containers for real-instance evidence. |

---

## 14. Decisions that need your approval

Recommendations are marked ✅. If you approve this report without comments, I will proceed with the recommended options.

| ID | Decision | Options | Recommendation |
|---|---|---|---|
| D1 | Licence | Apache-2.0 / MIT / AGPL-3.0 | ✅ **Apache-2.0** — permissive, includes a patent grant, common for infrastructure tooling. AGPL if you want to prevent closed SaaS forks. |
| D2 | Background jobs | Celery / RQ / Dramatiq | ✅ **Celery** (Redis broker) — multiple queues with per-queue workers, soft/hard time limits, revocation, beat scheduler. RQ is simpler but weaker on time limits/routing. Job state kept in our own table either way. |
| D3 | Adapter execution model | Sync contract / async contract | ✅ **Sync**, run in workers — matches most official drivers across the ecosystem. |
| D4 | Connectors packaging | Inside backend / separate package in monorepo | ✅ **Separate package `dbchangelab-connectors`** in `connectors/`, uv workspace member, entry-point registry. |
| D5 | Authentication | Built-in sessions + GitHub OAuth / external IdP only (Auth0/Keycloak) / JWT | ✅ **Built-in server-side sessions + GitHub OAuth**, OIDC later. No external auth service to run or pay for. |
| D6 | Tenant isolation | App-level scoping only / + Postgres RLS | ✅ **Both** (RLS as defence in depth). Slight complexity cost in migrations and tests. |
| D7 | Python version | 3.12 baseline / 3.13 only | ✅ **3.12 baseline, CI also on 3.13** — some drivers (e.g. cassandra-driver) lag new releases. |
| D8 | Tooling | uv + pnpm / poetry + npm | ✅ **uv + pnpm** (both installed, fast, lockfiles). |
| D9 | Charts | Recharts / Plotly / ECharts | ✅ **Recharts** for standard views (light, React-native); add Plotly only where needed. |
| D10 | AI provider (Phase 15) | Anthropic Claude API (bring-your-own key) / pluggable multi-provider / none | ✅ **Pluggable interface with Anthropic Claude as the first provider, disabled by default**, model configurable. |
| D11 | Repository visibility | Keep public / make private | Your call. If it stays public, all safeguards above apply; nothing sensitive will be committed regardless. |
| D12 | Container runtime in this session | Try to start `dockerd` here / rely on CI only | ✅ **Try `dockerd` in Phase 1**, fall back to CI service containers + local PG/Redis binaries. |

---

## 15. Initial repository structure

Created incrementally — folders appear when they get real code, not as empty scaffolding.

```
DBChangeLab/
├── backend/                     # FastAPI modular monolith (api / worker / scheduler roles)
│   ├── app/ (modules listed in §9.1)
│   ├── alembic/
│   ├── tests/
│   └── pyproject.toml
├── connectors/                  # dbchangelab-connectors package (SDK + adapters + conformance)
│   ├── src/dbchangelab_connectors/
│   │   ├── sdk/
│   │   ├── relational/ document/ key_value/ search/ analytical/ graph/ time_series/
│   ├── conformance/
│   ├── tests/
│   └── pyproject.toml
├── frontend/                    # React + TS + Vite SPA
│   ├── src/{app,features,components,lib,types}
│   └── tests/
├── demo/                        # demo application (PG + Redis + MongoDB), migrations, workload generator
├── infrastructure/
│   ├── docker/                  # Dockerfiles
│   ├── deployment/              # Helm / K8s / cloud guides (Phase 17)
│   ├── monitoring/              # OTel collector, Grafana dashboards
│   └── scripts/
├── docs/
│   ├── architecture/            # this report, ADRs (docs/architecture/adr/NNNN-*.md)
│   ├── database-support-matrix.md   # generated from adapter metadata + conformance results
│   └── …
├── scripts/                     # dev tooling (matrix generation, lint helpers)
├── .github/workflows/           # CI
├── docker-compose.yml
├── pyproject.toml               # uv workspace root
├── .env.example
├── README.md
└── LICENSE                      # after D1
```

Each approved decision in §14 will be recorded as an Architecture Decision Record in `docs/architecture/adr/` at the start of Phase 1.

---

**End of Phase 0.** Waiting for your review and approval before starting Phase 1.
