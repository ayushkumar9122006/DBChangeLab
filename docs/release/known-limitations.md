# Known limitations (release 0.1.0 and the work after it)

Each feature guide lists its own limits; these matter most when deciding whether to use the
release.

## Databases

- 14 engines work: see the [support matrix](../database-support-matrix.md). SQL Server, Oracle,
  DynamoDB, Snowflake, BigQuery and the other engines in the original
  plan are **not implemented**.
- Change impact, compatibility and risk need PostgreSQL, MySQL or SQLite. Compatibility reports
  were tested end to end on PostgreSQL only.
- Experiments and failure rehearsals need PostgreSQL or SQLite, on development or test databases.
- Neo4j, Cassandra and ScyllaDB offer connection, permission checks, discovery, snapshots and
  diffs only, and are not linked to application code. Neo4j Enterprise and clusters of any of
  the three were not tested.
- Workload capture needs PostgreSQL or MySQL.
- No SSH tunnels, cloud IAM, client certificates, MongoDB SRV or Redis Cluster/Sentinel.

## Source code

- Python, JavaScript, TypeScript, Java, Go, SQL and Prisma. Not Kotlin, C#, Ruby or PHP.
- Static analysis misses dynamically built queries. Findings are marked exact, inferred or
  uncertain; no finding does not prove that nothing uses a table.
- GitHub only. The private repository flow has not run against a real GitHub App. Scans are
  started by hand.
- JavaScript migration builders (such as Knex) are not analysed.

## Evidence and predictions

- Risk verdicts are rules over the available evidence, not guarantees. Durations are ranges and
  have not been checked against real deployments.
- The rehearsed failures are a lost connection and a lock timeout; not disk, server or
  replication failures.
- No scheduled snapshots, drift alerts or continuous monitoring after deployment.
- The assistant's rule-based answers are tested. Free-form questions through Claude have **never
  run against the real provider**.
- Passports are hashed, not signed. Export is JSON, Markdown or HTML; no PDF.

## Accounts and operation

- Two-factor authentication cannot be required. No email verification, invitations or single
  sign-on. Password reset by email was tested with a local mail server only.
- One host, short interruptions on upgrade, no high availability or point-in-time recovery.
- No cloud platform has been tested. Alert rules exist, but nothing delivers alerts.
- Stored data is never pruned, and there is no storage quota.
- No capacity test and no independent security review.
