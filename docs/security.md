# Security model (as implemented in Phase 4)

This document describes controls that exist in the code today. Planned controls from the Phase 0
architecture (secret encryption for database credentials, connector read-only enforcement,
experiment sandboxing) are listed at the end and are **not** implemented yet.

## Authentication

- Passwords are hashed with Argon2id (`argon2-cffi` defaults), transparently re-hashed when
  parameters change. Minimum length 12, maximum 128; trivially repetitive passwords and passwords
  containing the email's local part (4+ characters) are rejected.
- Login verifies a dummy hash when the user does not exist, so response timing does not reveal
  which emails are registered; the error message is identical in both cases.
- Sessions are opaque random tokens (256 bits) in an `HttpOnly`, `SameSite=Lax`, `Secure`
  (configurable for local HTTP) cookie. Only SHA-256 hashes are stored. Sessions have an
  absolute lifetime and an idle timeout, can be revoked individually (logout) or all at once
  (`/auth/logout-all`), and become invalid when the user is deactivated.
- Login is rate-limited per email (hashed before it is used as a Redis key) and per IP;
  registration per IP.

## CSRF

- Synchronizer token: each session has its own CSRF token whose hash is stored with the session.
  The SPA reads it from the non-HttpOnly `dbcl_csrf` cookie and sends it as `X-CSRF-Token`; the
  server compares the header against the session's hash. A token from another session is
  rejected.
- State-changing API requests with a body must be `application/json`, which cross-site HTML forms
  cannot send without a CORS preflight. This also protects the unauthenticated login and
  registration endpoints.
- The recommended deployment is same-origin (nginx serves the SPA and proxies `/api`), so no CORS
  is enabled by default.

## Authorization

- Roles: owner, admin, maintainer, analyst, viewer. Each maps to an explicit set of permissions
  (`backend/app/auth/permissions.py`); higher roles are strict supersets of lower ones (tested).
- Every organization-scoped endpoint declares the permission it needs. A test fails if any API
  route is neither on the explicit public allow-list nor protected by authentication/permission.
- Non-members get **404** for an organization and everything inside it, so ids cannot be probed.
- Only owners can grant, change or revoke the owner role; the last owner cannot be demoted or
  removed.
- Permission denials are written to the audit log.

## Tenant isolation

1. **Service layer:** every query filters by the organization resolved from the caller's
   membership.
2. **Database layer:** application connections `SET ROLE dbchangelab_app` (no superuser, no
   `BYPASSRLS`, not the table owner). Tenant tables have forced row-level security policies keyed
   on transaction-local settings (`app.current_org_id`, `app.current_user_id`), which are set
   with `set_config(..., true)` and therefore cannot leak to other requests through the pool.
   Tests confirm that without context nothing is visible, that another tenant's rows can be
   neither read nor written even with explicit ids, and that context does not leak between
   transactions.

Not tenant-scoped by design: `users` (global identities) and `user_sessions` (needed before an
organization is known). Access to them goes through the authentication service only.

## Audit log

Append-only: the application role has only `SELECT`/`INSERT` on `audit_events`, and a trigger
rejects `UPDATE`/`DELETE` even for the owner. Events record actor, action, outcome, resource,
IP, user agent and request id; `details` are passed through the redactor. Failed logins are
recorded with a hash of the email, not the email itself.

## Secret redaction and logging

Structured JSON logs pass through a redaction processor that removes passwords in connection
URLs, `password=`/`token=`-style pairs, bearer tokens, AWS access key ids, GitHub tokens and
PEM private keys, and masks values of sensitive-looking keys. Validation errors never echo
submitted values. Unhandled exceptions return a generic error with a request id; details go to
the log (redacted).

## HTTP hardening

API responses carry `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`,
`Cross-Origin-Opener-Policy`, a restrictive `Content-Security-Policy` and `Cache-Control:
no-store`. nginx serves the SPA with a CSP limited to `'self'`. Interactive API docs are disabled
in production. Containers run as non-root users; host ports bind to `127.0.0.1`.

## Supply chain

CI runs `pip-audit` on locked Python dependencies, `pnpm audit` on production JavaScript
dependencies, and gitleaks secret scanning over the git history.

## External database connections (Phase 2)

- **Credentials:** envelope encryption (ADR 0014). Secrets are write-only in the API, never
  logged, never in audit details (only field names), never in test results or error messages
  (adapter errors are redacted against the known secret values). Changing a connection's
  target settings requires re-entering every stored secret in the same request, so stored
  credentials can never be redirected to another host.
- **Read-only sessions:** layered server-side and client-side protection (ADR 0016); write
  modes do not exist yet.
- **SSRF:** before connecting, the host is resolved and refused if any address falls in
  `DBCL_CONNECTION_BLOCKED_NETWORKS` (default: link-local incl. cloud metadata `169.254.0.0/16`,
  `fe80::/10`, AWS IPv6 metadata, `0.0.0.0/8`). Private ranges stay allowed because internal
  databases are the normal case; operators can block more. Known limitation: the driver resolves
  the name again, so DNS rebinding between the check and the connection is not prevented.
- **DuckDB:** uses the same allowed directories. The file is opened read-only, file and network
  access from SQL (`COPY`, `ATTACH`, `read_csv`, extensions) is switched off and the engine
  configuration is locked. Opening a file runs DuckDB's parser on it inside DBChangeLab, so only
  allow directories whose contents you trust.
- **MariaDB and CockroachDB:** read-only session enforced by the server, plus the statement guard.
  CockroachDB lets every user create objects in `public` until `CREATE` is revoked; the
  permission probe reports this.
- **ClickHouse:** every statement runs with `readonly=1`, which also refuses table functions
  that reach files or other servers. Privileges granted through roles are not expanded.
- **Neo4j:** sessions use the READ access mode, which the server enforces even for
  administrators. The adapter also refuses `LOAD CSV` and procedures, which could reach other
  systems. Community accounts can always write outside DBChangeLab.
- **Cassandra and ScyllaDB:** no read-only mode exists. Only a single `SELECT` is accepted; use a
  role that holds `SELECT` only. Other nodes the server advertises are never contacted.
- **Elasticsearch and OpenSearch:** no read-only mode exists. Only search and count are exposed,
  server-side scripts are refused and index names cannot alter the request path. Use a read-only
  account; OpenSearch role permissions are not expanded by the probe.
- **SQLite:** disabled unless `DBCL_SQLITE_ALLOWED_DIRS` is set; paths are resolved (symlinks
  included) and must stay inside an allowed directory; `ATTACH` and extension loading are denied.
- **Authorization:** viewers read connections; analysts can also test; maintainers manage
  non-production connections; only admins/owners can create, change or delete production ones.
  Connection tests are rate limited per organization and per user.
- **Resource limits:** bounded thread pool, overall test deadline, driver connect and operation
  timeouts, row limits on reads.
- **TLS:** verify-full / verify_identity are the defaults; weaker modes are labelled in the form
  and an unencrypted connection lowers the effective `connection.tls` capability.

## Schema discovery and snapshots (Phase 3)

- **Read-only:** discovery runs in the same read-only sessions as connection tests (ADR 0016);
  PostgreSQL reads the catalog in a `REPEATABLE READ READ ONLY` transaction; SQLite keeps its
  authorizer except for the brief transaction bracket. No adapter issues DDL or DML.
- **No data in snapshots:** metadata only. MongoDB structure sampling and Redis key sampling
  keep paths, types, counts and generalised key patterns; sampled values are never stored, and
  segments that look like data (ids, emails, hashes) become `*`. Conformance tests assert that
  a seeded secret value never appears in a snapshot.
- **Bounded:** sample sizes are capped (1 000 documents, 20 000 keys), object counts are capped
  (`max_objects`), discovery has a deadline and is cancellable, and requests are rate limited
  per organization.
- **Secrets:** the worker decrypts credentials only for the duration of the run; adapter error
  messages are redacted against the connection's secret values before they are stored in a
  job; job params hold discovery options only. Tests assert the password appears in no job,
  snapshot, object or audit row.
- **Authorization and tenancy:** capturing needs `schema.snapshot` (analyst and above),
  deleting needs `schema.delete` (maintainer and above), reading needs `connection.read`.
  `background_jobs`, `schema_snapshots` and `schema_objects` have forced row-level security and
  same-organization triggers. Capture, cancellation and deletion are audited.
- **Source text:** view and routine bodies are stored (clipped to 100 000 characters) because
  they are part of the schema. They can contain literals written by the database's developers;
  access follows the connection's read permission. Disable with `include_source=false`.

## Source analysis and GitHub (Phase 4)

- **Least privilege:** private repositories are read through a GitHub App with only
  `contents: read` and `metadata: read`. Each scan's installation token is narrowed to the one
  repository and those permissions, kept in memory only, and not forwarded to the archive host.
  The App's private key and client secret are environment settings, never stored in the
  database, logged or returned. See ADR 0021.
- **Installation linking:** the install flow's `state` is HMAC-signed and bound to the
  organization, the user and a 15-minute expiry. Linking also requires the user's own GitHub
  authorization to see the installation, so an installation id alone cannot be claimed. The
  user token is discarded immediately after that check.
- **No code at rest:** scans store paths, line ranges, symbols, names and SHA-256 hashes. SQL
  text is stored only for repositories that opt in, clipped and with credentials redacted.
  Secret-looking files are skipped unread. See ADR 0022.
- **Untrusted archives:** a repository archive is untrusted input. Extraction rejects links,
  devices, absolute paths and `..`; limits apply to compressed size (enforced while streaming),
  extracted size, entry count, file size and scan time. Files are written 0600 in a 0700
  temporary directory, which is always deleted. Code is parsed, never executed or imported.
- **No database access:** an import-linter contract forbids source analysis from importing
  database connectors.
- **Authorization and tenancy:** reading results needs `source.read` (viewer and above),
  scanning `source.scan` (analyst and above), managing repositories `repository.manage`
  (maintainer and above), managing GitHub installations `github.manage` (admin and above).
  All six source tables have forced row-level security and same-organization triggers. Scan
  tables are append-only for the application role. Linking, unlinking, repository changes and
  scans are audited.
- **Public repositories** are fetched anonymously: no credentials are involved.

## Dependency graphs (Phase 5)

- **No new data leaves the platform:** graphs are built from stored scans and snapshots only.
  No database or repository is contacted during a build. Evidence keeps the same rules as scan
  findings: paths, lines and hashes, never code; code links go to GitHub, where the user's own
  access applies ([ADR 0022](architecture/adr/0022-source-privacy.md)).
- **Authorization and tenancy:** reading graphs needs `graph.read` (viewer and above), building
  one `graph.build` (analyst and above). Manual builds are rate-limited per project and
  audited (`graph.build.request`). The four graph tables and `source_calls` have forced
  row-level security and same-organization triggers; the application role can insert and
  delete graphs but never update them. The in-process cache of loaded graphs is keyed by
  organization and graph id, and is consulted only after the request's organization and project
  are authorized.
- **Bounded work:** builds run in the worker with a deadline; API responses are capped (node
  pages ≤100, neighbourhoods ≤300, traversal items ≤1000, queries ≤500, evidence ≤50 per edge).

## Change analysis (Phase 6)

- **Nothing is executed:** migrations are parsed, never run or imported, and no database or
  repository is contacted during an analysis.
- **No SQL text or literal values are stored:** proposed SQL is reduced to its SHA-256 and
  operations (object names, types, flags).
- **Authorization and tenancy:** `change.read` (viewer and above), `change.analyze` (analyst
  and above); audited as `change.analyzed` and rate-limited per project. `change_analyses` has
  forced row-level security and a same-project trigger; the application role cannot update it.
- **Bounded input:** proposed SQL is capped at 200 000 characters.

## Compatibility reports (Phase 7)

- Built only from stored scans and snapshots; same permissions, rate limit and no-SQL-text rule
  as change analysis; audited as `compatibility.analyzed`.
- Both report tables have forced row-level security and same-project triggers, and are never
  updated. A trigger deletes a report when any scan it used is deleted.
- At most 10 repositories and 20 000 code uses per scan.

## Data contracts (Phase 8)

- No free-form SQL: statements are generated from typed rules and run in read-only sessions.
- Samples are redacted in the connector before they leave it; samples can be switched off per
  run. Numbers, dates and UUIDs are kept and can still be personal data.
- Rule values are stored as the user wrote them; do not put secrets in a rule.
- Database error messages have quoted text removed.
- Production connections need an administrator; runs are rate limited and audited.
- Contract tables have forced row-level security and same-organization insert triggers;
  versions and runs cannot be updated by the application role.

## Workload intelligence (Phase 9)

- Statement text is normalised in the connector: literals, parameters and comments are removed
  before it leaves. Object names are kept and can be sensitive.
- Statistics are read with adapter-owned queries. `pg_read_all_stats` also lets the account see
  other roles' activity; grant it deliberately.
- Explain accepts one `SELECT`, never `ANALYZE`, in a read-only session. PostgreSQL may evaluate
  immutable functions while planning. The statement and plan are not stored or logged.
- Production connections need an administrator; captures and plans are rate limited and audited.
- Captures have forced row-level security and a same-project insert trigger, and are not updated.

## Experiments (Phase 10)

- The only write path. See [experiments.md](experiments.md#safety-rules) for the rules.
- The account checks and PostgreSQL's privileges are the main protection; the statement
  allow-list is a second layer. Triggers and functions already in the database run inside the
  copy with the rights they have there, including `SECURITY DEFINER` functions.
- The copy holds all of the source's data while the experiment runs, on the same server.
- The change and queries are stored with the experiment and shown to readers of the project;
  do not put secrets or personal data in them. Errors from the database may quote values.
- Authorisation and every run are audited. Experiments have forced row-level security and a
  same-project insert trigger.

## Deployment risk (Phase 12)

- Reads stored evidence only. Assessments need `change.analyze`, reading needs `change.read`,
  and each is audited. Forced row-level security; a trigger checks project and analysis.
- Change analyses of SQL text now keep one hash per statement, not the text.
- A verdict is advice. Nothing is enforced on any database or pipeline.

## Post-deployment verification (Phase 13)

- Reads stored captures only; no rollback and no writes to any database.
- Approving and checking need `verification.manage` (maintainer and above) and are audited;
  overriding a blocked assessment is recorded. Forced row-level security; a trigger checks
  project and assessment.
- Reports contain query texts with literals removed, and object names.
- Approval is a record, not an enforcement: nothing stops an unapproved deployment.

## Change passports (Phase 14)

- Creation and every export are audited; creation is rate-limited. Forced row-level security;
  the application role has no UPDATE on stored passports.
- The connection's secrets and password patterns are redacted before sealing; sampled rows are
  never included. Secrets of another kind typed into SQL may remain.
- HTML export escapes all content, has no scripts and is served as a download.
- The hash is not a signature.

## Assistant (Phase 15)

- Nothing is sent to a provider without a server key and an organization's opt-in; both changes
  and every question are audited. The question and answer are not stored.
- Evidence is redacted like a passport and excludes people's names. Object names, statements
  and normalised queries are sent.
- Evidence may contain text written to steer a model. The model has no tools, its output is
  shown as plain text, and citations are checked; a wrong sentence is still possible.
- The key is server configuration, never returned by the API.

## Account security

- Two-factor authentication with an authenticator app (TOTP, RFC 6238). The secret is encrypted
  with the key-encryption key, a code works once, and guesses are limited to 20 an hour per user.
  Ten recovery codes, stored as hashes. Turning it off needs the password and a code.
- Password reset links work once and expire. Only a hash is stored, the token travels in the URL
  fragment, the answer does not reveal whether the account exists, and every session is signed
  out. A reset does not turn off two-factor authentication.
- Email confirmation: the link works once, for 48 hours, only for the newest request and only while
  signed in to the account it was sent for, so the owner of a mailbox cannot be tricked into
  confirming an account that someone else opened with their address. Only a hash of the token is
  stored. With `DBCL_EMAIL_VERIFICATION_REQUIRED` an unconfirmed account can only see and confirm
  itself; the server refuses everything else. Accounts from before this feature start unconfirmed.
  Operators can vouch with `python -m app.admin verify-email`; accounts they create are confirmed.
- Invitations: the link holds a random secret of which only a hash is stored. It works once, for
  the invited address only, and expires. Without a mail server the link is shown once to the
  person who invites. Only owners can invite owners; creating, accepting and revoking are audited.
- An organization can require two-factor authentication. Members without it get no access to its
  data (`403 mfa_setup_required`) until they set it up. Whoever turns this on must use it.
- Users can see and end their own sessions. Changing the password ends the others.
- For someone locked out: `python -m app.admin reset-link` and `disable-mfa`.

## Production hardening (Phase 17)

See [deployment.md](deployment.md). The production stack terminates TLS with HSTS, publishes
only the web ports, runs application containers as non-root with a read-only filesystem and no
capabilities, keeps secrets in files, and closes registration. The web server overwrites
`X-Forwarded-For`, so a client cannot choose the address used for rate limits. `/metrics` needs
a token and is not proxied. CI scans the built images and fails on a fixable high or critical
vulnerability.

## Single sign-on, webhooks, tunnels and signatures

- **Single sign-on** uses the authorization code flow with PKCE, a state and a nonce bound to the
  browser by a signed cookie. ID tokens are checked for signature (asymmetric algorithms only),
  issuer, audience, expiry and nonce. People are recognised by the provider's identifier. An
  existing account is linked only when the provider **and** DBChangeLab have both confirmed the
  address. Two-factor authentication of the account is still asked for.
- **Push webhooks** are public endpoints. A wrong secret, repository or organization all answer
  404. A push only queues a scan of the configured branch; nothing in its body is trusted.
- **Alert webhooks** must be public `https://` addresses. The address is resolved once, checked and
  pinned, redirects are not followed, and the stored address is encrypted and never shown again.
- **SSH tunnels** refuse a server whose host key differs from the one entered. Both the SSH
  server and the database behind it are checked against the address rules.
- **Passport signatures** show that this installation made the document. They are only as good as
  the protection of the key file and of the way the public key was obtained.

## Known gaps (after round ten)

- Two-factor authentication can be required per organization, not for a whole installation.
  No account lockout beyond rate limiting. An account created through single sign-on has no
  password, and turning on two-factor authentication here needs one (use the reset link).
- Rate limits are fixed-window per process configuration; no global abuse detection.
- Registration is open unless closed by configuration. Invited people can still register then,
  unless `DBCL_INVITATION_REGISTRATION_ENABLED` is off.
- No cloud KMS provider: the key-encryption key is a file on the host.
- The production stack trusts its internal network: PostgreSQL and Redis there use passwords
  without TLS, and containers reach them over a network with no route outside the host.
- Secret files on the host are readable by anyone who can run Docker.
- No penetration test or external review has been done.
- DNS rebinding is not mitigated by the host policy (see above).
- [Failure rehearsals](failure-rehearsal.md) use the same write path and rules. The only
  server-level action is terminating the rehearsal's own session on its copy.
- The GitHub App flow is tested against a protocol-level fake of GitHub (JWT, token scoping,
  OAuth, redirects); it has not been exercised against a real registered App.

## Reporting a vulnerability

Please do not open a public issue. Contact the maintainer privately through GitHub's security
advisory feature on this repository.
