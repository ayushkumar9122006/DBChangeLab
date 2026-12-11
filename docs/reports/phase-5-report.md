# Phase 5 report: Application–database dependency graph

- **Date:** 2026-12-11
- **Status:** Complete, awaiting review. Phase 6 has not been started.
- **Commits:** `239b4de`, `01b90b4`, `6cc97ec`, `ad20284`, and the commit that adds this report
  (branch `claude/lucid-einstein-983j6t`).

## 1. What was implemented

Phase 5 covers seven items. All seven are done:

| Item | Delivered |
|---|---|
| Graph data model | Versioned, immutable graphs per project in PostgreSQL. A graph records exactly which scans and snapshots built it, and is marked `stale` when newer ones exist ([ADR 0023](../architecture/adr/0023-graph-storage.md)). |
| Node and edge types | Database nodes take the snapshot's own kinds, so tables, columns, collections, fields and Redis key patterns are all nodes and nothing assumes a relational schema. Application nodes: repository, service, endpoint, job, ORM model, migration, connection, function, file. Code names that match no snapshot become `not_found` or `unresolved` nodes; they are never dropped. 12 edge kinds (contains, references, reads, writes, deletes, changes, maps_to, accesses, calls, enqueues, connects_to, depends_on). |
| Dependency extraction | From Phase 4 facts matched by name against Phase 3 snapshots, using rules per database family (schemas and default schemas, case, key-pattern overlap). New in the analyser (0.5.0): **call and enqueue relations** (Celery, Dramatiq, BullMQ) for indirect dependencies, plus the columns of SQLAlchemy statement chains and of Alembic `create_table`/`create_index`. |
| Confidence scoring | Each edge is **confirmed**, **inferred** or **uncertain**: the weaker of its evidence and how its name matched. Ambiguous names link to no candidate. Confidence is a fixed factor product that ranks edges; it is documented as *not* a probability ([ADR 0024](../architecture/adr/0024-graph-certainty-and-confidence.md)). |
| Evidence tracking | Up to 50 evidence items per edge, plus the total count. Each item has its type, its own certainty and a detail; code evidence carries repository, commit, path and line, which the API turns into GitHub links. Code is still never stored. |
| Graph visualization | A **Dependency Graph** page: React Flow canvas with ELK layout; edges styled by certainty; not-found nodes marked; an evidence panel for any edge or path step. React Flow and ELK load only when a graph is drawn. |
| Blast-radius traversal | Blast radius, dependencies, path and neighbourhood. Each reached node gets its most certain path (weakest hop wins), a direct/indirect flag and a category, with counts per certainty and the affected queries (file and line). From a column, code that reads the whole table without naming columns is reached as **uncertain**. |

Also delivered:

- Automatic rebuild after each scan or snapshot (`DBCL_GRAPH_AUTO_BUILD`), manual builds,
  one build per project at a time, and a follow-up build if inputs change mid-build.
- `scripts/demo_databases.py` creates the **demonstration** PostgreSQL database from the demo
  app's own Alembic and Prisma migrations, plus Redis keys.
- A synthetic benchmark script, docs and two ADRs.

## 2. Important files

| Area | Files |
|---|---|
| Analyser | `analysis/src/dbchangelab_analysis/{model.py,scanner.py,detectors/base.py,detectors/python.py,detectors/javascript.py}`, `analysis/tests/test_calls.py` |
| Graph backend | `backend/app/graph/{models.py,resolver.py,builder.py,traversal.py,service.py,executor.py,schemas.py,router.py}` |
| Migration | `backend/alembic/versions/0006_dependency_graphs_and_source_calls.py` |
| Jobs | `backend/app/jobs/runner.py` (`graph.build`, follow-up builds), `backend/app/worker/tasks.py` |
| Tests | `backend/tests/test_graph.py` (acceptance), `backend/tests/test_graph_unit.py`, `frontend/tests/graph.test.tsx` |
| Frontend | `frontend/src/features/graph/{hooks.ts,GraphPage.tsx,GraphCanvas.tsx}` |
| Scripts | `scripts/demo_databases.py`, `backend/scripts/bench_graph.py`, `scripts/smoke-test.sh` (graph check) |
| Docs | `docs/dependency-graph.md`, ADRs 0023–0024; updated status, README, configuration, security, testing and source-analysis docs |

## 3. Architecture decisions

- **No graph database.** Graphs live in the internal PostgreSQL under the same RLS,
  same-organization triggers and backups as everything else. Traversals run on an in-memory
  copy, cached per (organization, graph); this is safe because versions never change.
- **Immutable versions** rather than incremental updates. "Update the graph when code or
  schema changes" means: every new scan or snapshot triggers a new version. That keeps every
  answer reproducible and explainable from its recorded inputs. Deleting an input deletes the
  graphs it explains.
- **Certainty is the weakest link**, both per edge (evidence vs name match) and per path. No
  machine learning; confidence is a documented ranking, not a probability.
- **Matching by name, never guessing.** If two databases in a project hold `orders`, the
  edge is uncertain and lists both. A name with no match becomes a visible `not_found` node,
  for example the demo's MongoDB `product_reviews` when no MongoDB is snapshotted.
- **Containment is not a dependency path.** Reading a table does not make code depend on
  every column: path search does not follow table→column. Blast radius from a column instead
  reaches whole-table readers explicitly as uncertain.
- **Improve extraction, not the test.** The acceptance test first showed the demo's migration
  and two jobs as uncertain, because the analyser recorded no columns for them. The fix was to
  extract columns from SQLAlchemy chains and Alembic, not to loosen the expected set.

## 4. Tests executed and results

| Suite | Result |
|---|---|
| Analysis package | **48 passed** (6 new). ruff, format and mypy clean. Golden scan of `demo/` (analyser 0.5.0): 61 facts (38 exact, 23 inferred) and **2 call relations**: `create_order` enqueues `orders.send_receipt` (main.py:46), and the cart checkout reaches the checkout worker. |
| Backend (real PostgreSQL + Redis) | **129 passed, 1 skipped**. The skipped test is the opt-in live GitHub test; it passed in CI. 11 tests are new: 6 integration, 5 unit. ruff, format, mypy (90 files) and import-linter (4 contracts) clean. Migration 0006 upgrade → downgrade → upgrade → `alembic check`: no drift. OpenAPI regenerated. |
| **Acceptance test** (`test_graph.py`) | Creates the demonstration PostgreSQL database and Redis keys for real, takes **real snapshots** through the PostgreSQL and Redis adapters, scans `demo/`, and lets the worker path build the graph (3 builds through follow-ups). The blast radius of `orders.status` **equals** the expected set: confirmed: `GET /customers/top`, `POST /orders/{order_id}/cancel`, `reports.sql`, `Order` model, migration `0001_customers_orders.py`; inferred: jobs `orders.expire_pending` and `orders.purge_activity`; uncertain: `GET /orders/{order_id}`, `POST /orders` and `orders.send_receipt` (they use `orders` without naming columns); services `orders-api` and `storefront`. Evidence is checked per edge, including a GitHub link to the exact line. Also covered: not-found MongoDB collection, inferred Redis key pattern, table blast radius, dependencies, paths, neighbourhoods, staleness, deletion with inputs, permissions per role, tenant isolation and RLS. |
| Graph unit tests | Name and glob rules, resolution per family (exact / normalized / ambiguous / overlap / not found), certainty rules, column blast radius and path rules. |
| Frontend | **44 passed** (5 new graph tests: build flow, permissions and staleness, search and blast radius with evidence links, canvas render in jsdom, node locations). Typecheck, lint and production build OK. |
| Docker Compose smoke test | Images rebuilt. The stack applied migration 0006. Smoke test **OK**, including the new check: the worker builds a graph automatically from the snapshot, and a blast radius is served. |
| Performance (synthetic) | See section 7 and [dependency-graph.md](../dependency-graph.md#performance). |
| Browser walkthrough | Real stack, real snapshots, Chromium via Playwright. I loaded the demonstration data into the stack's PostgreSQL (`demo_shop_walkthrough`) and Redis (database 5), then added both connections and took snapshots. The worker built graph version 1 automatically: 62 nodes, 84 edges, built in 26 ms, with the warning "No source scan in the project". In the browser: the build panel showed both inputs and "up to date". Searching "orders" found 8 nodes, including the Redis key patterns `ratelimit:orders:*` and `stats:pending_orders`. The `orders` neighbourhood drew correctly. Its blast radius listed 10 confirmed database objects: columns, indexes, keys, and `order_items_order_id_fkey`, which references it. It showed 0 queries, which is correct with no scan. The sampled keyspace→key-pattern edge drew as inferred. The walkthrough found **two display bugs, both fixed**: same-named columns could not be told apart in search, and key patterns showed URL-encoded (`ratelimit%3Aorders%3A%2A`). The only console error was the expected 401 from `/auth/me` before sign-in. **Not walked through in the browser:** the code side of the graph (endpoints, blast radius from code, edge evidence with GitHub links). Adding the repository needs the GitHub API, and the anonymous limit (60 requests an hour) for this sandbox's shared IP was used up. It was used up again within minutes of resetting. The API correctly answered 503. That path is covered by the acceptance test (real snapshots, GitHub served by a protocol-level fake), by the frontend tests, and by the CI smoke test (section 10). |

## 5. Real integrations verified

- **PostgreSQL and Redis snapshots → graph:** real adapters against real containers, both in
  the acceptance test and in the Compose walkthrough.
- **Worker:** automatic graph builds after real snapshot (and scan) jobs, in the Compose stack.
- **GitHub:** In CI, the Docker Compose smoke test ran on a clean GitHub runner. It scanned this repository at the pushed commit through the real GitHub API, anonymously, and found 369 findings. The worker then built a graph with **363 nodes** from that scan plus a real PostgreSQL snapshot, and served a blast radius. Locally the in-stack scan was blocked by GitHub's anonymous rate limit (section 4), so there is no local walkthrough of the code side.
- **MongoDB:** not snapshotted in the acceptance test (the demo's `product_reviews` appears as
  `not_found`, which is the behaviour under test). `demo_databases.py --mongo` exists but was
  not run in this phase.

## 6. Not implemented (by design for this phase)

- Retention of old graph versions: every version is kept until its inputs are deleted.
- A standalone two-node path finder in the UI. Paths appear inside blast-radius and
  dependency results; `GET …/path` exists in the API.
- Cross-repository and cross-service call resolution (HTTP calls between services, shared
  libraries).
- Linking views to their base tables (view definitions are stored as hashes since Phase 3).
- Change impact for a *proposed* migration: that is Phase 6.

## 7. Known limitations

- The graph is as good as static analysis: dynamic SQL, runtime-built names, unsupported
  languages and data access through internal wrappers leave gaps.
- Names are matched to snapshots; the application's real connection configuration is not
  read. `connects_to` only links a connection site when exactly one database of that engine
  exists in the project, and is marked inferred.
- Calls are resolved by name (same file, enclosing scopes, `self`/`this`, one local import)
  and are always inferred.
- Services are guessed from directories with a package manifest.
- **Performance** was measured only on a synthetic graph (2 000 tables × 10 columns,
  5 000 components, 20 000 facts → 29 003 nodes and 75 238 edges). In-memory build:
  787 ms median. Indexing: 32 ms. Blast radius of the busiest table: 0.6 ms. These are
  in-memory times only, on a 4-core container. PostgreSQL load and store were not measured
  separately. The synthetic call graph is shallow.
- The neighbourhood drawing is capped (120 nodes by default, 300 maximum). Large graphs are
  explored node by node, not drawn whole.
- The page's lazily loaded drawing chunk is about 1.7 MB minified (ELK). It is fetched only
  when a graph is drawn.

## 8. Security notes

- Builds read only stored scans and snapshots. No database or repository is contacted. No
  secrets are involved, and evidence holds paths, lines and hashes, never code.
- `graph.read` (viewer and above) and `graph.build` (analyst and above). Manual builds are
  rate-limited per project and audited.
- The four graph tables and `source_calls` have forced RLS and same-organization triggers.
  The application role cannot UPDATE graphs. A trigger removes a graph when an input is
  deleted. The loaded-graph cache is keyed by organization and is used only after the
  project is authorized.
- Response sizes are capped: nodes ≤100 per page, neighbourhood ≤300, traversal items ≤1000,
  queries ≤500, evidence ≤50 per edge.
- gitleaks: no leaks in any commit of this phase.

## 9. Next objectives (Phase 6, pending approval)

Migration intelligence and change impact:

- Migration discovery: Alembic, Django, Prisma and SQL migrations are already found by the
  analyser; this step orders them into chains.
- Static migration analysis: operations per statement, per engine.
- Schema impact: the migration's effect on the latest snapshot.
- Application impact, using this phase's blast radius on every object the migration touches.
- Risk classification and destructive-change detection: drops, type narrowing, NOT NULL
  without default, locking DDL per engine.
- Evidence-backed recommendations.

## 10. CI

GitHub Actions run 48740695590 on commit `ad20284` (all Phase 5 code): **all 10 jobs passed**. Run 48739451446 on `01b90b4` also passed.

- Connectors SDK (3.12, 3.13), Source analysis (3.12, 3.13), Backend (3.12, 3.13) including the graph acceptance test and the benchmark script, Frontend.
- Connector conformance against real databases; dependency and secret scanning.
- Docker Compose smoke test: real GitHub scan (369 findings), then an automatic graph build (363 nodes) and a blast radius.

The local stack needed one workaround that is not part of the product: Docker Hub was rate-limiting pulls, so the web image was built locally from the official ECR Public mirrors of the same base images (`--build-context`). The Dockerfile is unchanged, and CI builds from Docker Hub as before.
