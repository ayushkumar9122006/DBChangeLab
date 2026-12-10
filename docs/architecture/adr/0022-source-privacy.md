# ADR 0022: Source privacy: store findings, not code

- **Status:** Accepted (Phase 4, 2026-12-10)

## Decision

- Scan results store **facts and locations**: path, line range, symbol, target name,
  operation, certainty, detector, and a SHA-256 of each SQL statement. File records store
  path, language, size, hash and status. Code is not stored.
- The text of SQL statements is stored only when a repository opts in (**Store SQL text**,
  off by default, `repository.manage` permission). It is clipped to 4 000 characters, and
  passwords (`PASSWORD '…'`, `IDENTIFIED BY '…'`) and URL credentials are redacted. Whether a
  scan stored text is recorded on the scan (`query_text_stored`).
- Files that look like secrets (`.env*`, `*.pem`, `id_rsa*`, credential files, keystores) are
  skipped without being read.
- Links to code point at GitHub at the scanned commit. Viewing the code there requires the
  user's own GitHub access, so DBChangeLab never serves private code itself.
- Scan tables are append-only for the application role (no UPDATE grant), are covered by
  row-level security, and are deleted with their repository.

## Consequences

The UI cannot show code snippets unless text storage is enabled. Hashes still let later
phases tell whether a query changed between commits without storing it.
