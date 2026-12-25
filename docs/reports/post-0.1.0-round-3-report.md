# After release 0.1.0, round 3: Trino, ArangoDB, InfluxDB and Firebird

The owner asked for more open-source databases that can be tested for real. The original plan is
**still not finished**: see "Not implemented".

## Implemented

- **Four connectors, 23 in total:** Trino, ArangoDB, InfluxDB 2 and Firebird. Each has connection
  tests, permission checks, a read-only guard, discovery, snapshots, fingerprints and diffs.
- **Trino** also runs data contracts.
- **A shared HTTP base** (`sdk/http.py`) for engines reached over HTTP. CouchDB now uses it too.

## Important files

`connectors/src/dbchangelab_connectors/`: `sdk/http.py`, `analytical/trino*.py`,
`document/arangodb*.py`, `time_series/influxdb*.py`, `relational/firebird*.py`;
`connectors/tests/unit/test_http_engine_guards.py`; `connectors/tests/containers/compose.yml`.

## Decisions

- **Licences were checked first.** Trino and ArangoDB 3.11 are Apache 2.0, InfluxDB 2.7 is MIT,
  Firebird uses the IPL and IDPL, and its Python driver is BSD. ArangoDB changed its licence with
  3.12, so 3.11 is the version used.
- **Trino:** every statement runs in its own read-only transaction. Trino then refuses writes even
  from an administrator. Table functions are refused, because they pass text to another system.
- **ArangoDB and InfluxDB:** neither has a read-only session. The server parses each query without
  running it, and the adapter refuses anything but reads. This also catches a writing function
  under another name.
- **Firebird:** transactions are read-only, but sequences advance even there (measured on 4.0 and
  5.0). The adapter refuses such statements and declares read-only sessions as *partial*.
- **Trino does not list an account's rights.** The adapter asks with `EXPLAIN (TYPE VALIDATE)`,
  which runs nothing.

## Tests

| Suite | Result |
|---|---|
| Backend | 251 passed, 47 skipped (they need MySQL or MariaDB; that code did not change) |
| Frontend | 67 passed |
| Analysis | 65 passed |
| Connector unit | 243 passed |
| Conformance, 41 real targets, run in groups | 954 passed, 645 skipped (not applicable to the engine) |
| Smoke test on the Compose stack | passed |
| Production drill (deploy, load, restore, key rotation) | passed |

One CockroachDB 24.3 test exceeded its short time limit while ten suites ran at once. CockroachDB
was run again on its own and passed.

## Real integrations verified

Trino 476, ArangoDB 3.11.14, InfluxDB 2.7.12, Firebird 4.0.7 and 5.0.4 in containers, by the
conformance suite. All but Firebird 4.0 also by connection tests and snapshots through the running
platform.

## Not implemented

- **Databases:** SQL Server, DynamoDB Local and Oracle (their licence terms are for the owner to
  accept), Snowflake and BigQuery (paid accounts), and the rest of the Phase 0 list, such as Db2,
  Couchbase, Solr, Druid, Pinot, JanusGraph, Memgraph, QuestDB, VictoriaMetrics and Aerospike.
- For the new engines: linking source code written for them specifically, workload capture, query
  plans, change impact, experiments and rehearsals. Data contracts on Firebird.
- Email verification and single sign-on. Kotlin, C#, Ruby and PHP scanning.
- Never run for real: a GitHub App, the Claude API, a real mail provider, a cloud platform.

## Known limitations

- Each new database was tested as one node. Trino was tested with its memory and TPC-H catalogs
  only, not with a catalog in front of another database.
- See [known limitations](../release/known-limitations.md) for the limits of each engine.

## Security

- The HTTP base follows no redirects, uses no proxy, limits the size of an answer and applies the
  host policy. Trino's follow-up links are used for their path only, so a server cannot send the
  session elsewhere.
- Trino passwords are sent over TLS only. Flux queries cannot name another host. A Firebird
  database name cannot point to another machine.
- An InfluxDB token that may read authorizations sees all of them; only its own entry is used and
  nothing is stored.
- No independent security review has taken place.

## Next objectives

The owner's decision on licences and accounts (above), or a next group of open-source databases.

## CI

`conformance` now runs as four jobs.
