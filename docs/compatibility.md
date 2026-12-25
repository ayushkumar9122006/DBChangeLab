# Cross-version compatibility

The **Compatibility Simulator** answers: which application version works with which schema
version, and in what order can the change be rolled out? It is static. **Nothing is executed
and no database or repository is contacted.**

## Versions

- **Application version:** one source scan of a repository. *Running* defaults to the latest
  scan; *new* is a scan you choose (for example of a release branch), or left out. Up to 10
  repositories, each deployed on its own schedule.
- **Schema version:**
  - *current*: the latest snapshot of the chosen connection;
  - *expanded (proposed)*: the snapshot plus the backward-compatible part of the change, with
    renamed or retyped columns kept under both names and new required columns nullable. The
    migration does not do this; it is what an expand step would look like;
  - *after migration*: the snapshot plus every operation in the migration.

The change is a repository migration or proposed SQL, read as in
[migration analysis](migration-analysis.md). PostgreSQL, MySQL, MariaDB and SQLite only: document and
key-value databases do not share this schema migration model.

## Cells and verdicts

| Status | Meaning |
|---|---|
| Breaks | The code names a table or column that the schema does not have. |
| At risk | Might fail or behave differently (see below). |
| Unknown | Part of the migration or a scan was not fully analysed. |
| No issue found | The checks found nothing. This is **not** proof of compatibility. |
| Not evaluated | No scan was given for that application version. |

*At risk* covers: a changed column type; a column that may now be NULL, or rejects NULL;
writes that do not set a new required column; new or removed constraints on written tables;
code that names no columns of a table that loses one; ambiguous names; names the new version
uses that neither schema has; and anything from a use the scanner marked uncertain.

Names the running code already fails to find are listed separately as existing mismatches, not
blamed on the change.

## Rollout scenarios

| Scenario | Steps that must hold |
|---|---|
| Migrate, then roll out | running code on the new schema (instances and workers not yet replaced), new code on the new schema |
| Roll out, then migrate | new code on the current schema, then on the new schema |
| Expand, roll out, contract | running and new code on the expanded schema, new code on the final schema |

A step is as bad as the worst repository in it, because repositories deploy at different times.
Affected background jobs of the running version are named, since workers can outlive a web
deployment. A scenario is **recommended** only if every step after the start has no issue
found. If none qualifies, none is recommended.

## Limitations

- An application version is what one static scan sees. Dynamic SQL, unanalysed languages and
  wrappers are not checked; uses whose table is unknown are counted in the report.
- A repository is one unit of deployment. All its code counts, including test fixtures, seed
  scripts and code for other databases; these show up as existing mismatches or extra findings.
- A read and a write cannot be told apart into insert and update, so a new required column is
  *at risk* for every writer.
- Query semantics, transactions and queued message formats are not compared.
- The expand-and-contract sequence is a description of steps, not generated SQL.

## API

`POST` and `GET …/projects/{project}/compatibility-reports`, `GET …/{id}`. `change.read` to
read, `change.analyze` to create. Creating shares the change-analysis rate limit.
