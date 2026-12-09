# Security model (as implemented in Phase 1)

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

## Known gaps (Phase 1)

- No multi-factor authentication, password reset, email verification or account lockout beyond
  rate limiting.
- No session listing UI (sessions can be revoked all at once).
- Rate limits are fixed-window per process configuration; no global abuse detection.
- Registration is open; there is no invitation-only mode yet.
- Planned for later phases: envelope encryption of external database credentials (Phase 2),
  connector read-only enforcement (Phase 2), environment classes and production safety guards
  for experiments (Phases 10–11), GitHub App least-privilege integration (Phase 4).

## Reporting a vulnerability

Please do not open a public issue. Contact the maintainer privately through GitHub's security
advisory feature on this repository.
