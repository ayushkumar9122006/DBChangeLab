# Test report (release 0.1.0)

Run on 2026-12-25 in the development sandbox (4 CPUs, 16 GB). CI repeats all of it except the
rows marked "manual" on every push; the run for the release is linked from the
[Phase 18 report](../reports/phase-18-report.md).

| Suite | Result | Uses |
|---|---|---|
| Backend | 251 passed, 2 skipped | real PostgreSQL 16, Redis 7 and MySQL 8.4 |
| Connector unit tests | 171 passed | no database |
| Connector conformance | 596 passed, 229 skipped | 23 real server versions plus SQLite and DuckDB |
| Source analysis | 56 passed | golden scan of `demo/` |
| Frontend | 60 passed; type check, lint and build clean | jsdom with mocked API responses |
| Development stack smoke test | passed | the running stack, over HTTP |
| Production drill | 26 checks passed | the production stack, destroyed and restored |
| Cross-tenant attack on real data | no access gained | running stack (manual) |
| Browser walkthrough | all 20 sections, with data and empty | Chromium (manual) |

Backend line coverage is 92%. It is lowest in code that only runs in separate processes (job
tasks, the operator command line, tracing setup); the smoke test and drill exercise the first
two, and tracing export has not been exercised.

**Skipped, and why.** The 229 conformance skips are capabilities an engine does not have or
declare, such as query plans on ClickHouse. An unreachable database fails the suite instead of
being skipped. The two backend skips are the paid AI provider and a live GitHub scan; CI runs
the GitHub scan.

## By area

| Area | How it was validated |
|---|---|
| Authentication | Unit and API tests; every non-public operation answers 401 without a session |
| Authorization | Every organization operation called as viewer, analyst, maintainer and admin: refused exactly when the role lacks its permission |
| Multi-tenancy | Every organization operation answers 404 to an outsider; forced row-level security on every tenant table; the manual attack below |
| Connectors | Conformance suite per engine version |
| Core workflow | Smoke test: account to sealed passport; browser: account, project, connection test, snapshot, explorer |
| Source analysis, graph, compatibility, contracts, experiments | Feature tests on real databases, golden scan; engines not covered end to end are listed in [status](../status.md) |
| Deployment | Production drill |
| Documentation | Links and anchors checked by script; every setting documented; deployment and recovery commands run by the drill |

**Manual attack.** A new user of another organization, and the owner through a second project of
their own, called every operation that takes an identifier with the real identifiers of an
organization holding all kinds of data: 329 requests. None read or changed
anything of that organization or project: they were refused, returned an empty list, or acted only
on the caller's own project. As a control, 49 of 55 reads with the same identifiers succeeded
through the right project; the other 6 need specific arguments.

## Defects found by this validation

- **Two authorization tests checked nothing.** Since Phase 1, "every route is protected" and
  "every organization route needs a permission" looped over a list that the installed FastAPI
  version no longer fills, and passed. The routes were in fact protected. The tests are replaced
  by a sweep that calls every operation and fails if it finds too few.
- For the same reason, metrics recorded shortened route names, merging different endpoints
  (introduced in Phase 17). Fixed.
- The project page said GitHub integration was not built. Fixed, with other stale "planned"
  labels.
- Encryption key rotation needed manual edits that had never been rehearsed. It is now one
  script, covered by the drill.
- The OpenSearch test containers failed on a nearly full disk. Fixed.
