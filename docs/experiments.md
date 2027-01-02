# Experiments and benchmarks

An experiment applies a change to a disposable copy of a database and measures your queries
before and after. It is the only part of DBChangeLab that writes to anything, and it writes only
to the copy.

## Made-up rows

An experiment can add up to 1,000,000 made-up rows (`generate`: table and count, at most five
tables) to the copy before it measures, so that a small test database can show how a change
behaves on a bigger table. The connection's own database is not written to.

- Values come from a row number. Of the real rows, only the keys a foreign key points to are
  read, plus counts and the highest numeric key.
- Columns with a default, identity or generated value are left to the database.
- The values are regular: selectivity and timings differ from those of real data.
- A column that cannot be null and has a type that is not generated, a composite foreign key,
  or a check constraint the values do not meet stops the experiment with the database's reason.
- The connection's size limit is checked before rows are added, not after.

## Isolation by engine

| Engine | Copy | Source |
|---|---|---|
| PostgreSQL 13+ | `CREATE DATABASE dbcl_exp_… TEMPLATE <database>`, dropped afterwards | read only |
| SQLite | the file copied to a temporary directory, removed afterwards | read only |
| MySQL 8.0, 8.4; MariaDB 10.11, 11.4 | a new database `dbcl_exp_…` with the same tables, rows and views, dropped afterwards | read only |
| All others | none: the experiment is refused | — |

## Setting up PostgreSQL

Use a test server, and an account made for experiments that owns the database to copy:

```sql
CREATE ROLE experimenter LOGIN CREATEDB PASSWORD '...';
CREATE DATABASE shop_test OWNER experimenter;
```

Load test data into it, then add it as a connection marked **development** or **test**. The copy
includes all of the data, so it needs as much disk again.

An experiment is **refused** when the account is a superuser, can create roles, replicate or
reach server files; when it lacks `CREATEDB` or does not own the database; when the database
has foreign servers or `dblink`/`postgres_fdw`; or when it is larger than the size limit.
PostgreSQL will not copy a database that other sessions are connected to; the experiment then
fails and says so.

## Setting up MySQL or MariaDB

Use a test server, and an account that can read the database to copy and change only the copies:

```sql
CREATE USER 'experimenter'@'%' IDENTIFIED BY '...';
GRANT SELECT, SHOW VIEW ON `shop_test`.* TO 'experimenter'@'%';
GRANT ALL PRIVILEGES ON `dbcl\_exp\_%`.* TO 'experimenter'@'%';
```

Name the database in the connection. An account with any other right to change something, or with
roles, is **refused**: the server itself then keeps every statement inside the copy. Statements
and queries must name tables without their database, and `/*! ... */` comments are refused.

Triggers, routines and events are not copied, so their effect is not seen. Tables are copied one
after the other, without locks: writes to the source meanwhile can leave them out of step.
Federated and merge tables, sequences, system-versioned tables, and views that read another
database, are refused.

## Safety rules

- Development and test connections only; never staging or production.
- Maintainer role or above, and an explicit authorisation on each experiment.
- Change statements are limited to tables, columns, indexes, views, sequences and data
  (`CREATE`, `ALTER`, `DROP`, `INSERT`, `UPDATE`, `DELETE`, `TRUNCATE`, `COMMENT`). Anything
  else, including statements that cannot be parsed, is refused before anything runs.
- Workload queries are single `SELECT`s and run in read-only transactions.
- Time limits per statement and per experiment; limits on size, concurrency and rate.
- The copy is deleted on success, failure and cancellation. If a worker dies, the list shows
  that a copy may remain, and the next experiment on that connection drops it (PostgreSQL, MySQL, MariaDB).

## What is measured

Per query: one warm-up run, then 20 timed runs (5 to 200 through the API); median, 95th
percentile, rows returned and the plan. Per statement: duration. Database size before and after.

| Outcome | Meaning |
|---|---|
| change failed | A statement failed; nothing is measured after it |
| queries broke | A query that ran before fails after |
| slower / faster | A median moved by at least 1.5 times and 1 ms |
| no difference observed | Every query ran and none moved that much |
| inconclusive | A query did not run even before the change |

The report (Markdown) records the change, queries, run count and results so the experiment can
be repeated.

## What the figures do not mean

Times are client-side, on one connection, on an idle copy, with data as it was in the test
database. They do not predict production duration, locking or behaviour under concurrency.
CPU, memory and I/O are not measured.

## Limitations

- No synthetic data or workload generator: you provide the data and the queries.
- Writes are not benchmarked.
- A migration is run statement by statement, not through its migration tool.
- PostgreSQL, MySQL and MariaDB copies are made on the same server, so they compete with its other databases.
