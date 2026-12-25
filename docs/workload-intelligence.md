# Workload intelligence

A capture copies the statistics a database already keeps into an immutable record. From captures
DBChangeLab shows the costly queries, compares two moments, and proposes index and query changes
with the evidence for them. Nothing is applied or changed on the database.

## What each engine provides

| | PostgreSQL | MySQL | SQLite |
|---|---|---|---|
| Query statistics | `pg_stat_statements` | `performance_schema` digests | none recorded |
| Latency spread | min, max, standard deviation | min, max, p95, p99 | — |
| Rows | returned | returned and examined | — |
| Cache / disk | shared blocks hit and read, temporary blocks | temporary disk tables | — |
| Index usage | yes | yes | no |
| Plans | `EXPLAIN (FORMAT JSON)` | `EXPLAIN FORMAT=JSON` | `EXPLAIN QUERY PLAN` |

MongoDB and Redis are not supported.

## Setting up the account

PostgreSQL: the server needs `shared_preload_libraries = 'pg_stat_statements'`, the database needs
`CREATE EXTENSION pg_stat_statements`, and the account needs `pg_read_all_stats` to see other
roles' statements.

MySQL: `performance_schema` on (the default), and `SELECT` on
`performance_schema.events_statements_summary_by_digest` and
`performance_schema.table_io_waits_summary_by_index_usage`.

Anything that cannot be read is listed in the capture as a limitation.

## Query fingerprints and privacy

Statements are parsed, literals and parameters replaced by `?`, comments dropped and lists
collapsed; the hash of the result is the fingerprint. Only that text is stored. Utility
statements, statements on system catalogs and anything that does not parse are counted but not
kept. Table, column and index names are stored. The 200 costliest shapes per capture and 50
captures per connection are kept.

## Comparing captures

Engine counters are cumulative. When two captures of one connection share a counter start time,
the later figures cover only what ran in between; otherwise each covers its whole capture, and
the page says which. A query has **regressed** when its mean is at least 1.5 times and 1 ms
higher, with at least 20 calls on both sides. A regression is an observation, not a cause.

## Recommendations

| Kind | Rests on |
|---|---|
| Missing index | A single-table condition with no index starting with it, a table of at least 1 000 rows, and evidence of scanning |
| Redundant index | Its columns are the leading columns of another index |
| Unused index | No scans counted since the statistics started |
| Function on a column | A condition wraps a column in a function |

Each shows the problem, evidence, proposed change, benefit, downside, confidence and how to
verify. Confidence is at most medium: no change has been tried.

## Plans

One `SELECT` at a time, never `ANALYZE`, so the statement is not executed. It runs in a
read-only session. Neither the statement nor the plan is stored.

## Permissions

`workload.read` (viewer and above) reads captures. `workload.capture` (analyst and above) takes
them and explains queries. Production connections also need an administrator.

## Limitations

- Joins, `OR` conditions, sorting and grouping get no index suggestion.
- A missing-index suggestion does not check selectivity; a column with few distinct values may
  not benefit.
- PostgreSQL scan counts are per table, not per query.
- Usage counts are per server: replicas are not included.
- No schedule: captures are taken by hand or through the API.
- Recommendations are not linked to the application code in the dependency graph.
- Partitioning, join-order and schema-design suggestions are not produced.
