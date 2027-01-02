# Implementation status

Last updated: after release 0.1.0 (2027-01-01). Only what is listed as **done** exists and is tested.

| Phase | Scope | Status |
|---|---|---|
| 0 | Architecture and planning | Done (approved) |
| 1 | Core foundation | Done (approved) |
| 2 | Universal adapter foundation + PostgreSQL, MySQL, SQLite, MongoDB, Redis connectors | Done (approved) |
| 3 | Discovery and schema intelligence | Done (approved) |
| 4 | Application source analysis, GitHub integration | Done (approved; Java deferred) |
| 5 | Application–database dependency graph | Done (approved) |
| 6 | Migration intelligence and change impact | Done (approved) |
| 7 | Cross-version compatibility | Done (approved) |
| 8 | Data contracts | Done (approved) |
| 9 | Workload intelligence | Done (approved) |
| 10 | Experiments and benchmarks | Done (approved) |
| 11 | Failure rehearsal and recovery | Done (approved) |
| 12 | Deployment risk | Done (approved) |
| 13 | Post-deployment verification | Done (approved) |
| 14 | Change Passport | Done (approved) |
| 15 | AI and ML | Done (approved) |
| 16 | Additional connectors | Done (approved; group 2 without SQL Server, see below) |
| 17 | Production hardening | Done (approved) |
| 18 | Final validation and release | Done (approved; [test report](release/test-report.md)) |

## After release 0.1.0, eleventh round

[Report](reports/post-0.1.0-round-11-report.md). Waiting for approval.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Experiments and failure rehearsals on MariaDB | ✅ | ✅ | ✅ real MariaDB 10.11 and 11.4 |
| Redis Cluster | ✅ | ✅ | ✅ real three-node cluster (Redis 7.4) |
| Made-up rows in an experiment's copy | ✅ | ✅ | ✅ real PostgreSQL 16, MySQL 8.4, MariaDB 11.4, SQLite |
| Private GitLab and Bitbucket repositories (access token) | ✅ | ✅ | ❌ stand-in hosts only; no real private repository |
| Kubernetes manifests | ✅ | — | ✅ by hand on single-node k3s 1.34: smoke test over HTTPS; not in CI, no cloud |
| Data contracts on MongoDB | ✅ | ✅ | ✅ real MongoDB 6.0, 7.0, 8.0 |

## After release 0.1.0, tenth round

[Report](reports/post-0.1.0-round-10-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Drift alerts by email and webhook | ✅ | ✅ | ✅ local receivers; no real mail or chat provider |
| Snapshot export, retention, rename suggestions | ✅ | ✅ | ✅ |
| Dependency graph retention (a setting) | ✅ | — | ✅ |
| Path finder in the graph page | ✅ | ✅ | ✅ |
| Passport signatures and PDF export | ✅ | ✅ | ✅ |
| Push webhooks (GitHub, GitLab, Bitbucket) | ✅ | ✅ | ✅ signed requests made by the tests; not sent by a real host |
| Public GitLab.com and Bitbucket Cloud repositories | ✅ | ✅ | ✅ live scans of both in CI |
| SSH tunnels (PostgreSQL and MySQL families) | ✅ | ✅ | ✅ real OpenSSH server |
| Client certificates (PostgreSQL, MySQL, MariaDB, MongoDB, Redis), MongoDB X.509 | ✅ | ✅ | ✅ real servers |
| MongoDB SRV, Redis Sentinel | ✅ | ✅ | ✅ real servers; the DNS answer is a stand-in |
| Experiments and failure rehearsals on MySQL | ✅ | ✅ | ✅ real MySQL 8.0 and 8.4 |
| Single sign-on (OpenID Connect) | ✅ | ✅ | ✅ real Dex server |

## After release 0.1.0, ninth and final round

[Report](reports/post-0.1.0-round-9-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Scheduled snapshots and drift detection (no alert is sent) | ✅ | ✅ | ✅ real PostgreSQL; seen firing in the Compose stack |
| Optional token for reading public GitHub repositories | ✅ | — | ✅ unit; live in CI |

## After release 0.1.0, eighth round

[Report](reports/post-0.1.0-round-8-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| VictoriaMetrics, Apache Pinot, JanusGraph, H2, Aerospike: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |

## After release 0.1.0, seventh round

[Report](reports/post-0.1.0-round-7-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Migration helpers in other files and wrapped `up` functions (analyser 0.11.0) | ✅ | ✅ existing pages | ✅ unit; run on five published packages |
| Memgraph, Presto, Apache Druid: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |
| Data contracts on Presto | ✅ | ✅ | ✅ conformance |

## After release 0.1.0, sixth round

[Report](reports/post-0.1.0-round-6-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Change analysis of Knex, Sequelize and TypeORM migrations (analyser 0.10.0) | ✅ | ✅ existing pages | ✅ compared with the SQL of the real libraries |
| A redefined column that becomes NOT NULL is reported (also Django and MySQL `MODIFY`) | ✅ | ✅ existing pages | ✅ |
| QuestDB, Prometheus, Apache Solr: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |

## After release 0.1.0, fifth round

[Report](reports/post-0.1.0-round-5-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Change analysis of Rails, Laravel, Doctrine and Entity Framework Core migrations (analyser 0.9.0) | ✅ | ✅ existing pages | ✅ compared with the SQL of the real frameworks (Doctrine: unit only) |
| Email confirmation, optionally required for the installation | ✅ | ✅ | ✅ incl. local SMTP server and browser; no real mail provider |

## After release 0.1.0, fourth round

[Report](reports/post-0.1.0-round-4-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Kotlin, C#, Ruby and PHP source analysis (analyser 0.8.0) | ✅ | ✅ | ✅ unit; run on 15 public projects |

## After release 0.1.0, third round

[Report](reports/post-0.1.0-round-3-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Trino, ArangoDB, InfluxDB 2, Firebird: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |
| Data contracts on Trino | ✅ | ✅ | ✅ conformance |

## After release 0.1.0, second round

[Report](reports/post-0.1.0-round-2-report.md). Approved.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Invitations by link or email; two-factor authentication required per organization | ✅ | ✅ | ✅ incl. browser |
| TimescaleDB, YugabyteDB, TiDB, Valkey, CouchDB: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |
| Change impact and compatibility for MariaDB | ✅ | ✅ | ✅ rules compared with MariaDB 10.11 and 11.4 |

## After release 0.1.0

[Report](reports/post-0.1.0-report.md). Approved; not part of the 0.1.0 release.

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Two-factor login, recovery codes, password reset and change, session list | ✅ | ✅ | ✅ incl. local SMTP server and browser |
| Neo4j, Cassandra, ScyllaDB: connect, permissions, discovery, snapshots, diffs | ✅ | ✅ | ✅ conformance against real containers |
| Java and Go source analysis (analyser 0.7.0) | ✅ | ✅ | ✅ unit; run on two published projects |

## Phase 1 capabilities

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Registration, login, logout, logout everywhere | ✅ | ✅ (no "logout everywhere" button yet) | ✅ |
| Server-side sessions, CSRF protection, login rate limiting | ✅ | ✅ | ✅ |
| Organizations (create, rename, list) | ✅ | ✅ | ✅ |
| Members (add existing user, change role, remove) and RBAC | ✅ | ✅ | ✅ |
| Projects (create, read, update, delete, paginate) | ✅ | ✅ | ✅ |
| Tenant isolation (service layer + PostgreSQL RLS) | ✅ | n/a | ✅ |
| Append-only audit log | ✅ | ✅ (admins) | ✅ |
| Health and readiness probes | ✅ | n/a | ✅ |
| Structured JSON logging with secret redaction, request ids | ✅ | n/a | ✅ |
| OpenTelemetry tracing (opt-in via OTLP endpoint) | ✅ | n/a | Configuration path only |
| Celery worker role | ✅ | n/a | ✅ |
| Docker Compose stack, CI | ✅ | ✅ | Smoke-tested |

## Phase 2 capabilities

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Adapter SDK: contract, capability catalogue (declared/proven/effective), JSON-Schema configs, normalised redacted errors | ✅ | n/a | ✅ unit |
| Entry-point registry with per-adapter failure isolation | ✅ | ✅ catalogue | ✅ |
| PostgreSQL 13–17, MySQL 8.0/8.4, SQLite, MongoDB 6.0–8.0, Redis 6.2–7.4 adapters (connect, TLS, timeouts, read-only enforcement, version, health, permission probe, bounded reads) | ✅ | ✅ | ✅ conformance against real containers |
| SSRF policy (metadata/link-local ranges blocked) and SQLite directory allow-list | ✅ | n/a | ✅ |
| Project-scoped connections with environment classes; production connections need admin | ✅ | ✅ | ✅ |
| Envelope encryption of credentials (per-org data keys, AES-256-GCM, KEK rotation support) | ✅ | ✅ write-only fields | ✅ |
| Connection tests (saved and unsaved) with results stored and audited | ✅ | ✅ | ✅ |
| Generated support matrix and verified versions from conformance evidence | ✅ | ✅ shown per adapter | CI job |

## Phase 3 capabilities

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Universal metadata model (engine-native kinds, catalog vs inferred objects, definition/details/statistics) and canonical fingerprints | ✅ | ✅ | ✅ unit |
| Metadata discovery: PostgreSQL 13–17, MySQL 8.0/8.4, SQLite, MongoDB 6.0–8.0 (with structure sampling), Redis 6.2–7.4 (key-pattern sampling, functions) | ✅ | ✅ | ✅ conformance against real containers |
| Privilege-aware discovery: objects the account cannot see are reported as snapshot limitations | ✅ | ✅ | ✅ conformance |
| Background jobs: database-backed state, progress, heartbeat, cancellation, retry with backoff, one active job per connection | ✅ | ✅ progress + cancel | ✅ |
| Versioned, immutable schema snapshots with fingerprints (RLS) | ✅ | ✅ history | ✅ |
| Database explorer (lazy tree, search, object detail) | ✅ | ✅ | ✅ |
| Schema diff (same connection or another connection of the same engine; structural flag; attribute before/after) | ✅ | ✅ | ✅ (real DDL changes) |
| Capability matrix (declared levels, limitations, conditions, versions on which tests confirmed each level) | ✅ | ✅ | ✅ |

## Phase 4 capabilities

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Source analysis library: Python, JavaScript, TypeScript (tree-sitter), SQL (sqlglot), Prisma schemas; libraries and frameworks listed in [source-analysis.md](source-analysis.md) | ✅ | — | ✅ 42 unit + golden scan of `demo/` |
| Findings with exact / inferred / uncertain certainty, linked to path, lines, symbol, repository, ref and commit | ✅ | ✅ GitHub links | ✅ |
| Endpoints, background jobs, ORM models, connection sites, migrations, dependencies | ✅ | ✅ | ✅ |
| Public GitHub repositories (anonymous) | ✅ | ✅ | ✅ live against the real GitHub API |
| Private repositories through a least-privilege GitHub App (installation linking, per-scan scoped tokens) | ✅ | ✅ | ⚠️ against a protocol-level fake only |
| Scan jobs: progress, cancellation, timeouts, retries (rate-limit aware), resource limits, checkout always deleted | ✅ | ✅ | ✅ |
| Privacy: no code stored; SQL text opt-in, redacted; secret files skipped unread | ✅ | ✅ setting | ✅ |
| Demonstration application (`demo/`, clearly labelled) | — | — | ✅ golden test |

## Phase 5 capabilities

See [dependency-graph.md](dependency-graph.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Call and enqueue relations in source scans (analyser 0.5.0; Python, JS/TS; always inferred) | ✅ | — | ✅ unit + golden |
| Versioned, immutable dependency graphs built from the latest scans and snapshots of a project (RLS, deleted with their inputs) | ✅ | ✅ | ✅ |
| Node and edge model across database families (tables, columns, collections, fields, key patterns, …; not-found and unresolved nodes) | ✅ | ✅ | ✅ PostgreSQL + Redis real snapshots; MongoDB as not-found |
| Certainty (confirmed / inferred / uncertain), confidence score, evidence per edge with GitHub links | ✅ | ✅ evidence panel | ✅ |
| Blast radius, dependencies, path, neighbourhood traversals | ✅ | ✅ (path only inside traversal results) | ✅ acceptance test on the demo app |
| Automatic rebuild after scans and snapshots; manual builds; stale detection | ✅ | ✅ | ✅ |
| Graph visualization (React Flow, ELK layout) | — | ✅ | ✅ component test (jsdom) |
| Demonstration databases from the demo app's own migrations (`scripts/demo_databases.py`) | ✅ | — | ✅ used by the acceptance test |

## Phase 6 capabilities

See [migration-analysis.md](migration-analysis.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Migration discovery and ordering into chains, with chain problems | ✅ | ✅ | ✅ unit + demo scan |
| Static operations from SQL, Alembic and Django migrations (analyser 0.6.0) | ✅ | ✅ | ✅ unit + golden (JavaScript builders: since the sixth round) |
| Schema impact against the latest snapshot (PostgreSQL, MySQL, MariaDB, SQLite) | ✅ | ✅ | ✅ end to end on PostgreSQL; MySQL and SQLite rules only |
| Lock, rewrite and refusal rules | ✅ | ✅ | ✅ verified on PostgreSQL 16, MySQL 8.0/8.4, SQLite |
| Destructive and breaking change detection, risk level, recommendations | ✅ | ✅ | ✅ |
| Application impact from the dependency graph, with code links | ✅ | ✅ | ✅ on the demo app |

## Phase 7 capabilities

See [compatibility.md](compatibility.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Application versions (source scans) and schema versions (current, expanded, migrated) | ✅ | ✅ | ✅ |
| Compatibility matrix per repository and version | ✅ | ✅ | ✅ unit + PostgreSQL end to end |
| Rollout, mixed-version and background-worker scenarios, recommendation | ✅ | ✅ | ✅ unit |
| Expand-and-contract sequence, evaluated | ✅ | ✅ | ✅ unit |
| MySQL and SQLite reports | ✅ | ✅ | ⚠️ no end-to-end test |

## Phase 8 capabilities

See [data-contracts.md](data-contracts.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Declarative contracts, immutable versions, archive, history | ✅ | ✅ | ✅ |
| Read-only execution on PostgreSQL, MySQL, SQLite | ✅ | ✅ | ✅ conformance; end to end on PostgreSQL only |
| Violation counts, redacted samples, severity, verdict | ✅ | ✅ | ✅ |
| Before-and-after comparison | ✅ | ✅ | ✅ |
| Evidence report (Markdown) | ✅ | ✅ | ✅ |

## Phase 9 capabilities

See [workload-intelligence.md](workload-intelligence.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Workload capture and query fingerprints (PostgreSQL, MySQL; SQLite definitions only) | ✅ | ✅ | ✅ conformance with real statistics |
| Explain plans without execution | ✅ | ✅ | ✅ conformance |
| Regression comparison | ✅ | ✅ | ✅ unit; walkthrough (no induced regression on a real database) |
| Index analysis and evidence-backed recommendations | ✅ | ✅ | ✅ unit; walkthrough on PostgreSQL |

## Phase 10 capabilities

See [experiments.md](experiments.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Disposable copies: PostgreSQL clone, SQLite file copy | ✅ | ✅ | ✅ conformance (PostgreSQL), unit (SQLite), end to end on both |
| Authorisation, environment and account checks, statement allow-list | ✅ | ✅ | ✅ |
| Before-and-after latency, plans, size; report | ✅ | ✅ | ✅ |
| Cleanup after failure and cancellation | ✅ | ✅ | ✅ (leftover removal after a worker crash: not tested) |
| MySQL and other engines | refused | — | ✅ |

## Phase 11 capabilities

See [failure-rehearsal.md](failure-rehearsal.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Lost connection and lock timeout on copies | ✅ | ✅ | ✅ conformance (PostgreSQL), unit (SQLite) |
| Recovery by rerun or given statements | ✅ | ✅ | ✅ |
| Schema, data and contract consistency checks, report | ✅ | ✅ | ✅ end to end on PostgreSQL |
| Disk, resource, server and replication failures | — | — | — |

## Phase 12 capabilities

See [deployment-risk.md](deployment-risk.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Duration ranges, locking, extra disk, workload exposure | ✅ | ✅ | ✅ unit; index build end to end |
| Verdict, risk, confidence, recommendations, report | ✅ | ✅ | ✅ |
| CPU, memory, connection and replication estimates | — | — | — |

## Phase 13 capabilities

See [post-deployment-verification.md](post-deployment-verification.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Approval, baseline, schema and unexpected-change checks | ✅ | ✅ | ✅ end to end on PostgreSQL |
| Query regression, contracts, prediction against outcome | ✅ | ✅ | ✅ unit; queries on real statistics by hand only |
| Error rates (reported by the user) | ✅ | ✅ | ✅ |
| Scheduled monitoring, automatic measurement of errors | — | — | — |

## Phase 14 capabilities

See [change-passport.md](change-passport.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Sealed evidence with hash and missing sections | ✅ | ✅ | ✅ end to end on PostgreSQL |
| JSON, Markdown, HTML export | ✅ | ✅ | ✅ |
| PDF export | — (print the HTML) | — | — |
| Signed passports | — | — | — |

## Phase 15 capabilities

See [assistant.md](assistant.md).

| Capability | Backend | Frontend | Tests |
|---|---|---|---|
| Retrieval and rule-based explanations | ✅ | ✅ | ✅ |
| Free-form questions through Claude | ✅ | ✅ | ⚠ stand-in only; **never run against the provider** |
| Duration baseline with evaluation and provenance | ✅ | — | ✅ unit; no real samples yet |
| Other ML models | — | — | — |

## Phase 17 capabilities

See [deployment.md](deployment.md) and [operations.md](operations.md).

| Capability | Tests |
|---|---|
| Production Compose stack: TLS, secrets as files, non-root read-only containers, resource limits | ✅ drill |
| Worker scaling, requeue of lost jobs | ✅ drill and unit |
| Per-organization quotas, closed registration, operator commands, key re-wrap | ✅ |
| Token-protected metrics, example alert rules (no alert delivery) | ✅ scrape; rules not fired |
| Backup, restore, recovery drill | ✅ drill with tiny data |
| Image vulnerability scan in CI | CI job |
| Load measurement (no target) | ✅ drill |
| Cloud deployment | Guidance only; not deployed |

## Phase 16 connectors

MariaDB, CockroachDB, DuckDB, ClickHouse, Elasticsearch and OpenSearch connect, check
permissions, discover metadata, fingerprint and diff. The SQL ones run data contracts. The
[support matrix](database-support-matrix.md) lists verified versions and capability levels.
They do **not** have workload capture (none of them), query plans (only MariaDB), change-impact
analysis, compatibility or experiments. SQL Server, Oracle, DynamoDB, Snowflake, BigQuery and the other listed databases are not implemented.

## Not implemented

Cloud IAM authentication and cloud KMS; live verification of private repositories;
cross-repository call resolution; analysis of MongoDB and Redis migrations; compatibility and
workload analysis for document and key-value databases; data contracts on Redis; experiments on other engines; workload generation and
made-up data outside experiments; disk and server failure injection; ML models beyond the duration ratio; SAML;
object storage; Helm charts; high availability; point-in-time recovery; delivery of
the operational (Prometheus) alerts; 14 of the 48 planned databases, several of which need a
licence or a paid account.
