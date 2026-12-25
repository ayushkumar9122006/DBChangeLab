# Performance report (release 0.1.0)

Measured on 2026-12-25 on a shared 4 CPU, 16 GB sandbox, with client and servers on the same
machine. These are observations, not targets or capacity estimates. Nothing was tested with
many users, large tenants or a remote network.

## Under concurrency (production stack)

One API container with 2 processes, 20 concurrent clients, 2000 requests per endpoint, a new TLS
connection for each. The database was nearly empty. Three runs, no errors:

| Endpoint | Requests/s | p50 | p95 |
|---|---|---|---|
| `/readyz` | 359–501 | 39–55 ms | 64–89 ms |
| project list (signed in) | 151–225 | 91–118 ms | 114–191 ms |

Reproduce with `python3 scripts/production_drill.py`.

## One request at a time, stored data (development stack)

60 requests each, for a project with a graph of 421 nodes and 917 edges:

| Read | p50 | p95 |
|---|---|---|
| Snapshot objects, graph nodes, migrations | 10–11 ms | 13–16 ms |
| Blast radius of the most-used node | 12 ms | 17 ms |
| Change analysis, risk assessment, passport export, audit events | 7–9 ms | 9–12 ms |

## Background jobs (development stack)

Durations recorded by the application on small test databases:

| Job | Runs | Median | Longest |
|---|---|---|---|
| Schema snapshot | 39 | 0.12 s | 0.52 s |
| Graph build | 41 | 0.06 s | 0.99 s |
| Contract run | 22 | 0.07 s | 1.05 s |
| Workload capture | 22 | 0.06 s | 0.12 s |
| Experiment | 11 | 1.29 s | 4.78 s |
| Source scan of this repository | 2 | 2.90 s | 3.14 s |

## Large graph (synthetic data, in memory only)

Generated input of 2000 tables and 5000 components: 29,003 nodes and 75,238 edges. Median of 5:
build 1.26 s, load index 56 ms, blast radius under 1 ms. Reading from and writing to PostgreSQL is
not included. Reproduce with `cd backend && uv run python scripts/bench_graph.py`.

## Accuracy of predictions

Deployment duration ranges come from rules and measured statistics. There are no recorded real
deployments to evaluate them against, so no accuracy is claimed.
