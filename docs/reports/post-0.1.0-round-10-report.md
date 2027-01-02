# After release 0.1.0, round 10: alerts, more sources, secure connections, single sign-on

Approved and merged.

The owner asked for every feature that was still missing, within a few hours. Most of the list
from round 9 is now built, **not all of it**: see "Not implemented".

## Implemented

- **Drift alerts** by email and webhook (JSON with a stable event id, not signed; up to three attempts), per schedule.
- **Snapshots:** export as JSON, retention per schedule, and "possibly renamed" hints in diffs.
- **Dependency graph:** a path finder in the interface and an optional limit on stored versions.
- **Passports:** optional Ed25519 signature with a published public key, and PDF export.
- **Sources:** public GitLab.com and Bitbucket Cloud repositories; push webhooks that queue a scan.
- **Connections:** client certificates (PostgreSQL, MySQL, MariaDB, MongoDB, Redis), SSH tunnels
  (PostgreSQL and MySQL families), MongoDB SRV and X.509 login, Redis through Sentinel.
- **Experiments and failure rehearsals on MySQL**, on a disposable database.
- **Single sign-on** through one OpenID Connect provider.
- The production stack passes the new settings through and creates a passport signing key.

## Important files

`backend/app/snapshots/alerts.py`, `backend/app/source/providers.py`, `backend/app/source/webhooks.py`,
`backend/app/passports/signing.py`, `backend/app/passports/pdf.py`, `backend/app/auth/oidc.py`,
`backend/app/auth/oidc_router.py`, `backend/alembic/versions/0022` to `0024`,
`connectors/src/dbchangelab_connectors/sdk/tunnel.py`,
`connectors/src/dbchangelab_connectors/relational/mysql_experiment.py`, `connectors/tests/conformance/test_reachability.py`,
`frontend/src/features/` (auth, graph, passports, schemas, source), `infrastructure/production/`.

## Decisions

- Alert webhooks must be public `https://` addresses; the checked address is pinned for the request.
- A single sign-on identity is linked to an existing account only when both sides confirmed the
  email address. The account's own two-factor authentication still applies.
- SSH host keys must be entered. An unknown or changed key stops the connection.
- The PDF is written directly instead of with a PDF library: those need Pillow, whose current
  release has an unfixed vulnerability (CVE-2026-137940) that CI's audit refuses.
- A MySQL account for experiments may change only databases named `dbcl_exp_…`; any other account is
  refused, so the server enforces the limit, not only the statement checks.
- Retention never deletes evidence that an analysis, a compatibility report or the current graph
  was made from.
- New dependencies: paramiko (LGPL), dnspython, fonttools; the DejaVu fonts are bundled with their licence.

## Tests

Backend 292 passed, 50 skipped; connectors 306; analysis 119; frontend 75. Lint, types and import
contracts are clean. Migrations were upgraded, downgraded, upgraded and compared with the models.
The skipped backend tests need other engines or live access; CI runs the ones its services allow.
The Compose smoke test and the production drill passed. CI results are on GitHub Actions.

## Real integrations verified

- PostgreSQL, MySQL, MariaDB, MongoDB 8 and Redis with client certificates; PostgreSQL and MySQL
  through a real OpenSSH server; Redis Sentinel. The engines' existing conformance suites still pass.
- Experiments, rehearsals and contracts on copies in real MySQL 8.0 and 8.4 servers.
- Sign-in through a real Dex server.
- A public GitLab and a public Bitbucket repository were scanned live in CI.

## Not implemented

Cloud IAM and KMS; Redis Cluster; private GitLab and Bitbucket repositories; calls between
repositories; MongoDB and Redis migrations; compatibility, contracts and workload for document and
key-value databases; experiments on other engines; data and workload generation; disk and server failure
injection; more ML models; SAML; object storage; Kubernetes manifests; high availability and
point-in-time recovery; delivery of operational alerts; 14 of the 48 planned databases.

Never run against the real thing: the Claude provider, a GitHub App, a mail provider, a webhook sent
by GitHub, GitLab or Bitbucket, a cloud deployment.

## Limitations

- MySQL copies leave out triggers, routines and events.
- A push that arrives while a scan runs is not scanned separately.
- SSH tunnels and client certificates were not tested with CockroachDB, YugabyteDB, TimescaleDB,
  TiDB or Valkey. The MongoDB SRV test replaces the DNS answer.
- An account created by single sign-on has no password. It needs one (reset link) to turn on
  two-factor authentication here. There is no sign-out at the provider.
- PDF fonts cover Latin, Greek and Cyrillic; other characters appear as codes.

## Security

Two new kinds of public endpoint exist: sign-in callbacks and push webhooks. Both are covered in
[security.md](../security.md), with tests for forged, replayed and mismatched requests. Private keys,
webhook addresses and secrets are envelope-encrypted and never returned. There has been no
independent security review.

## Next

Nothing is planned. [CONTRIBUTING.md](../../CONTRIBUTING.md) lists where someone could start.
