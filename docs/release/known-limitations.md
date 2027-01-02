# Known limitations (release 0.1.0 and the work after it)

Each feature guide lists its own limits; these matter most when deciding whether to use the
release.

## Databases

- 34 engines work: see the [support matrix](../database-support-matrix.md). SQL Server, Oracle,
  DynamoDB, Snowflake, BigQuery and the other engines in the original
  plan are **not implemented**.
- Change impact, compatibility and risk need PostgreSQL, MySQL, MariaDB or SQLite. Compatibility reports
  were tested end to end on PostgreSQL only.
- Experiments and failure rehearsals need PostgreSQL, MySQL, MariaDB or SQLite, on development or test databases.
- Neo4j, Cassandra and ScyllaDB offer connection, permission checks, discovery, snapshots and
  diffs only, and are not linked to application code. Neo4j Enterprise and clusters of any of
  the three were not tested.
- TimescaleDB, YugabyteDB, TiDB, Valkey and CouchDB offer connection, permission checks,
  discovery, snapshots and diffs; the first three also run data contracts, and TimescaleDB and
  YugabyteDB explain queries. Each was tested as one node, not as a cluster. TimescaleDB
  compression was not tested, and YugabyteDB's YCQL is not covered.
- TiDB and CouchDB have no read-only session. The adapter sends no writes, but only the
  account's rights stop them on the server; CouchDB needs a validation function for that.
- Trino, ArangoDB, InfluxDB and Firebird offer connection, permission checks, discovery,
  snapshots and diffs; Trino also runs data contracts. Each was tested as one node.
  - Trino: one catalog per connection. Only the memory and TPC-H catalogs were tested. Table
    properties are visible to table owners only.
  - ArangoDB: version 3.11 only. Later versions have a different licence and were not tested.
  - InfluxDB: version 2.7 only, not 1.x or 3. Measurements, tags and fields come from recent
    data. A token usually cannot see its own rights, so "can it write?" stays unknown.
  - Firebird: no TLS, only its own wire encryption. Reading a sequence advances it even in a
    read-only transaction; the adapter refuses that directly, but not inside a view or function.
- QuestDB, Prometheus and Solr offer connection, permission checks, discovery, snapshots and diffs.
  Each was tested as one node.
  - QuestDB: its open-source edition does not encrypt connections, so the password crosses the
    network unencrypted. SAMPLE BY, LATEST ON and ASOF JOIN are refused in queries. Live views are
    listed without their definition. Discovery needs catalog functions that QuestDB 8 does not have.
    The Enterprise edition was not tested.
  - Prometheus: no accounts with rights, so "can it write?" describes the server, not the account.
    Basic authentication only. Compatible servers (Thanos, Mimir, VictoriaMetrics) were not tested.
  - Solr: synonyms, stop words and other files of a config set are not read. To see whether the
    account can write, empty requests are sent to the update, schema and configuration endpoints.
- None of these three has a read-only session: the account or the server's settings must do the rest.
- Memgraph, Presto and Apache Druid offer connection, permission checks, discovery, snapshots and
  diffs; Presto also runs data contracts. Each was tested as one node.
  - Memgraph: accepts writes in a read session, and roles need an Enterprise licence, so every
    account can write. Only the adapter's query check keeps queries read-only. Labels and
    relationship types come from the first 100,000 nodes and relationships, indexes and constraints.
  - Presto: one catalog per connection, tested with the memory and TPC-H catalogs. Materialized views
    are not told apart.
  - Druid: data contracts are not run (no `EXISTS`). A datasource without loaded data is not listed.
    Only `druid-basic-security` permissions are read. Supervisors and lookups had nothing to list in
    the tests.
- VictoriaMetrics, Apache Pinot, JanusGraph, H2 and Aerospike offer connection, permission checks,
  discovery, snapshots and diffs, no data contracts or workload analysis. Each was tested as one
  node on one version.
  - VictoriaMetrics (single node): every account can write. Rules are seen only through vmalert.
  - Pinot: tables of the default database. It does not tell an account its rights, so the
    permission check answers "unknown".
  - JanusGraph: Gremlin Server runs any code it is sent and has no read-only accounts. The adapter
    sends only its own scripts and offers no free queries. Use it only where that account's power
    is acceptable.
  - H2: PostgreSQL server mode only, which does not encrypt. A wrong password shows as the server
    hanging up. Triggers, user-defined functions and rights are not read.
  - Aerospike: the Community edition only, so no accounts and no TLS. Records are never read.
- ArangoDB and InfluxDB have no read-only session either: the adapter checks each query on the
  server's own syntax tree, and the account's rights must do the rest.
- Workload capture needs PostgreSQL or MySQL.
- SSH tunnels work for the PostgreSQL and MySQL families only, client certificates for those,
  MongoDB and Redis. They were tested with PostgreSQL, MySQL, MariaDB, MongoDB and Redis, not with
  the compatible engines (CockroachDB, YugabyteDB, TimescaleDB, TiDB, Valkey).
- Redis Cluster was tested with three masters and no replicas, on Redis 7.4 only; settings and
  functions are read from one node. No cloud IAM sign-in. MongoDB SRV was tested with a local stand-in for the
  DNS answer.

## Source code

- Python, JavaScript, TypeScript, Java, Kotlin, Go, C#, Ruby, PHP, SQL and Prisma. Not Rust, Scala,
  Swift, Elixir or others. Each language covers a fixed list of libraries:
  [source analysis](../source-analysis.md).
- Static analysis misses dynamically built queries. Findings are marked exact, inferred or
  uncertain; no finding does not prove that nothing uses a table.
- GitHub, GitLab.com and Bitbucket Cloud. Neither way into a private repository has run against
  a real one: not the GitHub App, and not the GitLab or Bitbucket access token, which were tested
  against stand-ins for the hosts. Atlassian's users report that a Bitbucket *repository access
  token* cannot download archives; use an API token as `email:api_token`. Scans start by hand or from a push webhook. A push that
  arrives while a scan runs is not scanned separately.
- In framework migrations, loops over records and computed names are reported as not analysed.
  JavaScript and TypeScript helpers in other files are followed when they are given the database
  handle; helpers chosen at run time (Directus) or reached through an object (n8n) are not. Other
  languages' helpers in other files are not followed.

## Evidence and predictions

- Risk verdicts are rules over the available evidence, not guarantees. Durations are ranges and
  have not been checked against real deployments.
- The rehearsed failures are a lost connection and a lock timeout; not disk, server or
  replication failures.
- Drift alerts go to one email address and one webhook per schedule. The shortest interval is an hour, and a
  change made and undone between two of them is not seen. An incomplete snapshot (object limit)
  is stored but not compared. There is no continuous monitoring after deployment.
- The assistant's rule-based answers are tested. Free-form questions through Claude have **never
  run against the real provider**.
- Passports are signed only when a key is configured.
- Renames in schema diffs are suggestions: one object gone and one new with the same definition.

## Accounts and operation

- Email addresses can be confirmed, and confirmation can be required for the installation; both are
  off in effect until a mail server is set up. Tested with a local mail server only.
- Single sign-on: one OpenID Connect provider, tested with Dex. No SAML, no sign-out at the provider,
  no roles from the provider. Two-factor authentication can be required per
  organization, not for a whole installation. Password reset and invitations by email were tested with a local mail server only.
- One host, short interruptions on upgrade, no high availability or point-in-time recovery.
- No cloud platform has been tested. Alert rules exist, but nothing delivers alerts.
- Old snapshots and graphs are deleted only when a limit is set; other data is never pruned. There
  is no storage quota.
- No capacity test and no independent security review.

## Kubernetes

- The manifests in `infrastructure/kubernetes` were tried by hand on a single-node k3s cluster,
  not on a cloud provider, and CI does not check them. No Helm chart, autoscaling or backups.
- On the first deployment of that trial, the worker connected to Redis after Redis was late to
  start and then took no jobs until it was restarted. It did not happen again in two attempts to
  provoke it. The manifests restart a worker that stops answering; Docker Compose only reports it
  as unhealthy, so restart the `worker` service if jobs stay queued.
