# Phase 2 report — Universal adapter foundation

- **Date:** 2026-12-10
- **Status:** Complete, awaiting review. Phase 3 has not been started.

## 1. What was implemented

| Area | Delivered |
|---|---|
| Connector SDK (`connectors/`, separate uv workspace package) | `Adapter` / `Session` interfaces, entry-point discovery (`dbchangelab.adapters`), registry with validation (id match, full capability-catalogue coverage, secret fields marked write-only), typed errors, secret redaction, private temp files (0600) for TLS material |
| Capability model | Catalogue of capability keys grouped by family. Three layers: **declared** (adapter), **proven** (conformance evidence in `data/verified.json`), **effective** (`Session.probe_capabilities`, which can only lower). Planned features (later phases) are in the catalogue but the registry refuses any adapter that declares them supported |
| Connection configuration schemas | Pydantic models per adapter, exported as JSON Schema; secret fields `writeOnly`; host validator (rejects URLs), port, PEM fields |
| Database family abstractions | `relational` (SQL session with guard, row cap 10 000, result typing), `document`, `key_value` |
| Real connectors | **PostgreSQL**, **MySQL**, **SQLite**, **MongoDB**, **Redis** — read-only by default; `Adapter.open` refuses non-read-only sessions |
| Read-only enforcement (ADR 0016) | PostgreSQL: `default_transaction_read_only` + read-only connection. MySQL: `SET SESSION TRANSACTION READ ONLY` (verified to reject DML, DDL and temp tables). SQLite: `mode=ro` + `query_only` + authorizer allowlist. MongoDB / Redis: command allowlists + account permission probing (reported as *partial*, honestly). SQL statements additionally pass a sqlglot guard |
| Network & filesystem policy | Blocked networks (link-local / cloud metadata, `0.0.0.0/8`), SQLite allowed directories with symlink resolution; SQLite disabled unless directories are configured |
| Secret management (ADR 0014) | Envelope encryption: KEK from environment (`DBCL_SECRETS_KEK`, rotation via previous keys), per-organisation DEK stored wrapped, AES-256-GCM per secret with context-bound AAD. Production refuses the development KEK. Secrets never returned by the API, never logged, never in audit details |
| Connection manager (backend) | Tables `database_connections`, `connection_secrets`, `org_data_keys` (migration 0003, RLS, same-org trigger, minimal grants). CRUD, test saved connection, test unsaved connection, adapter catalogue endpoint. Tests run in a bounded thread pool with a deadline, outside the request transaction (ADR 0015). Rate limited, audited, RBAC (`connection.read/test/manage/manage_production`) |
| Conformance framework | Shared pytest suite run against every target (`@proves` marker → evidence), engine-trait tests, report script generating `verified.json` and `docs/database-support-matrix.md`. Compose file with 13 real instances, TLS-enabled with generated test CA |
| Frontend | Database Connections list, schema-driven create/edit form (secret fields write-only, grouped), connection detail with test results (server version, effective capabilities, permissions, warnings) |
| CI | New `connectors` job (lint, types, unit tests on 3.12/3.13) and `conformance` job (real containers, `REQUIRE_ALL=1`, uploads evidence). Smoke test saves and tests a real connection |
| Docs | ADRs 0013–0016, adapter development guide, connectors README, generated support matrix, security/configuration/testing/status updates |

## 2. Important files

- `connectors/src/dbchangelab_connectors/sdk/` — adapter interface, capabilities, registry, policy, redaction, SQL guard
- `connectors/src/dbchangelab_connectors/{relational,document,key_value}/` — the five adapters
- `connectors/tests/conformance/` — conformance suite and targets; `connectors/tests/containers/` — real instances
- `connectors/scripts/conformance_report.py` — evidence → `verified.json` + support matrix
- `backend/app/vault/` — envelope encryption
- `backend/app/connections/` — connection manager, runtime, API
- `backend/alembic/versions/0003_database_connections.py`
- `frontend/src/features/connections/`

## 3. Architecture decisions

- **ADR 0013** — Connectors live in a separate package discovered through entry points; the backend never imports database drivers (enforced by import-linter, including `sqlite3`).
- **ADR 0014** — Envelope encryption with per-organisation data keys.
- **ADR 0015** — Connection tests run outside the request transaction in a bounded pool with a deadline.
- **ADR 0016** — Layered read-only enforcement; where only account-level guarantees exist the capability is reported as partial, not supported.

## 4. Tests executed and results

| Suite | Result |
|---|---|
| Connectors (unit + conformance + engine traits, against 13 real containers) | **307 passed, 3 skipped** (SQLite: TLS, authentication and unreachable-host tests are not applicable) |
| Connectors static checks | ruff, ruff format, mypy strict — clean |
| Backend (real PostgreSQL + Redis, includes real external PostgreSQL connection tests) | **94 passed**; ruff, mypy strict, import-linter (3 contracts) clean; migration upgrade → downgrade → upgrade → drift check clean; OpenAPI fresh |
| Frontend | 18 tests passed; typecheck, lint, build OK |
| Compose + browser | Images rebuilt, stack healthy; Playwright walkthrough created a connection and tested it (verify-full failed as expected against a self-signed cert; `require` succeeded, PostgreSQL 16 reported); password absent from page; smoke test passes |
| Secret scanning | gitleaks on the staged change: no leaks (synthetic test credentials annotated) |

## 5. Real integrations verified

| Database | Versions tested | Status in matrix |
|---|---|---|
| PostgreSQL | 13, 14, 15, 16, 17 | Supported |
| SQLite | 3.53 (bundled) | Supported |
| MySQL | 8.0, 8.4 | Partially supported (permission probe) |
| MongoDB | 6.0, 7.0, 8.0 | Partially supported (read-only session is account-level) |
| Redis | 6.2, 7.2, 7.4 | Partially supported (read-only session, permission probe) |

No mocked test was counted as connector evidence.

## 6. Not implemented (by design for this phase)

Schema discovery, metadata snapshots, query execution UI, change analysis, rehearsal and everything else in Phases 3+. Planned capabilities are listed in the matrix as *planned* and are refused if declared.

## 7. Known limitations

- Host policy checks resolved addresses at connect time; DNS rebinding between check and connect is not fully prevented.
- No client-certificate (mTLS) authentication; no MongoDB SRV / replica-set or Redis Cluster/Sentinel configuration yet; MongoDB transaction capability only probed on standalone (lowered there).
- MariaDB is not verified (MySQL adapter only claims MySQL 8.0/8.4).
- KEK rotation decrypts with previous keys but re-wrapping existing DEKs is not automated.
- Redis write detection is a heuristic over `ACL GETUSER`; reports *unknown* when the account cannot read its own ACL.
- `verified.json` is regenerated by CI from conformance evidence; the committed copy reflects the last local run.
- SQLite is disabled in the default Compose setup (no allowed directories).

## 8. Security notes

Secrets encrypted at rest with context-bound AAD; write-only in API and UI; redacted from errors, logs and audit; read-only sessions by default; production connections require admin permission; blocked metadata networks; tenant isolation via RLS on all new tables.

## 9. Next objectives (Phase 3, pending approval)

Schema/metadata discovery per family, snapshot storage, and the Database Explorer, built on the capability model so unsupported engines degrade honestly.

## 10. CI

GitHub Actions run 48479195795 on commit `8a14ebd`: all 8 jobs passed — Connectors SDK (3.12, 3.13),
Connector conformance against real databases, Backend (3.12, 3.13), Frontend, dependency and secret
scanning, Docker Compose smoke test.
