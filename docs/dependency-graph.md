# Application–database dependency graph

The dependency graph links a project's application code to its databases: which endpoints,
jobs, ORM models, migrations, functions and files touch which tables, columns, collections and
key patterns, and what that implies when one of them changes. Every edge carries the evidence
it was built from and a certainty: **confirmed**, **inferred** or **uncertain**.

Nothing in the graph comes from running the application. It is built from two inputs that
earlier phases produce:

| Input | Phase | What it gives the graph |
|---|---|---|
| Latest **source scan** of each repository in the project | 4 | Components, data-access facts, call and enqueue relations, file paths |
| Latest **schema snapshot** of each connection in the project | 3 | Database objects, their containment, foreign keys and indexes |

## Building

- A build runs as a background job (`graph.build`). With `DBCL_GRAPH_AUTO_BUILD=true` (the
  default) a build is queued after every successful scan or snapshot; members with
  `graph.build` (analyst and above) can also start one from the **Dependency Graph** page or
  `POST …/projects/{id}/graphs/build`.
- Only one build per project is queued or running at a time. If new scans or snapshots
  arrive while a build runs, a follow-up build is queued when it finishes.
- Graphs are **immutable and versioned** (version 1, 2, …). A graph records exactly which
  scans and snapshots it was built from; the API marks it `stale` when newer ones exist.
- Deleting a repository or connection deletes the graphs built from its scans or snapshots
  (a graph is never left half-explained). Graphs built from other inputs stay.

## Nodes

| Layer | Kinds | Key |
|---|---|---|
| database | `database_instance`, and the snapshot's own object kinds (`schema`, `table`, `view`, `column`, `index`, `foreign_key`, `collection`, `field`, `key_pattern`, …) | `db:{connection}` / `db:{connection}:{object key}` |
| application | `repository`, `service` | `repo:{id}` / `svc:{repo}:{directory}` |
| application | components: `endpoint`, `job`, `orm_model`, `migration`, `connection`, … | `code:{repo}:component:{analyser id}` |
| application | `function`, `file` | `code:{repo}:function:{path}::{symbol}` / `code:{repo}:file:{path}` |

Database nodes take the kinds the snapshot reports. Nothing assumes a relational schema: a
Redis key pattern or a MongoDB collection is a node like a table.

Two statuses mark objects the code names but the graph cannot place:

- **not_found** — the code refers to an object (for example collection `product_reviews`)
  that no captured snapshot contains, or the project has no snapshot of that database family
  at all. One node per family, kind and name.
- **unresolved** — the code refers to an object but its database family is not known.

Functions are kept only when they access data or lead (through calls) to something that does.

## Edges

| Kind | From → to | Source |
|---|---|---|
| `contains` | parent → child | Repository → service → component/file; database → schema → table → column; … |
| `references` | foreign key or index → the objects it points at | Snapshot definitions |
| `reads`, `writes`, `deletes`, `changes`, `maps_to`, `accesses` | code → database object | Source facts (operation read, write, delete, DDL, ORM mapping, unknown) |
| `calls`, `enqueues` | function or component → function, component or job | Source call relations |
| `connects_to` | connection component → database instance | Derived: the only database of that engine in the project |
| `depends_on` | service → database instance | Derived from its code's access edges |

Access edges also record which columns or fields the code names (`columns_known`) and whether
some access names none (`columns_unknown`, for example `SELECT *` or an ORM query whose fields
are not visible).

## Certainty and confidence

Each edge's **certainty** is the weaker of two things:

1. The certainty of the evidence: a source fact that is `exact` counts as confirmed,
   `inferred` as inferred, `uncertain` as uncertain. Calls are always at most inferred (they
   are resolved by name). Snapshot catalog structure is confirmed; sampled structure (Redis
   key patterns, MongoDB fields) is inferred.
2. How the name in the code matched a snapshot object:

| Match | Example | Certainty cap |
|---|---|---|
| exact | `public.orders` or `orders` in PostgreSQL's default schema | confirmed |
| normalized | different case, or a table outside the default schema named without its schema | inferred |
| ambiguous | the same name in two databases of the project | uncertain (no candidate is picked) |
| overlap | key pattern `checkout:*` against a sampled `checkout:*:status` | uncertain |
| not_found | no such object in any snapshot | uncertain |

**Confidence** (0–1) ranks edges by the strength of their evidence: fact factor (exact 1.0,
inferred 0.7, uncertain 0.4) × match factor (exact 1.0, normalized 0.8, ambiguous and overlap
0.5, not found 0.3); catalog structure 1.0, sampled 0.8, calls 0.7, `connects_to` 0.6. It is
**not a probability** and is not calibrated against real outcomes; certainty is what the UI and
the traversals use. See [ADR 0024](architecture/adr/0024-graph-certainty-and-confidence.md).

## Evidence

Every edge stores up to 50 evidence items and the total count. An item says what kind of
evidence it is (`source_fact`, `call`, `schema` for snapshot structure, `manifest` for
services, `derived`), its own certainty, a
readable detail, and — for code — the repository, commit, path and line, which the API turns
into a GitHub link at the scanned commit. Code itself is never stored
([ADR 0022](architecture/adr/0022-source-privacy.md)). Click any edge, or any step of a path,
to see its evidence.

## Traversals

All traversals pick, for each reached node, the **most certain** path and then the shortest.
A path is only as certain as its weakest hop.

**Blast radius** (`GET …/nodes/{id}/blast-radius`) — what may break if a node changes:

- From a database object: its parts (columns, indexes, constraints), objects that reference
  it (foreign keys, indexes), the code that accesses it, the callers and enqueuers of that
  code, and the services that contain it.
- From a column or field: code that names it, plus code that accesses its table or collection
  without naming any columns — the latter is marked **uncertain**, since whether it uses the
  column is not known.
- Results are grouped (database objects, components, code, services) with counts per
  certainty, a direct/indirect flag, the path to each item, and the queries (file and line)
  that touch the object.

**Dependencies** (`GET …/nodes/{id}/dependencies`) — what a node uses, directly or through the
code it calls.

**Path** (`GET …/graphs/{id}/path?from=&to=`) — the most certain path between two nodes.
Database containment is not followed: code that reads a table does not, by that alone, depend
on every column.

**Neighbourhood** (`GET …/nodes/{id}/neighbourhood?depth=1..3`) — nodes within a few edges,
capped (default 120, maximum 300), for drawing.

## The page

**Dependency Graph** in the main navigation: pick a project, see the graph's version, inputs,
staleness, warnings and limitations, and (re)build it. Search nodes by name, layer and status;
the selected node opens with three tabs:

- **Neighbourhood** — a React Flow drawing laid out with ELK. Confirmed edges are solid green,
  inferred dashed blue, uncertain dotted amber; not-found and unresolved nodes have a dashed
  red border.
- **Blast radius** and **Dependencies** — the grouped lists above. Each step of a path opens
  that edge's evidence.

## Demonstration

`scripts/demo_databases.py` creates the **demonstration** PostgreSQL schema (from the demo
application's own Alembic and Prisma migrations) and Redis keys, so the demo app in `demo/`
can be scanned and snapshotted end to end. It refuses a non-empty database. The acceptance
test `backend/tests/test_graph.py` does exactly that and checks the blast radius of
`orders.status` against the expected component set.

## Performance

`backend/scripts/bench_graph.py` builds a **synthetic** graph (generated inputs) and times the
in-memory builder and traversals. One run, 4-core x86_64 container, Python 3.13, 5 runs each:

| Step | Inputs | Median |
|---|---|---|
| Build (in memory) | 2 000 tables × 10 columns, 5 000 components, 20 000 facts, 1 249 calls → 29 003 nodes, 75 238 edges | 787 ms (min 569, max 938) |
| Index loaded graph | same | 32 ms |
| Blast radius of the busiest table (48 nodes reached) | same | 0.6 ms |
| Neighbourhood, depth 2 | same | 0.7 ms |

These numbers exclude loading inputs from and storing the graph in PostgreSQL, which were not
measured separately. The synthetic call graph is shallow, so traversals of deep call chains in
real code may take longer. Re-run the script on your own hardware before relying on them.

## Limitations

- Edges are only as good as static analysis ([source analysis](source-analysis.md)):
  dynamic SQL, runtime-built names and unsupported languages leave gaps.
- Matching code to databases is by name. If two databases in a project hold the same table,
  the edge is ambiguous and both are listed; the application's actual connection
  configuration is not read.
- Calls are resolved by name (same file, enclosing scopes, `self`/`this` methods, one level of
  local imports). Calls through variables, dependency injection or other services are missed.
- Services are guessed from directories with a package manifest.
- View definitions are stored as hashes, so views are not linked to the tables they read.
- The graph updates when a new scan or snapshot is taken, not continuously.
