# After release 0.1.0, round 6: JavaScript migrations and three more databases

The original plan is **still not finished**: see "Not implemented".

## Implemented

- **Change analysis of Knex, Sequelize and TypeORM migrations.** They were only listed with their tables
  before. Now they are read into ordered operations, so impact, risk and compatibility checks work on
  them. Helpers in the same file, constants, template strings, promise chains and raw SQL are followed.
  Anything else is reported as not analysed.
- **Redefined columns.** Knex `.alter()` and Sequelize `changeColumn` state a whole new column. If that
  makes a nullable column NOT NULL, the analysis now says that existing rows may be refused. This was
  missing for Django and for MySQL `MODIFY` too.
- **Three connectors: QuestDB, Prometheus and Apache Solr** (standalone and SolrCloud). Each connects,
  checks permissions, discovers metadata, takes snapshots and shows differences. There are now 26.

## Important files

- `analysis/src/dbchangelab_analysis/migrations/javascript.py`, `detectors/javascript.py`; tests
  `analysis/tests/test_js_migrations.py`, `test_framework_migrations.py` and `tests/frameworks/`.
- `backend/app/changes/{analyzer,behaviour}.py`, `backend/app/graph/resolver.py`.
- `connectors/src/dbchangelab_connectors/time_series/{questdb,prometheus}.py`, `search/solr.py` and
  their `_discovery.py` files; test servers in `connectors/tests/containers/`.

## Decisions

- **The libraries are the reference,** as in round five: the tests compare our reading with SQL recorded
  from the real library. This showed that TypeORM drops and re-adds a column whose type or length
  changes. The migration alone does not show whether it will, so both operations are listed as
  conditional.
- **QuestDB's own functions are refused by name.** Its read-only user may call `simulate_crash()` and
  `read_parquet()`, so the account alone does not protect the server.
- **Long QuestDB answers are cut by reconnecting.** QuestDB 9.4 sent a whole 100-million-row answer
  although asked to stop, which took 84 seconds.
- **Prometheus has no rights per account.** "Can it write?" therefore reports whether the server runs
  with its write endpoints enabled.
- **Settings that can hold credentials are only hashed** (Solr request handlers) or left out (Prometheus
  addresses and parameters).
- VictoriaMetrics was looked at and not built: it has no declared structure to take snapshots of.

## Tests

| Suite | Result |
|---|---|
| Analysis | 116 passed (15 new) |
| Backend | 259 passed, 47 skipped (they need MySQL or MariaDB; CI runs them) |
| Connectors, unit | 264 passed |
| Conformance of the new connectors | 132 passed on six server versions; 120 skipped, which belong to other engines |
| Frontend | 71 passed |
| Database migration up, down, up, check | passed |
| Smoke test on the Compose stack | passed; its GitHub scan step is left to CI |
| Production drill | passed |

The other 23 connectors did not change and were not run again here; CI runs them on every push.

## Real integrations verified

- Knex 3.3.0, Sequelize 6.37.8 and TypeORM 0.3.31 ran the test migrations on PostgreSQL 16 and MySQL 8.4.
- QuestDB 9.4.3 and 10.4.0, Prometheus 3.1.0 and 3.17.0, and Solr 9.11 and 10.1 ran the conformance suite.
  Each engine was also connected and captured through the running product. That showed that Solr
  refuses a host name its certificate does not contain; the product now says so.
- The migration reader ran over published packages. Counted, not checked one by one:

  | Package | Files | Operations | Of these not analysed |
  |---|---|---|---|
  | Backstage (four plugins, Knex) | 70 | 283 | 32 |
  | Directus (Knex) | 114 | 389 | 75 |
  | Flowise (TypeORM) | 240 | 698 | 96 |
  | n8n (TypeORM through its own wrapper) | 132 | 599 | 594 |
  | Ghost (Knex through its own helpers) | 125 | 127 | 127 |
  | Medusa 1 (TypeORM, compiled to old JavaScript) | 82 | 82 | 82 |

  Projects that write migrations through their own helper files get almost nothing from this.

## Not implemented

- Needs the owner: licences for SQL Server, DynamoDB Local and Oracle; paid cloud databases; a GitHub
  App, Claude API key, mail provider and single sign-on provider; an independent security review;
  creating the `v0.1.0` tag.
- Still buildable: more databases (Aerospike, Memgraph, JanusGraph, Druid, Pinot, OpenTSDB), helpers in
  other files, and the other items under "Not implemented" in [status](../status.md).

## Limitations

- QuestDB's open-source edition does not encrypt connections: the password crosses the network unencrypted.
  Its own query clauses (SAMPLE BY, LATEST ON, ASOF JOIN) are refused.
- Prometheus: basic authentication only; compatible servers were not tested.
- Solr: files of a config set, such as synonyms, are not read.
- The new connectors have no data contracts, workload capture or change analysis, and were tested as one
  node. See [known limitations](../release/known-limitations.md).

## Security

- None of the three has a read-only session. The adapters call only fixed endpoints or checked queries,
  and the connection test reports accounts or servers that can write.
- To learn whether a Solr account can write, the adapter sends empty requests to the update, schema and
  configuration endpoints. They contain nothing to store.
- Migration code is never run, and operations hold no SQL text, defaults or literal values.

## Next

Approval, then another round from "Still buildable", or the items that need the owner.
