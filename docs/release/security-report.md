# Security report (release 0.1.0)

This is a self-assessment by the developers. **There has been no penetration test and no
independent review.** The model is described in [security.md](../security.md).

| Check | Result |
|---|---|
| Authentication, role and tenant sweeps over every operation | passed, automated |
| Cross-organization and cross-project access with real identifiers | none gained (manual) |
| Forced row-level security on every tenant table | passed, automated |
| Python dependencies (`pip-audit`), JavaScript production dependencies (`pnpm audit`) | no known vulnerabilities |
| Container images (Trivy, high and critical with a fix) | none on 2026-12-25; checked in CI |
| Secrets in git (gitleaks) | none; checked in CI and before each commit |
| Static analysis (Bandit, manual) | no high severity; 41 medium, reviewed below |
| Production stack hardening | passed, in the drill |

**Bandit.** All 41 medium findings are SQL built from strings in the connectors. Each inserted
value was traced: constants, placeholder lists, quoted identifiers, or a statement that has
already passed the read-only guard. None takes unchecked input.

## Controls

Argon2id passwords; server-side sessions in HttpOnly cookies; CSRF tokens; role permissions;
row-level security under a restricted database role; envelope-encrypted credentials with key
rotation; read-only database sessions; blocked metadata and link-local addresses; redacted logs;
append-only audit log; rate limits and quotas.

## Residual risks, most important first

1. Two-factor authentication is optional. Without it, a stolen password is enough to sign in.
   Email addresses are not verified.
2. Private network addresses are allowed as database hosts by default, because databases usually
   live there: a user who may test connections can probe the network the server can reach.
   Restrict it with `DBCL_CONNECTION_BLOCKED_NETWORKS`, and limit registration. DNS rebinding is not
   mitigated.
3. The encryption key is a file on the host. Anyone with Docker or root access there can read
   every stored credential.
4. Experiments run in the ordinary worker. They are limited to authorised development and test
   databases and an allow-list of statements, not to a separate sandbox.
5. Elasticsearch, OpenSearch, MongoDB and Redis have no server-enforced read-only session. Give
   DBChangeLab read-only accounts, on every engine.
6. The GitHub App flow has only run against a stand-in for GitHub.
7. Passports carry a hash, not a signature: this shows alteration, not who made them.

Report vulnerabilities as described in [security.md](../security.md#reporting-a-vulnerability).
