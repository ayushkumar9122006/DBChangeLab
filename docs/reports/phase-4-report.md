# Phase 4 report: Application source analysis

- **Date:** 2026-12-10
- **Status:** Complete, awaiting review. Phase 5 has not been started.
- **Commits:** `d52458b`, `290693d`, `2c429af`, `314a5fe`, `bd292de`, `b715bfc`, `c8cf3e3` (fixes and this report)
  (branch `claude/lucid-einstein-983j6t`).

## 1. What was implemented

| Phase 4 item | Implementation |
|---|---|
| GitHub integration | Public repositories are read anonymously. Private repositories use a GitHub App with `contents: read` and `metadata: read` only. Each scan gets an installation token narrowed to one repository, which is never stored. Installation linking uses a signed state plus OAuth proof that the user can see the installation. UI: GitHub Integration page and setup callback. |
| Repository scanning | `source.scan` background job: resolve ref → commit; stream the archive with a size cap; safe extraction; analysis; store; always delete the checkout. Has progress, heartbeat, cancellation, timeout, retries (rate-limit aware), a per-organization rate limit and one active scan per repository. |
| Python parser | tree-sitter-python. Error-tolerant: files with syntax errors are analysed and the error count is recorded. |
| JavaScript parser | tree-sitter-javascript (JS, JSX, MJS, CJS). |
| TypeScript parser | tree-sitter-typescript (TS, TSX, MTS, CTS). |
| SQL extraction | Strings passed to DB-API, driver and ORM raw-SQL calls; tagged templates; `.sql` files and migrations. Parsed with sqlglot (regex fallback for DDL it cannot model) into tables, columns and operations. Placeholders and dynamic parts are marked `uncertain`. |
| ORM detection | SQLAlchemy/SQLModel, Django, MongoEngine; Prisma (schema + client, `@@map`/`@map`, relations), TypeORM, Sequelize, Drizzle, Knex, Mongoose. Default names are marked `inferred`. |
| API endpoint extraction | FastAPI, Starlette, Flask (incl. blueprints), Django URLconfs; Express (incl. routers and chained `route()`), Fastify, NestJS. Path constants are resolved; unresolved parts become `{?}` and are marked `inferred`. |
| Background job extraction | Celery, Dramatiq, RQ; BullMQ/Bull, node-cron, Agenda. |
| Source-location evidence | Every component and fact has path, line range, column, symbol (function/class), repository, ref, commit SHA and a GitHub link to those lines at that commit. Each fact has a certainty: `exact`, `inferred` or `uncertain`. |

Also delivered:

- Detection of MongoDB and Redis usage: collections, and key patterns with data-looking
  segments generalised to `*`.
- Alembic and Django migration operations, and dependency detection from manifests and imports.
- A demonstration application in `demo/`: a Python service and a TypeScript service using
  PostgreSQL, MongoDB and Redis, labelled "Demonstration data only".
- A golden test over that demo application.

The full list of what is covered, and what is not, is in
[docs/source-analysis.md](../source-analysis.md).

## 2. Important files

| Path | Purpose |
|---|---|
| `analysis/src/dbchangelab_analysis/` | `model.py` (facts, components, certainty), `inventory.py` (file walk, language and sensitive-file detection), `parsing.py`, `sql.py`, `libraries.py`, `detectors/` (python, javascript, files, keys), `scanner.py` (two-pass scan, cross-file resolution) |
| `analysis/tests/` | 42 tests, including `test_golden.py` + `golden/demo.json` |
| `demo/` | Demonstration application used by the golden test |
| `backend/app/source/` | `github.py` (client, JWT, scoped tokens, OAuth check, state), `archive.py` (safe extraction), `executor.py` (scan job), `service.py`, `router.py`, `models.py`, `schemas.py` |
| `backend/alembic/versions/0005_source_repositories_and_scans.py` | Six tables with grants, forced RLS and same-organization triggers |
| `backend/tests/test_source.py` | Backend tests: a protocol-level GitHub fake, plus a live test against the real GitHub API |
| `frontend/src/features/source/` | Source Analysis, Scan and GitHub Integration pages, hooks |
| `frontend/tests/source.test.tsx` | 14 UI tests |
| `docs/source-analysis.md`, ADRs 0020–0022 | Coverage and limitations; decisions |

## 3. Architecture decisions

- **ADR 0020:** the analyser is a pure workspace library: tree-sitter + sqlglot, with no database,
  network or backend access, enforced by an import-linter contract. It runs inside the existing
  Celery worker, not in a new service.
- **ADR 0021:** anonymous access for public repositories. A least-privilege GitHub App for private
  ones, with per-scan tokens limited to one repository and never stored. Archive download, not
  `git clone`, so there is no history and no git binary.
- **ADR 0022:** store findings, not code. SQL text is opt-in per repository and redacted.
  Secret-looking files are skipped unread.
- Scan results are immutable rows (`source_scans`, `source_files`, `source_components`,
  `source_facts`) linked to the commit, so later phases can compare commits.
- Cross-file resolution goes one import deep. Ambiguity is reported as `uncertain` or dropped;
  it is never guessed.

**Deviation from the Phase 0 roadmap:** Phase 0 listed Java among the Phase 4 languages. Java
is **not** implemented. Python, JavaScript and TypeScript were implemented to the depth above
rather than adding a shallow Java scanner, because Part 0 forbids claiming coverage that only
basic text scanning provides. Java files are counted and reported as not analysed in every scan
that contains them.

## 4. Tests executed and results

| Suite | Result |
|---|---|
| Analysis package | **42 passed**. ruff, ruff format and mypy are clean. The golden scan of `demo/` finds 18 files, 61 facts (38 exact, 23 inferred), 13 endpoints, 5 jobs, 5 ORM models, 6 connection sites and 3 migrations. |
| Backend (real PostgreSQL + Redis) | **118 passed, 1 skipped** (the live test, run separately below). ruff, format, mypy strict and import-linter (4 contracts, 1 new) are clean. Migration 0005 upgrade → downgrade → upgrade → `alembic check`: no drift. OpenAPI regenerated. |
| Backend source tests in detail | Public-repo registration; end-to-end scan of `demo/` from a GitHub tarball; a planted `.env` secret is absent from every table; query text is stored only on opt-in; archive traversal, link, device and size attacks are rejected; GitHub outage retry; **rate-limit retry waits for GitHub's reset time**; cancellation; archive too large; cascade delete; GitHub App linking (bad state, bad code, foreign installation) and private-repo scan with a token scoped to one repository; permissions per role; tenant isolation and RLS. |
| Live GitHub test | `DBCL_LIVE_GITHUB=1`: registered `ayushkumar9122006/DBChangeLab`, scanned branch `claude/lucid-einstein-983j6t` through the real GitHub API, and analysed the real archive: **passed**. See section 5 for how this sandbox's network affects what that proves. |
| Frontend | **39 passed** (14 new). Typecheck, lint and production build OK. |
| Docker Compose smoke test | Images rebuilt; the backend image now contains the analyser and tree-sitter grammars. Stack healthy. Smoke test **OK**. Its new GitHub scan step runs in CI (section 10). |
| Browser walkthrough (Playwright, real backend image, real GitHub) | Opened GitHub Integration, which shows "No GitHub App is configured". Added `https://github.com/ayushkumar9122006/DBChangeLab` on Source Analysis and scanned branch `claude/lucid-einstein-983j6t` with live progress, then opened the scan (commit `b715bfc`). Results: 244 of 244 files analysed; 301 findings (206 exact, 81 inferred, 14 uncertain); 70 endpoints, 5 jobs, 23 ORM models, 35 connection sites, 8 migrations. Browsed the Databases, Endpoints and Findings tabs. The first finding for `audit_events` links to `0001_initial_identity_tenancy_audit.py#L22-L44` at that commit, and the file there really holds `op.create_table("audit_events", …)` on those lines. No console errors. |
| Secret scanning | gitleaks on each commit: no leaks. |

Bugs found and fixed by these tests:

- **Rate limits in real conditions:** in the walkthrough, GitHub's anonymous limit (60 per hour,
  shared by this sandbox's egress IP) was exhausted. Two problems showed up:
  - The error message said "the scan will be retried" even when a repository was being added.
  - Retries used a 30 s / 60 s backoff, so all attempts were spent before the reset.

  Rate-limit errors now carry GitHub's reset time, and the retry waits for it (capped by
  `DBCL_SOURCE_SCAN_MAX_RETRY_DELAY_S`). This is tested.
- **Wrong engine attribution (found in the walkthrough):** the backend's own PostgreSQL tables
  (`audit_events`, `background_jobs`, …) were labelled `sqlite`. There were two causes:
  - A file that imported `sqlite3` for one helper had *all* its SQL attributed to SQLite,
    including SQLAlchemy `text()` run on another connection. A driver import now names the
    engine only when the file imports no engine-agnostic layer (SQLAlchemy, Django, Prisma,
    TypeORM, …). There is a regression test, and the analyser version is now 0.4.1.
  - The target summary merged facts with different engines under the first engine it saw. It
    now groups by engine (tested on the demo, where `products` is used both through a known
    PostgreSQL driver and through an ORM).
- **Page size (found in the walkthrough):** the UI requested 200 components or findings per
  page, but the API maximum is 100, so the Endpoints tab failed against the real API. The mocked
  tests had passed because the mock did not enforce the limit. The UI now requests 100 and
  pages; the mock enforces the real limit, and a paging test was added. With the old value,
  two tests fail.
- Detectors:
  - MongoDB chains: `.db().collection()` in JS; `MongoClient(...).shop.events` and
    `get_collection` in Python.
  - Django abstract base models.
  - Alembic `table_name=` keyword arguments.
  - Express chained `route().get().delete()`.
  - `TRUNCATE` statements.
  - Endpoint paths built from constants.
  - English text starting with "select" was mistaken for SQL.
  - `PASSWORD '…'` literals were not redacted in stored query text.
- mypy strict found optional-node handling bugs in the parsers.

Performance (manual, not a benchmark):

- Analysing this repository (251 files, 244 analysed) took **0.75 s** and produced
  301 facts, 70 endpoints, 23 ORM models and 35 connection sites.
- The demo application took 0.03 s.

## 5. Real integrations verified

| Integration | Evidence | Caveat |
|---|---|---|
| GitHub REST API + archive download, public repository | The live backend test scans this repository through api.github.com and codeload.github.com. CI runs it on GitHub's runners **anonymously**; it passed in runs 48595046342 and 48605467415. | In this development sandbox the egress proxy authenticates requests to GitHub on its own. The live test run here therefore proves the protocol, archive handling and analysis, but not anonymous access. Anonymous access is proved by CI and by the walkthrough below. |
| Anonymous access from the Compose stack | In CI's Compose smoke test: added and scanned this repository anonymously, 301 findings. Locally, the containers' anonymous requests reached GitHub but hit the shared egress IP's exhausted quota. The UI showed "GitHub API rate limit reached. Try again in about 15 minute(s)." | For the local browser walkthrough, the api and worker containers were run on the host network through this sandbox's egress proxy, which authenticates to GitHub. The application still sent no credentials. |
| GitHub rate limiting | Observed for real: 403 with `x-ratelimit-remaining: 0`. The API returned a clear 503, and the retry logic was fixed (see section 4). | — |
| GitHub App (private repositories) | **Not verified against real GitHub.** Tested against a protocol-level fake that verifies the RS256 app JWT, the token-scoping request body, the OAuth code exchange, `/user/installations` and the no-token archive redirect. | Verifying it needs a registered GitHub App with its private key and client secret. This is the user's decision; no App was registered. |

No mocked test is counted as evidence of the live GitHub integration.

## 6. Not implemented (by design for this phase)

- Java (deferred, see section 3), Kotlin, Go, C#, Ruby, PHP and Rust analysis.
- GitHub webhooks (scan on push), scheduled scans, GitLab or Bitbucket.
- Choosing a subdirectory of a monorepo: the whole repository is scanned.
- Code snippets in the UI: no code is stored unless SQL text storage is enabled, and links go to
  GitHub.
- Linking findings to schema snapshot objects and building the dependency graph: Phase 5.
- Detectors for Koa and Beanie: they are recognised as dependencies only.

## 7. Known limitations

- Static analysis only. Queries built at run time are `uncertain` or missed.
- Cross-file resolution follows one import. Router mount prefixes (`include_router`,
  `app.use("/api", r)`) are not applied to endpoint paths.
- Default table names follow framework conventions and are marked `inferred`.
- The engine of a SQL statement is known only when the call site or an unambiguous driver
  import shows it; otherwise it is `relational` (unknown engine). The findings filter matches
  target names across engines.
- Anonymous GitHub access is limited to 60 requests an hour per IP. A scan uses two (commit
  lookup and archive), and adding a repository one.
  Deployments behind shared IPs should register a GitHub App, which also has higher limits.
- The scan downloads the whole archive (capped at 200 MB by default) even if most files are not
  analysable.

## 8. Security notes

- GitHub App: minimal permissions; per-scan tokens limited to one repository and kept in memory
  only; the token is not forwarded to the archive host.
- Installation linking requires a signed, user- and organization-bound, expiring state **and**
  the user's GitHub authorization. A guessed installation id cannot be claimed.
- No repository content at rest. SQL text is opt-in and redacted. Secret files are skipped unread
  (tested with a planted `.env`).
- Archives are treated as untrusted: no links, devices, traversal or absolute paths; size and
  count limits are enforced during streaming and extraction; private temporary directories are
  always deleted.
- Source analysis cannot import database connectors (import-linter).
- New permissions follow the role ladder (viewer reads, analyst scans, maintainer manages
  repositories, admin manages GitHub). Six new tables have forced RLS; scan rows are
  append-only; actions are audited.

## 9. Next objectives (Phase 5, pending approval)

Application–database dependency graph:

- Graph data model and node and edge types: service, endpoint, job, model, query site →
  table / collection / key pattern / column.
- Dependency extraction from Phase 4 facts, matched against Phase 3 schema snapshots.
- Confidence scoring that builds on the exact / inferred / uncertain evidence.
- Evidence tracking back to file, line and commit.
- Graph visualization and blast-radius traversal ("what breaks if `orders.status` changes").

## 10. CI

GitHub Actions run 48605467415 on commit `c8cf3e3` (the code reviewed here, including the walkthrough fixes): **all 10 jobs passed**. The previous run, 48595046342 on `b715bfc`, also passed.

- Connectors SDK (3.12, 3.13), Source analysis (3.12, 3.13), Backend (3.12, 3.13), Frontend.
- Connector conformance against real databases; dependency and secret scanning.
- Docker Compose smoke test. On a clean GitHub runner, the freshly built stack added this
  repository, scanned it at the pushed commit through the real GitHub API anonymously, and
  found **301 findings**. That matches a local scan of the same tree, and confirms that no
  query text is stored without the opt-in.

The backend job's live GitHub test also passed (`1 passed`, not skipped).

An earlier run on `bd292de` failed in the smoke test because of a bug in the new script, not the
product: it requested 500 findings per page, but the maximum is 100. The scan itself had
succeeded. The check now pages through all findings.
