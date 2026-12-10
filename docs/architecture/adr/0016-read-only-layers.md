# ADR 0016: Layered read-only protection for connector sessions

- **Status:** Accepted (Phase 2, 2026-12-10)

## Decision

Sessions are read-only (`Adapter.open` refuses other modes until the experiment safety framework
of Phases 10–11 exists). Protection is layered and declared honestly per engine:

| Layer | PostgreSQL | MySQL | SQLite | MongoDB | Redis |
|---|---|---|---|---|---|
| Server-enforced | `default_transaction_read_only` + `BEGIN READ ONLY` | `SET SESSION TRANSACTION READ ONLY` (DML, DDL, temp tables rejected: verified 8.0/8.4) | `mode=ro`, `query_only`, authorizer denying everything but reads (incl. `ATTACH`) | none (account roles only) | none (ACL only) |
| Adapter guard | sqlglot parse; single statement; only queries; no writable CTEs, `INTO`, locking | same, MySQL dialect | same, SQLite dialect | only `find`/`aggregate` without `$out`/`$merge`/server-side JS; command allow-list | command allow-list (no `KEYS`, `SORT`, scripting) |
| Account check | permission probe warns when the account can write | same | file writability | `connectionStatus` privileges | `ACL GETUSER` (when permitted) |

MongoDB and Redis therefore declare `connection.read_only_session` as **partial**, lowered to
unsupported for a connection whose account can write. Conformance tests prove the server-side
layer by bypassing the guard (PostgreSQL, MySQL, SQLite: even a superuser is refused) or, where
no server layer exists, by showing the read-only account is refused.
