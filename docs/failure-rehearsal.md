# Failure rehearsal and recovery

A rehearsal answers: if this change is stopped part-way, what is left, and does the recovery
work? It runs only on disposable copies, made as for
[experiments](experiments.md#isolation-by-engine), with the same
[setup and safety rules](experiments.md#safety-rules). PostgreSQL, MySQL, MariaDB and SQLite only.

## What happens

1. The change runs without a failure on a first copy. This defines the expected result. If it
   fails here, the rehearsal stops.
2. On a second copy the change runs while the failure is injected.
3. The recovery runs: the same change again, your statements (each committed on its own), or
   nothing.
4. Schema, rows and data contracts are compared after each step. Both copies are deleted.

## Failures that can be injected

| Failure | PostgreSQL | MySQL, MariaDB | SQLite |
|---|---|---|---|
| Connection lost after statement *n* | the server terminates the session | the server kills the session | the connection is closed without commit |
| Another session holds a lock | `SHARE ROW EXCLUSIVE` on the table you name | `LOCK TABLES … READ` on the table you name | a write lock on the whole database |

The connection is lost **between** statements, never in the middle of one. With "one
transaction" on, losing it after the last statement happens before the commit. The lock timeout
is 500 ms (1 s on MySQL, which counts in seconds). MySQL commits before and after every DDL
statement, so "one transaction" does not undo those. Disk-full, memory, server crash and replication failures are **not** simulated.

## Outcomes

| Outcome | Meaning |
|---|---|
| migration fails | The change fails without any injected failure |
| not reproduced | The change finished despite the injected condition |
| rolled back | No recovery was asked for and nothing changed |
| completed despite failure | No recovery was asked for and the change is fully applied |
| left partial | No recovery was asked for and part of the change remains |
| recovered | After recovery, the copy matches the uninterrupted run |
| restored | After recovery, the copy matches the starting state |
| not recovered | The recovery ran but matches neither |
| recovery failed | A recovery statement failed |

## Consistency checks

- Schema: columns, indexes, constraints, views and sequences (SQLite: its schema objects).
- Data: row count and a checksum of every table. Nulls are left out, so an added empty column is
  not reported as changed data.
- [Data contracts](data-contracts.md) of the project. Those that passed before the failure and
  are violated at the end are listed as broken. A contract on a table that the database does not
  have shows as `error`.

## Limitations

- Checking reads every row, under the connection's statement timeout.
- Sequence values, grants, functions, triggers and server settings are not compared. PostgreSQL
  checks ordinary tables; partitioned data is counted per partition.
- Statements using the current time or random values differ between the two copies and can
  show as "not recovered".
- Migration tools' own bookkeeping and rollback scripts are not run; paste their SQL.
- A passed rehearsal covers this failure at this point only, not every possible one.
