# Migration intelligence and change impact

The **Change Impact Lab** answers "what could this migration break?" before it runs. It reads a
migration statically, compares it with the latest schema snapshot of a connection, and traces
the changed objects through the [dependency graph](dependency-graph.md). **Nothing is executed
and the target database is not contacted.**

## Inputs

- A migration found by the latest scan of a repository, or proposed SQL typed by the user
  (up to 200 000 characters). Proposed SQL is **not stored**; its SHA-256 and the operations
  read from it (object names, types, flags; never literal values) are.
- A database connection with a schema snapshot. PostgreSQL, MySQL, MariaDB and SQLite only.

## Discovery and parsing

| Source | How it is read |
|---|---|
| SQL files (including Prisma, Flyway-style and other SQL migrations) and proposed SQL | A DDL/DML statement reader for common PostgreSQL, MySQL and SQLite forms |
| Alembic | `upgrade()` only, from the syntax tree; `batch_alter_table` and `autocommit_block` are understood |
| Django | The `operations` list, from the syntax tree |

Python files are never imported or run. Anything not understood (other statements, helper
functions, `RunPython`, computed names) becomes an **opaque** operation. JavaScript migration
builders (Knex, Sequelize, TypeORM) are listed but not analysed.

Migrations are ordered into chains by revision/parent or version number. Multiple heads,
missing parents, cycles and duplicate versions are reported.

Scans made before analyser 0.6.0 have no operations: scan the repository again.

## What is checked

- **Schema impact:** each operation against the snapshot as changed by the operations before
  it: `applies`, `already_applied`, `conflict`, `new_object` or `unknown`.
- **Data loss:** drop table or column, truncate, delete, update.
- **Breaking changes:** renames, type narrowing and conversion, `NOT NULL` without a default,
  constraints that existing rows may violate, foreign keys on dropped objects, affected indexes.
- **Execution:** lock mode, table scans and rewrites, whether reads or writes are blocked,
  MySQL `ALGORITHM` availability, `CONCURRENTLY` inside a transaction, statements SQLite
  refuses, partially applied migrations and locks held until commit.
- **Application impact:** the blast radius of every changed table or column, with links to the
  code at the scanned commit. Migration files are left out of it.

Recommendations are fixed, per finding (for example expand-and-contract for renames).

## Severity, confidence and risk

Severity (`critical`, `high`, `medium`, `low`, `info`) says how much a finding matters if it is
right; confidence says how much the analysis knows. `critical` is used when code **confirmed**
to use an object would break because it is dropped or renamed. Tables estimated below 10 000
rows lower the severity of blocking operations.

Every analysis lists its checks as `ran`, `partial` or `skipped`, with the reason. Unless all
ran, the result is marked **inconclusive**, and a result without a finding above `low` has risk
`unknown`, never `none`.

## How the engine rules are verified

`backend/tests/test_change_behaviour.py` runs statements on real engines and compares what
happens (lock modes, relfilenode changes, table scans, `ALGORITHM`/`LOCK` acceptance,
refusals) with the rules in `app/changes/behaviour.py`:

- PostgreSQL 16 (the version the test stack and CI run).
- MySQL 8.4 (locally and in CI) and 8.0 (locally, once). Set `DBCL_TEST_MYSQL_URL`.
- MariaDB 11.4 (locally and in CI) and 10.11 (locally, once). Set `DBCL_TEST_MARIADB_URL`.
  MariaDB has its own rules: more changes are instant, `NOCOPY` exists, and from 11.2 a copying
  `ALTER TABLE` lets writes continue (tables whose foreign keys cascade can be an exception;
  that is not analysed).
- SQLite as bundled with the Python that runs the tests.

Rules for other versions follow the engines' documentation and are **not** verified by test.
Not every individual rule has its own case.

## Limitations

- Static only: run-time SQL, data contents and code paths are unknown.
- The snapshot may not match the database the migration will run on; row counts are estimates.
- Durations are not estimated (deployment risk is Phase 12).
- Triggers, views, rules, replication and concurrent sessions are not analysed.
- MongoDB and Redis migrations are not analysed.
- Application impact inherits the graph's limitations; code it does not see is not listed.

## API

`GET …/projects/{project}/migrations`, `POST` and `GET …/change-analyses`,
`GET …/change-analyses/{id}`. Reading needs `change.read` (viewer and above), analysing
`change.analyze` (analyst and above). Analysis is synchronous and rate-limited per project.
