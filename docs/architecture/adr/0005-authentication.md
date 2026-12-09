# ADR 0005: Authentication: built-in server-side sessions

- **Status:** Accepted (Phase 0 approval, 2026-12-09)

## Decision and rationale

Argon2id password hashing; opaque session tokens in an HttpOnly, SameSite=Lax cookie; only SHA-256 hashes of tokens are stored; synchronizer-token CSRF protection (the CSRF token is bound to the session). No JWTs in browser storage. GitHub OAuth sign-in is deferred to Phase 4 together with the GitHub App; OIDC SSO later.

## Where it lives

`backend/app/auth/`.
