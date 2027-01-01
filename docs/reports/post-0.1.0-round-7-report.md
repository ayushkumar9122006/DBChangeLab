# After release 0.1.0, round 7: migration helpers and three more databases

The original plan is **still not finished**: see "Not implemented".

## Implemented

- **Migration helpers in other files.** Knex, Sequelize and TypeORM helpers imported from local files
  are now followed when they are given the database handle, through re-exports and class methods.
  A helper that yields nothing readable stays one "not analysed" note.
- **Wrapped `up` functions** (`module.exports = wrapper(async function up(knex) {...})`) and calls as
  TypeScript compiles them (`(0, module.name)(...)`) are now read.
- **Two mistakes fixed:** `.d.ts` files and helper files were counted as migrations.
- **Three connectors: Memgraph, Presto and Apache Druid.** Each connects, checks permissions, discovers
  metadata, takes snapshots and shows differences; Presto also runs data contracts. There are now 29.

## Important files

- `analysis/src/dbchangelab_analysis/migrations/{javascript,modules}.py`, `detectors/javascript.py`,
  `scanner.py`; tests in `analysis/tests/test_js_migrations.py`.
- `connectors/src/dbchangelab_connectors/graph/memgraph.py`, `analytical/{presto,druid}.py` and their
  discovery files; `analytical/trino.py` (shared with Presto), `graph/neo4j.py` (shared with Memgraph).
- Test servers: `connectors/tests/containers/compose.yml`, `init/presto/`, `init/druid/`; a new CI group.

## Decisions

- **Helpers are read, not guessed.** A helper is followed only when it is a local file and receives
  the handle. Nothing is run.
- **Memgraph gets a stricter query check than Neo4j** (must start with `MATCH`, `UNWIND`, `WITH` or
  `RETURN`, no procedures), because Memgraph accepted a write in a read session.
- **Druid has no data contracts:** one of the rule types needs `EXISTS`, which Druid lacks.
- **The Druid image runs one service per container.** The tests start all of them in one container.

## Tests

| Suite | Result |
|---|---|
| Analysis | 119 passed (3 new) |
| Backend | 259 passed, 47 skipped (they need MySQL or MariaDB; CI runs them) |
| Connectors, unit | 282 passed |
| Conformance of the new connectors | 65 passed on one server version each; 61 skipped, which belong to other engines |
| Neo4j 5.26 and Trino 476, whose code is shared | passed |
| Frontend | 71 passed |
| Database migration up, down, up, check | passed |
| Smoke test on the Compose stack | passed; its GitHub scan step is left to CI |
| Production drill | passed |

## Real integrations verified

- Memgraph 3.7.0, Presto 0.295 and Apache Druid 34.0.0 ran the conformance suite, with TLS.
- The migration reader ran over published packages, before and after this round, on the same files:

  | Package | Files | Operations / not analysed, before | after |
  |---|---|---|---|
  | Ghost 6.85.2 | 125 → 124 | 127 / 127 | 264 / 89 |
  | Flowise 1.6.0 | 90 → 45 | 147 / 51 | 102 / 6 |
  | n8n db 2.7.5 | 251 → 128 | 718 / 713 | 603 / 598 |
  | Directus 40.0.1 | 110 | 378 / 68 | 378 / 68 |
  | Backstage catalog 4.0.6 | 47 | 225 / 25 | 225 / 25 |

  The drop in files for Flowise and n8n is the `.d.ts` files. Ghost's gain is from wrapped `up`
  functions. **Following helpers in other files changed nothing on these five:** Directus picks its
  helper code at run time, and Ghost and n8n reach theirs through objects. It is verified only on
  our own test cases. The counts were not checked one by one.

## CI

- The first run failed in the new Druid job: a new account takes a moment to reach every Druid
  service, and the local server already had it. The test setup now waits for it.
- The next run failed in one backend job: the live public GitHub scan hit GitHub's anonymous request
  limit on the shared runner. The smoke test and production drill were skipped because of it. The
  connector jobs, the new one included, passed in that run.

## Not implemented

- Needs the owner: licences for SQL Server, DynamoDB Local and Oracle; paid cloud databases; a GitHub
  App, Claude API key, mail provider and single sign-on provider; an independent security review;
  creating the `v0.1.0` tag.
- Still buildable: more databases (Aerospike, JanusGraph, Pinot, OpenTSDB, H2), helpers reached
  through objects, and the other items under "Not implemented" in [status](../status.md).

## Limitations

- Memgraph: every account can write; only the query check keeps queries read-only.
- Druid: a datasource without loaded data is not listed; only `druid-basic-security` rights are read.
- The new connectors have no workload capture or change analysis, and were tested as one node on one
  version. See [known limitations](../release/known-limitations.md).

## Security

- Memgraph has no read-only session and no limited accounts without a licence. The connection test
  reports that the account can write.
- The Druid adapter calls only read endpoints and the native SQL endpoint, which cannot write.
- Migration code is never run, and operations hold no SQL text, defaults or literal values.

## Next

Approval, then another round from "Still buildable", or the items that need the owner.
