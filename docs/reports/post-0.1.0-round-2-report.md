# After release 0.1.0, round 2: invitations, required two-factor login, five databases, MariaDB impact

The owner asked for the project to be completed as far as possible. This covers more of what needs
no paid account, licence acceptance or third party. The original plan is **still not finished**:
see "Not implemented".

## Implemented

- **Invitations:** invite someone by email address and role. With a mail server the link is sent;
  without one it is shown once to the person who invites. Links work once, for that address only,
  and expire after 7 days. Invited people can register while sign-up is closed.
- **Required two-factor login:** an organization can demand it. Members without it are held at the
  setup page and get no data until they turn it on.
- **Databases:** TimescaleDB, YugabyteDB, TiDB, Valkey and Apache CouchDB: connection, TLS,
  permission check, read-only guard, discovery, snapshots, fingerprints and diffs. TimescaleDB,
  YugabyteDB and TiDB also run data contracts; TimescaleDB and YugabyteDB explain queries.
- **MariaDB:** change impact and compatibility reports, with rules of its own.

## Important files

`backend/app/organizations/invitations.py`, migration `0019`, `backend/app/changes/behaviour.py`;
`frontend/src/features/auth/InvitationPage.tsx`, `frontend/src/features/settings/MembersPage.tsx`;
`connectors/src/dbchangelab_connectors/`: `relational/{tidb,yugabytedb}.py`,
`time_series/timescaledb.py`, `key_value/valkey.py`, `document/couchdb*.py`.

## Decisions

- Only a hash of the invitation secret is stored. Only owners can invite owners. Whoever turns on
  required two-factor login must already use it, so an organization cannot lock itself out.
- The MariaDB rules were measured, not copied from MySQL: more changes are instant, `NOCOPY`
  exists, and from 11.2 a copying `ALTER TABLE` lets writes continue. An unknown version is
  treated as an older one.
- Each compatible engine is its own connector and refuses other servers. Shared code stays shared.
- TiDB accepts read-only transactions only as a no-op, and CouchDB has none, so both declare
  read-only sessions as *partial*.
- TimescaleDB's own triggers are left out of snapshots, and a continuous aggregate is compared by
  its written query: both otherwise contain server-specific numbers.
- CouchDB uses Python's own HTTP client: no new dependency.

## Tests

| Suite | Result |
|---|---|
| Backend | 251 passed, 47 skipped (they need MySQL or MariaDB: next row) |
| Migration rules with MySQL 8.0 + MariaDB 10.11, and MySQL 8.4 + MariaDB 11.4 | 90 passed each |
| Frontend | 67 passed |
| Analysis | 65 passed |
| Connector unit | 213 passed |
| Conformance, 36 real targets, run in groups | 842 passed, 418 skipped (not applicable to the engine) |
| Smoke test on the Compose stack | passed |
| Production drill (deploy, load, restore, key rotation) | passed |
| Browser: invite, register, forced two-factor setup, used link refused | passed |

## Real integrations verified

- TimescaleDB 2.17.2 (PostgreSQL 16), YugabyteDB 2024.2 and 2025.1, TiDB 8.5.0, Valkey 8.1.13 and
  CouchDB 3.4.3 in containers, by the conformance suite and by connection tests and snapshots
  through the running platform.
- A MariaDB 11.4 change analysis through the running platform, against a real snapshot.

## Not implemented

- **Databases:** SQL Server, DynamoDB Local and Oracle (their licence terms are for the owner to
  accept), Snowflake and BigQuery (paid accounts), and the rest of the Phase 0 list, such as Db2,
  Firebird, Couchbase, Solr, Druid, Pinot, Trino, ArangoDB, JanusGraph, Memgraph, InfluxDB,
  QuestDB, VictoriaMetrics and Aerospike.
- Email verification and single sign-on. Kotlin, C#, Ruby and PHP scanning.
- Workload capture, experiments and rehearsals for the new databases.
- Never run for real: a GitHub App, the Claude API, a real mail provider, a cloud platform.

## Known limitations

- Every new database was tested as one node, not a cluster. TimescaleDB compression, YugabyteDB's
  YCQL and TiDB placement policies or TiFlash are not covered.
- MariaDB copies with cascading foreign keys may still block writes from 11.2 on; not analysed.
- The invitation email was tested with a local mail server in the test suite only.
- See [known limitations](../release/known-limitations.md).

## Security

- Invitation tokens travel in the URL fragment, which browsers do not send to servers. Creating,
  accepting and revoking are audited; invitations are rate limited and isolated per organization
  by row-level security.
- The CouchDB adapter sends only GET requests, `_find` and `_explain`; update, show, list and
  rewrite functions are refused. It follows no redirects and limits the answer size.
- No independent security review has taken place.

## Next objectives

The owner's decision on licences and accounts (above), or the next group of open-source databases.

## CI

`conformance` now runs as three jobs, and the backend job also starts MariaDB 11.4.
