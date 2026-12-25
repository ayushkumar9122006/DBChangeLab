# After release 0.1.0: account security, three databases, Java and Go

The owner asked for the remaining items. This covers those that need no paid account, licence
acceptance or third party. It is not a finished plan: see "Not implemented".

## Implemented

- **Accounts:** two-factor login (authenticator app, ten recovery codes), password reset by email
  or operator command, password change, list and end sessions. New page: Settings → Your account.
- **Databases:** Neo4j, Apache Cassandra and ScyllaDB: connection, TLS, permission check,
  read-only guard, discovery, snapshots, fingerprints and diffs.
- **Source analysis:** Java and Go ([list](../source-analysis.md)). SQL with backticks is now read
  as MySQL when the driver is unknown, in every language.

## Important files

`backend/app/auth/{account,account_router}.py`, `backend/app/core/{totp,mail}.py`, migration
`0018`, `backend/app/admin.py`; `frontend/src/features/settings/AccountPage.tsx`,
`frontend/src/features/auth/ResetPasswordPages.tsx`;
`connectors/src/dbchangelab_connectors/{graph,wide_column}/`;
`analysis/src/dbchangelab_analysis/detectors/{java,go,common}.py`.

## Decisions

- The two-factor secret is encrypted with the key-encryption key; key rotation re-wraps it.
- A password reset does not turn off two-factor login. The operator can, for a locked-out user.
- Neo4j sessions use the READ access mode, which the server enforces even for administrators.
  `LOAD CSV` and procedures are refused as well: they can reach other systems.
- Cassandra and ScyllaDB share one implementation but stay separate connectors. Each refuses the
  other's server. Only the configured node is contacted.
- Java and Go calls are followed through the declared type of a variable.

## Tests

| Suite | Result |
|---|---|
| Backend | 245 passed, 19 skipped (they need a MySQL server) |
| Frontend | 63 passed |
| Analysis | 65 passed |
| Connector unit | 198 passed |
| Conformance (real databases) | 706 passed, 344 skipped, see below |
| Production drill | 26 checks passed |
| Smoke test on the Compose stack | passed |

Conformance ran in two parts on 25 targets: 110 passed on the five new ones (Neo4j 5.26 and
2025.10, Cassandra 4.1 and 5.0, ScyllaDB 2025.1) and 596 on the others. Skipped tests are checks
that do not apply to an engine.

The first CI run failed two Neo4j checks: when a host name has several addresses, a wrong
certificate was reported as "could not reach the server". The connection was refused either way.
The connector was fixed and a regression test added.

A later run failed two time-limited checks (CockroachDB, MySQL) on a commit whose parallel run
passed: 23 servers on one CI machine were too many. CI now uses two machines, and a unit test checks
that every connector and server is in one of the groups. CI no longer generates the support matrix from its
evidence; it is generated from a full local run and committed, as before.

## Real integrations verified

- The three databases, also through the whole platform: saved credentials, connection test and a
  snapshot made by the worker.
- Password reset mail through a real SMTP server on the test machine, without TLS or login.
- Two-factor setup and login in Chromium.
- The analyser on published code: memos 0.31.0 (Go, 502 files) and keycloak-model-jpa 26.8.4
  (Java, 326 files). No file failed. This found and fixed two errors. Accuracy was not measured
  against a hand-checked answer.

## Not implemented

- Databases: SQL Server (needs acceptance of Microsoft's licence), Snowflake, BigQuery (need paid
  accounts), Oracle, DynamoDB and the rest of the original list.
- Neo4j, Cassandra and ScyllaDB: change impact, workload, contracts, experiments, links to code.
- Requiring two-factor login, email verification, invitations, single sign-on.
- Kotlin, C#, Ruby and PHP analysis.
- Never run for real: a GitHub App, the Claude provider, a cloud deployment, an outside mail
  provider. No independent security review.

## Limitations

- Neo4j Enterprise and clusters of any of the three databases were not tested. Neo4j Community
  accounts can always write outside DBChangeLab.
- ScyllaDB shows its version only to roles that may read `system.versions`.
- A lost key-encryption key also loses two-factor secrets; `disable-mfa` recovers the accounts.

## Security

Codes work once and guesses are limited to 20 an hour per user. Reset tokens are stored as hashes,
expire, and are never logged. The answer to a reset request does not reveal whether the account
exists. The route sweep covers the new endpoints. Gitleaks found nothing.

## Next objectives

A trial deployment with a real mail provider, a real GitHub App and a Claude key; then change
impact for the engines that only have discovery.
