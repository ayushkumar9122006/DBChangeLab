# After release 0.1.0, round 11: more engines, made-up rows, private repositories, Kubernetes

Waiting for approval.

The owner asked for the remaining work. This round is what could be built and tried without paid
accounts or outside people. **It is not everything**: see "Not implemented".

## Implemented

- **Experiments and failure rehearsals on MariaDB.**
- **Redis Cluster:** every master is checked against the host policy, read and counted.
- **Data contracts on MongoDB**, as read-only aggregations.
- **Made-up rows** in an experiment's disposable copy (up to 1,000,000, five tables).
- **Private GitLab.com and Bitbucket Cloud repositories**, read with an access token that is
  stored encrypted.
- **Kubernetes manifests** with kustomize.

## Important files

`connectors/src/dbchangelab_connectors/relational/mysql_experiment.py`, `key_value/redis.py` and
`redis_discovery.py`, `document/mongodb_contracts.py`, `sdk/generate.py`,
`backend/app/source/tokens.py`, `providers.py` and `router.py`,
`backend/alembic/versions/0025_repository_tokens.py`, `infrastructure/kubernetes/`, and the
experiments, contracts and repository pages in `frontend/src/features/`.

## Decisions

- Made-up values come from a row number, not from real values: no personal data is copied and the
  result can be repeated. Their distribution is not that of real data, and the result says so.
- MongoDB contracts treat a missing field as null, and report a field that no document has as an
  error, so that a mistyped name cannot pass.
- A repository token is write-only. It can be replaced, never read back.
- The Kubernetes worker has one replica, because it also runs the scheduler.

## Tests

Backend 293 passed, 51 skipped; connectors 308; analysis 119; frontend 75. Lint, types and import
contracts are clean. Migrations were upgraded, downgraded, upgraded and compared with the models.
Conformance tests for the changed engines were run against real servers. The Compose smoke test
and the production drill were not run by hand this round; CI runs them on the pushed commit.

## Real integrations verified

- MariaDB 10.11 and 11.4 (experiments, rehearsals); a three-master Redis 7.4 cluster.
- MongoDB 6.0, 7.0 and 8.0 (contracts).
- Made-up rows on PostgreSQL 16, MySQL 8.4, MariaDB 11.4 and SQLite.
- The Kubernetes manifests on a single-node k3s 1.34 cluster: a fresh deploy,
  `scripts/smoke-test.sh` over HTTPS, and the web pod blocked from PostgreSQL. By hand, not in CI.

**Not verified:** private repositories. The token flow was tested against stand-ins for GitLab and
Bitbucket only.

## Not implemented

Cloud IAM and KMS; calls between repositories; analysis of MongoDB and Redis migrations;
compatibility and workload analysis for document and key-value databases; data contracts on Redis;
experiments on other engines; workload generation; disk and server failure injection; more ML
models; SAML; object storage; a Helm chart; high availability and point-in-time recovery; delivery
of operational alerts; 14 of the 48 planned databases.

Never run against the real thing: the Claude provider, a GitHub App, a private GitLab or Bitbucket
repository, a mail provider, a webhook sent by GitHub, GitLab or Bitbucket, a cloud deployment.

## Limitations

- Redis Cluster was tested with no replicas and on Redis 7.4 only.
- MongoDB date fields cannot be given a range in a contract.
- The size limit of an experiment is checked before rows are generated, not after.
- Atlassian's users report that a Bitbucket repository access token cannot download archives; the
  instructions ask for an API token instead.
- In the Kubernetes trial, a worker whose broker was late at start once took no jobs until it was
  restarted. It could not be reproduced. Kubernetes restarts such a worker; Compose does not.

## Security

- Repository tokens are encrypted with the organization's data key, left out of responses, job
  records, logs of the request and the audit trail, and sent only to the repository's host.
- Data is generated only in the disposable copy. The connection's database is not written to.
- Kubernetes pods run without root or added capabilities, the namespace enforces the `restricted`
  level, and network policies limit who reaches PostgreSQL, Redis and the API.
- No independent security review has been done.

## Next

Approval. What remains mostly needs accounts, licences, money or outside people.
