# Configuration reference

All backend settings are environment variables prefixed with `DBCL_` (defined in
`backend/app/core/config.py`). Any setting can instead be read from a file by setting
`DBCL_<NAME>_FILE=/path/to/file`, which suits Docker and Kubernetes secrets. If both `DBCL_<NAME>` and `DBCL_<NAME>_FILE` are set, the
direct variable wins.

## Backend

| Variable | Default | Description |
|---|---|---|
| `DBCL_ENVIRONMENT` | `development` | `development`, `test`, `staging` or `production`. `production` disables the interactive API docs and refuses unsafe settings (see below). |
| `DBCL_SERVICE_NAME` | `dbchangelab-api` | Used in logs, traces and the PostgreSQL `application_name`. |
| `DBCL_LOG_LEVEL` | `INFO` | Python log level. |
| `DBCL_LOG_JSON` | `true` | JSON log lines (set `false` for human-readable development output). |
| `DBCL_DATABASE_URL` | `postgresql+asyncpg://dbchangelab:dbchangelab@localhost:5432/dbchangelab` | **Secret.** Internal metadata database (SQLAlchemy URL, asyncpg driver). The user must own the schema (it runs migrations) and be allowed to `SET ROLE` to the application role. |
| `DBCL_DATABASE_APP_ROLE` | `dbchangelab_app` | Role every application connection assumes so row-level security applies. Created by migration `0002`. Required in production. |
| `DBCL_DATABASE_POOL_SIZE` | `10` | Connection pool size per API worker process. |
| `DBCL_DATABASE_MAX_OVERFLOW` | `10` | Extra connections allowed above the pool size. |
| `DBCL_DATABASE_STATEMENT_TIMEOUT_MS` | `15000` | Server-side statement timeout for API connections. |
| `DBCL_REDIS_URL` | `redis://localhost:6379/0` | **Secret.** Redis for rate limiting and (by default) the Celery broker. |
| `DBCL_CELERY_BROKER_URL` | unset | **Secret.** Separate broker URL; defaults to `DBCL_REDIS_URL`. |
| `DBCL_SESSION_TTL_HOURS` | `168` | Absolute session lifetime. |
| `DBCL_SESSION_IDLE_TIMEOUT_HOURS` | `24` | Sessions unused for this long are rejected. |
| `DBCL_COOKIE_SECURE` | `true` | Send cookies only over HTTPS. Must be `true` in production; `false` only for plain-HTTP local development. |
| `DBCL_COOKIE_DOMAIN` | unset | Cookie domain, if the app is served across subdomains. |
| `DBCL_SESSION_COOKIE_NAME` / `DBCL_CSRF_COOKIE_NAME` / `DBCL_CSRF_HEADER_NAME` | `dbcl_session` / `dbcl_csrf` / `X-CSRF-Token` | Cookie and header names. |
| `DBCL_CORS_ALLOWED_ORIGINS` | `[]` | JSON list of origins. Leave empty for the recommended same-origin deployment. |
| `DBCL_RATE_LIMIT_BACKEND` | `redis` | `redis` or `memory` (tests only; refused in production). |
| `DBCL_LOGIN_RATE_LIMIT_PER_MINUTE` | `10` | Login attempts per email per minute (per IP: 3×). |
| `DBCL_REGISTER_RATE_LIMIT_PER_HOUR` | `20` | Registrations per IP per hour. |
| `DBCL_OTEL_EXPORTER_OTLP_ENDPOINT` | unset | OTLP/HTTP collector base URL (e.g. `http://otel-collector:4318`). Tracing is off when unset. |

Container-only variables (backend image):

| Variable | Default | Description |
|---|---|---|
| `DBCL_API_WORKERS` | `2` | uvicorn worker processes per API container. |
| `DBCL_FORWARDED_ALLOW_IPS` | `*` | Addresses trusted to send `X-Forwarded-*` headers. Restrict to the reverse proxy's addresses when the API is reachable by anything else. |

### External database connections and secret storage

| Variable | Default | Description |
|---|---|---|
| `DBCL_SECRETS_KEK` | unset | Key-encryption key (base64 of 32 random bytes) for stored credentials. Unset: secrets cannot be stored (503). The compose file supplies a well-known **development** key that production refuses. |
| `DBCL_SECRETS_KEK_ID` | `local-1` | Identifier recorded with each wrapped data key. Change it when rotating. |
| `DBCL_SECRETS_PREVIOUS_KEKS` | unset | Retired keys still needed to unwrap existing data keys: `id:base64,id:base64`. |
| `DBCL_CONNECTION_BLOCKED_NETWORKS` | link-local, metadata, `0.0.0.0/8` | JSON list of CIDR ranges connections may never reach. |
| `DBCL_SQLITE_ALLOWED_DIRS` | `[]` | JSON list of directories SQLite and DuckDB connections may read. Empty disables both. |
| `DBCL_CONNECTION_TEST_TIMEOUT_S` | `60` | Overall deadline for one connection test. |
| `DBCL_CONNECTION_OPERATION_TIMEOUT_S` | `30` | Upper bound for any adapter operation timeout. |
| `DBCL_CONNECTION_TEST_CONCURRENCY` | `8` | Concurrent outbound connection tests per API process. |
| `DBCL_CONNECTION_TEST_RATE_PER_MINUTE` | `30` | Tests per minute, per organization and per user. |

### Background jobs and schema snapshots

| Variable | Default | Description |
|---|---|---|
| `DBCL_SNAPSHOT_TIMEOUT_S` | `900` | Deadline for one discovery run. The Celery soft/hard time limits are this plus 120/180 s. |
| `DBCL_SNAPSHOT_MAX_ATTEMPTS` | `3` | Attempts for a snapshot job whose failure is retryable (connection failure, timeout). |
| `DBCL_SNAPSHOT_RETRY_BASE_S` | `15` | Backoff base: attempt *n* is retried after base × 2^(n−1) seconds. |
| `DBCL_SNAPSHOT_RATE_PER_HOUR` | `60` | Snapshot requests per organization per hour. |
| `DBCL_JOB_HEARTBEAT_INTERVAL_S` | `2.0` | How often a running job saves progress and checks for cancellation. |
| `DBCL_JOB_STALE_AFTER_S` | `120` | A running job without a heartbeat for this long may be taken over by another worker. |

### GitHub and source analysis

Public repositories need no settings. Private repositories need a GitHub App: register one with
the repository permissions **Contents: read** and **Metadata: read** (nothing else), set its
**Setup URL** to `https://<your-host>/github/setup`, tick **Request user authorization (OAuth)
during installation**, and set the five `DBCL_GITHUB_APP_*` values. See
[ADR 0021](architecture/adr/0021-github-access.md).

| Variable | Default | Description |
|---|---|---|
| `DBCL_GITHUB_API_URL` | `https://api.github.com` | REST API base (GitHub Enterprise Server: `https://<host>/api/v3`). |
| `DBCL_GITHUB_WEB_URL` | `https://github.com` | Web base for installation, OAuth and code links. |
| `DBCL_GITHUB_PUBLIC_TOKEN` | — | Token for reading public repositories (60 anonymous requests an hour otherwise). Give it no private access. |
| `DBCL_GITHUB_APP_ID` | — | GitHub App id. |
| `DBCL_GITHUB_APP_SLUG` | — | App URL name, used for the installation link. |
| `DBCL_GITHUB_APP_PRIVATE_KEY` | — | App private key (PEM). Secret: provide through the environment or a secret store. |
| `DBCL_GITHUB_APP_CLIENT_ID` | — | App OAuth client id (verifies who installed the app). |
| `DBCL_GITHUB_APP_CLIENT_SECRET` | — | App OAuth client secret. Also keys the HMAC of installation `state`. Secret. |
| `DBCL_GITHUB_REQUEST_TIMEOUT_S` | `30` | Timeout of each GitHub request. |
| `DBCL_SOURCE_SCAN_TIMEOUT_S` | `900` | Deadline for one scan (download, extraction, analysis). |
| `DBCL_SOURCE_SCAN_MAX_ATTEMPTS` | `3` | Attempts for a scan whose failure is retryable (GitHub outage, rate limit). |
| `DBCL_SOURCE_SCAN_RETRY_BASE_S` | `30` | Backoff base: attempt *n* is retried after base × 2^(n−1) seconds. |
| `DBCL_SOURCE_SCAN_MAX_RETRY_DELAY_S` | `3900` | Longest wait before a retry; a rate-limited scan waits for GitHub's reset time up to this. |
| `DBCL_SOURCE_SCAN_RATE_PER_HOUR` | `30` | Scan requests per organization per hour. |
| `DBCL_SOURCE_ARCHIVE_MAX_BYTES` | `200000000` | Largest compressed repository archive accepted. |
| `DBCL_SOURCE_EXTRACT_MAX_BYTES` | `1000000000` | Largest total extracted size. |
| `DBCL_SOURCE_EXTRACT_MAX_FILES` | `200000` | Most entries extracted from an archive. |
| `DBCL_SOURCE_MAX_FILES` | `20000` | Most source files analysed in one scan (the scan is marked incomplete beyond it). |
| `DBCL_SOURCE_MAX_FILE_BYTES` | `1000000` | Larger files are counted but not analysed (`skipped_large`). |
| `DBCL_SOURCE_WORK_DIR` | system temp | Where checkouts are extracted (each in its own 0700 directory, deleted after the scan). |

Behind a TLS-intercepting egress proxy, give the API and worker containers the proxy's CA
(`SSL_CERT_FILE`) so they can reach GitHub.

### Dependency graphs

| Variable | Default | Meaning |
|---|---|---|
| `DBCL_GRAPH_AUTO_BUILD` | `true` | Queue a graph build for the project after every successful scan or snapshot. |
| `DBCL_GRAPH_KEEP_VERSIONS` | unset | Keep this many graphs per project, plus older ones a change analysis was made from. Unset: keep all. |
| `DBCL_GRAPH_BUILD_TIMEOUT_S` | `600` | Deadline for one build (loading inputs, building, storing). |
| `DBCL_GRAPH_BUILD_MAX_ATTEMPTS` | `2` | Attempts for a build whose failure is retryable. |
| `DBCL_GRAPH_BUILD_RATE_PER_HOUR` | `60` | Manual build requests per project per hour (automatic builds are not counted). |

### Change analysis

| Variable | Default | Meaning |
|---|---|---|
| `DBCL_CHANGE_ANALYSIS_RATE_PER_HOUR` | `120` | Change analyses per project per hour. |
| `DBCL_EXPERIMENT_TIMEOUT_S` | `600` | Time limit of one experiment. |
| `DBCL_EXPERIMENT_RATE_PER_HOUR` | `20` | Experiments per organization per hour. |
| `DBCL_EXPERIMENT_MAX_CONCURRENT` | `2` | Experiments running at once per organization. |
| `DBCL_EXPERIMENT_MAX_SOURCE_MB` | `2048` | Largest database that is copied. |
| `DBCL_WORKLOAD_RATE_PER_HOUR` | `60` | Captures, and separately plans, per organization per hour. |
| `DBCL_CONTRACT_RUN_TIMEOUT_S` | `600` | Time limit of a data-contract run. |
| `DBCL_CONTRACT_RUN_RATE_PER_HOUR` | `60` | Data-contract runs per organization per hour. |

### Email

Needed for password resets, invitations and address confirmation by email. Without it,
`python -m app.admin reset-link` prints a link to hand over and `verify-email` confirms an address. All of host, sender and public URL must be set.

| Variable | Default | Description |
|---|---|---|
| `DBCL_SMTP_HOST`, `DBCL_SMTP_PORT` | unset, `587` | Mail server. |
| `DBCL_SMTP_SECURITY` | `starttls` | `starttls`, `tls` or `none` (local relays only). |
| `DBCL_SMTP_USERNAME`, `DBCL_SMTP_PASSWORD` | unset | |
| `DBCL_MAIL_FROM` | unset | Sender address. |
| `DBCL_PUBLIC_URL` | unset | Address users open; used in links. |
| `DBCL_PASSWORD_RESET_TTL_MINUTES` | `30` | |
| `DBCL_EMAIL_VERIFICATION_TTL_HOURS` | `48` | How long a confirmation link works. |
| `DBCL_EMAIL_VERIFICATION_REQUIRED` | `false` | Accounts can only confirm their address until they have. The server does not start with it unless email is set up. Existing accounts are affected too. |

### Single sign-on

One OpenID Connect provider for the installation (authorization code flow with PKCE). Register
`<DBCL_PUBLIC_URL>/api/v1/auth/oidc/callback` as the redirect address. The issuer, client id,
client secret and public URL must all be set. The provider must send a verified email address
on the first sign-in.

| Variable | Default | Description |
|---|---|---|
| `DBCL_OIDC_ISSUER` | unset | Exactly as the provider publishes it. |
| `DBCL_OIDC_CLIENT_ID`, `DBCL_OIDC_CLIENT_SECRET` | unset | In the production stack the secret goes in `secrets/oidc_client_secret`. |
| `DBCL_OIDC_LABEL` | `single sign-on` | Name on the button. |
| `DBCL_OIDC_ALLOWED_DOMAINS` | `[]` | JSON list. People of these email domains only; they get an account even while sign-up is closed. Empty: any domain, and new accounts only while sign-up is open. |

### Drift alerts and passport signing

| Variable | Default | Description |
|---|---|---|
| `DBCL_ALERT_WEBHOOK_ALLOW_PRIVATE` | `false` | Let alert webhooks use `http://` and private addresses. Anyone who may take snapshots can then make the server call them. |
| `DBCL_ALERT_RETRY_BASE_S` | `2` | Wait before the first retry of a webhook. |
| `DBCL_PASSPORT_SIGNING_KEY` | unset | Ed25519 private key: 32 random bytes, base64 (`openssl rand -base64 32`). Signs new passports. |

### Operations and quotas

| Variable | Default | Description |
|---|---|---|
| `DBCL_REGISTRATION_ENABLED` | `true` (production compose: `false`) | Self-service sign-up. When closed, use `python -m app.admin create-user`. |
| `DBCL_INVITATION_TTL_DAYS` | `7` | How long an invitation link works. |
| `DBCL_INVITATION_REGISTRATION_ENABLED` | `true` | People with an invitation may register while sign-up is closed. |
| `DBCL_METRICS_TOKEN` | unset | Bearer token for `GET /metrics`. Unset: the endpoint answers 404. |
| `DBCL_QUOTA_ORGANIZATIONS_PER_USER` | `10` | Organizations one user may create. |
| `DBCL_QUOTA_PROJECTS_PER_ORG` | `100` | |
| `DBCL_QUOTA_CONNECTIONS_PER_ORG` | `100` | |
| `DBCL_QUOTA_REPOSITORIES_PER_ORG` | `100` | |
| `DBCL_QUOTA_ACTIVE_JOBS_PER_ORG` | `20` | Jobs queued or running at once. |

A refused request is HTTP 409 with code `quota_exceeded`.

### Production guards

With `DBCL_ENVIRONMENT=production` the backend refuses to start if `DBCL_COOKIE_SECURE=false`,
`DBCL_DATABASE_APP_ROLE` is empty, `DBCL_RATE_LIMIT_BACKEND=memory`, or `DBCL_SECRETS_KEK` is
the development key.

It also refuses a missing `DBCL_SECRETS_KEK` and the database passwords shipped in this
repository. See [deployment.md](deployment.md).

## Tests

`DBCL_LIVE_GITHUB=1` enables the live test that scans a real public repository
(`DBCL_LIVE_GITHUB_REPO`, default this repository; `DBCL_LIVE_GITHUB_REF`, default its default
branch). The smoke test scans one with `SMOKE_GITHUB_REPO` / `SMOKE_GITHUB_REF`.

| Variable | Default | Description |
|---|---|---|
| `DBCL_TEST_DATABASE_URL` | `postgresql+asyncpg://dbchangelab:dbchangelab@localhost:5432/dbchangelab_test` | Database **dropped and recreated** by the test suite. Its name must end in `_test`. |
| `DBCL_TEST_REDIS_URL` | `redis://localhost:6379/15` | Redis database used (and flushed) by Redis integration tests. |
| `DBCL_TEST_MARIADB_URL` | unset | MariaDB server for the same tests, for example `mysql://root:root@127.0.0.1:3307/rules`. Unset: those cases are skipped. |
| `DBCL_TEST_MYSQL_URL` | unset | MySQL server for the migration rule tests, for example `mysql://root:root@127.0.0.1:3306/rules`. Unset: those cases are skipped. |

## Docker Compose (`.env`)

| Variable | Default | Description |
|---|---|---|
| `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` | `dbchangelab` | Internal PostgreSQL credentials. Change the password for anything but local use. |
| `WEB_PORT` / `API_PORT` / `POSTGRES_PORT` / `REDIS_PORT` | `8080` / `8000` / `5432` / `6379` | Host ports, bound to `127.0.0.1` only. |

## Connector conformance suite

| Variable | Default | Description |
|---|---|---|
| `DBCL_CONFORMANCE_TARGETS` | all | Comma-separated target prefixes, e.g. `postgresql-16,redis`. |
| `DBCL_CONFORMANCE_REQUIRE_ALL` | unset | `1` fails (instead of skipping) when a target is unreachable. CI sets it. |
| `DBCL_CONFORMANCE_HOST` | `localhost` | Host of the conformance containers. |
| `DBCL_CONFORMANCE_EVIDENCE` | `connectors/build/conformance/evidence.json` | Evidence output file. |

## Frontend (development server)

| Variable | Default | Description |
|---|---|---|
| `DBCL_API_PROXY_TARGET` | `http://localhost:8000` | Backend the Vite dev server proxies `/api` to. |
