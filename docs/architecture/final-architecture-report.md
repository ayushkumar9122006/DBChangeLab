# Final architecture report (release 0.1.0)

What was built, and where it differs from the [Phase 0 plan](phase-0-architecture-report.md).
Reasons are in the [decision records](adr/README.md).

## Shape

A modular monolith with workers, and three Python packages:

| Part | Role | Boundary (checked in CI by import-linter) |
|---|---|---|
| `backend/` | FastAPI API, Celery worker, scheduler, migrations; one image, several commands | imports no database driver except for its own PostgreSQL and Redis |
| `connectors/` | Adapter SDK and 11 adapters with native drivers | knows nothing about the backend |
| `analysis/` | Source and migration analysis; a pure library | no database, no network |
| `frontend/` | React single-page app, client generated from the OpenAPI document | only the public API |

```
browser ─TLS─▶ web (nginx: SPA, /api proxy) ─▶ api ─▶ PostgreSQL (state, row-level security)
                                               │        ▲
                                               └▶ Redis ─▶ worker ─▶ external databases, GitHub
                                       scheduler ─┘ (requeues lost jobs)
```

PostgreSQL holds all state, including job state; Redis carries job ids, rate-limit counters
and job metrics, and can be lost. External databases are reached only through adapters.

## From evidence to decision

| Differentiator | Module | Evidence it uses |
|---|---|---|
| Application–database dependency graph | `graph` | source scans and schema snapshots |
| Cross-version compatibility | `compatibility` | scans of two versions, schema before and after |
| Data contracts | `contracts` | read-only checks on real data |
| Failure rehearsal | `experiments` | real interruptions on disposable copies |
| Deployment risk | `risk` | change analysis, statistics, experiments, contracts, workload |
| Post-deployment verification | `verification` | snapshots, workload and contracts before and after |
| Change passport | `passports` | all of the above, sealed with a hash |

Snapshots, scans, graphs, analyses and passports are immutable. Findings carry evidence and a
certainty, and missing evidence yields *inconclusive*, never a pass.

## Universal adapters

An adapter declares a level for every capability in a shared catalogue. Conformance tests prove
levels per engine version, and a session probe narrows them to what the account may do. Metadata
keeps each engine's own object kinds, so nothing assumes tables, SQL, transactions or `EXPLAIN`.
Features ask for a capability, not for an engine name, except where the analysis itself is
engine-specific (migration rules, experiment copies).

## Differences from the plan

| Planned | Built | Why |
|---|---|---|
| Object storage | not used | snapshots, graphs and passports fit in PostgreSQL (ADR 0019, 0023) |
| Separate scan and experiment queues | one `default` queue | one worker role is enough at this scale; isolation of experiments is weaker as a result |
| Experiment sandboxes in containers or Kubernetes | copies on the database's own test server | no container runtime access needed (ADR 0029); only PostgreSQL and SQLite |
| Network fault injection (Toxiproxy) | lost connection and lock timeout only | ADR 0030 |
| About 60 engines | 11 | see the [support matrix](../database-support-matrix.md) |
| Java and other languages | Python, JavaScript, TypeScript, SQL, Prisma | ADR 0020 |
| Kubernetes manifests | single-host Compose, guidance for managed services | ADR 0036 |
| GitHub and OIDC sign-in | email and password | not started |

## Scaling limits

API and workers are stateless and can be replicated. PostgreSQL, Redis, the web container and
the scheduler are single instances. Graphs are loaded into memory per process for traversal;
see the [performance report](../release/performance-report.md) for measured sizes.
