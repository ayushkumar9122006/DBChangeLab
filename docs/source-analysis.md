# Source analysis (Phase 4)

Static analysis of application code: which endpoints, background jobs, ORM models and
connection sites touch which database objects (tables, collections, key patterns), with a
file, line range, symbol, repository, ref and commit for every finding.

The analyser is the `analysis/` package (`dbchangelab-analysis`). It has no database and no
network access: it reads a directory. The backend's `app.source` module fetches a repository
from GitHub, GitLab.com or Bitbucket Cloud into a temporary directory, runs the analyser, stores the findings and deletes the
checkout.

## Private repositories

GitHub repositories are read through a GitHub App. A GitLab.com or Bitbucket Cloud repository
is read with an access token entered when it is added (`access: token`): on GitLab a project or
personal access token that can read the repository and its API; on Bitbucket `email:api_token`.
The token is stored encrypted, never returned, and replaced with
`PUT .../repositories/{id}/token`. Give it read access only.

## What a finding is

Each **fact** links a code location to a **target** (`table`, `collection`, `key_pattern`, or
`model` when an ORM model could not be mapped to a storage name) with an **operation**
(`read`, `write`, `delete`, `ddl`, `maps`, `unknown`) and a **certainty**:

| Certainty | Meaning | Example |
|---|---|---|
| `exact` | The name is written literally at that location. | `cur.execute("SELECT id FROM orders")`, `__tablename__ = "orders"`, `db.collection("events")` |
| `inferred` | Derived through a convention or one hop of resolution; the deployed schema may differ. | Default Django table `shop_order`, a Prisma model mapped through `@@map`, a client imported from another module, a route path built from a constant |
| `uncertain` | The code is dynamic; the finding names what is known and says what is not. | f-strings or concatenation in SQL, `redis.get(f"session:{id}")` (reported as the key pattern `session:*`), ambiguous model names |

Facts are attached to the innermost **component** that contains them (endpoint, job,
migration), so an endpoint lists the tables it reads and writes. Facts outside any
component (module-level helpers, repositories) are still reported, without a component.

No dependency relationships are fabricated: a fact exists only where a detector matched code.

### Calls and enqueues (analyser 0.5.0)

Since analyser version 0.5.0 a scan also records **call relations** between functions,
methods and components in the same repository, used by the
[dependency graph](dependency-graph.md) to find indirect dependencies:

- `calls` — a call to a function, method (`self.x()`, `cls.x()`, `this.x()`) or module member
  resolved by name: in the same file, the enclosing scopes, or one level of local import.
- `enqueues` — a task or job started asynchronously: Celery `delay`/`apply_async`/`send_task`,
  Dramatiq `send`, BullMQ/Bull `queue.add`/`addBulk` (matched to the worker of the same queue
  name). An enqueue is recorded only when the callee resolves to a detected job.

Call relations are always `inferred`. Calls through variables, callbacks, dependency injection,
decorators that replace the function, or other repositories are not followed. A scan records
at most 50 000 call relations.

For SQLAlchemy statement chains (`select(Order).where(Order.status == ...)`) and Alembic
`create_table`/`create_index`, the columns used are now recorded on the fact.

### Migration operations (analyser 0.6.0)

SQL, Alembic, Django, from analyser 0.9.0 Rails, Laravel, Doctrine and Entity Framework Core, and
from 0.10.0 Knex, Sequelize and TypeORM migrations are also read into ordered operations, with revision and
parent where the tool has them. See [migration analysis](migration-analysis.md).

## Supported languages and libraries

This is the complete list. Anything not listed here is **not** detected.

| Area | Python | JavaScript / TypeScript (JS, JSX, TS, TSX, MJS, CJS) |
|---|---|---|
| Raw SQL | DB-API `execute`/`executemany`/`fetch*` on psycopg, psycopg2, asyncpg, PyMySQL, mysqlclient, mysql-connector, aiomysql, sqlite3, aiosqlite; SQLAlchemy `text()` and `exec_driver_sql` | `query`/`execute` on pg, postgres (tagged templates), @neondatabase/serverless, mysql, mysql2, better-sqlite3, sqlite3; Prisma `$queryRaw`/`$executeRaw` (incl. `Unsafe`); Drizzle and Sequelize raw `sql`/`query`; Knex `raw` |
| ORM / query builders | SQLAlchemy and SQLModel declarative models (`__tablename__`, `__table__`, default names); query calls on mapped models; Django models (default `app_model` names, `db_table`, abstract bases) and `objects` managers; MongoEngine documents | Prisma (schema models, fields, relations, `@@map`/`@map`, client calls), TypeORM entities and repositories, Sequelize `define`/`init`, Drizzle tables and query builder, Knex table calls, Mongoose models |
| MongoDB | pymongo, motor: `client.db.coll`, `db["coll"]`, `get_collection`, operations by method name | mongodb driver: `client.db().collection()`, operations by method name; Mongoose models |
| Redis | redis-py, aioredis: commands by name, key patterns from literal prefixes, RedisJSON `json.get/set` | ioredis, node-redis: commands by name, key patterns |
| HTTP endpoints | FastAPI and Starlette, Flask (incl. blueprints, `methods=`), Django `path`/`re_path` | Express (incl. `Router`, chained `route()`), Fastify, NestJS controllers |
| Background jobs | Celery (`@app.task`, `@shared_task`), Dramatiq actors, RQ `enqueue` | BullMQ / Bull workers and queues, node-cron schedules, Agenda definitions |
| Migrations | Alembic revisions (`op.*` operations), Django migration operations, SQL migration files | Prisma migrations, Flyway-style and golang-migrate SQL files |
| Manifests | `pyproject.toml` (PEP 621 and Poetry), `requirements*.txt`, `setup.cfg` | `package.json` |

### Java and Go (analyser 0.7.0)

| Area | Java | Go |
|---|---|---|
| Raw SQL | JDBC, `JdbcTemplate`, `JdbcClient`, JPA native queries, Jdbi, MyBatis annotations; text blocks and `String.format` | `database/sql`, pgx, sqlx, GORM `Raw`/`Exec`; `fmt.Sprintf` |
| ORM | JPA/Hibernate entities (`@Table`, `@Column`, default names), JPQL, `EntityManager`/`Session`; Spring Data repositories (query methods, `@Query`) | GORM models (`TableName()`, `gorm:` tags, default names) and calls |
| MongoDB | sync driver collections, `MongoTemplate`, `@Document`, `MongoRepository` | official driver collections |
| Redis | Jedis, Lettuce, `RedisTemplate` | go-redis |
| HTTP endpoints | Spring MVC/WebFlux annotations, JAX-RS | net/http, gin, echo, chi, fiber, gorilla/mux (groups in the same function) |
| Background jobs | `@Scheduled`; Kafka, Rabbit, JMS and SQS listeners | robfig/cron, asynq |
| Manifests | `pom.xml`, `build.gradle(.kts)` | `go.mod` |

Variables are recognised by their declared type, so a call from a controller to a service or a
repository is followed into its file. A call through an interface stops at the interface. In Go,
packages of the same module are followed.

### Kotlin, C#, Ruby and PHP (analyser 0.8.0)

| Area | Kotlin | C# | Ruby | PHP |
|---|---|---|---|---|
| Raw SQL | as Java; string templates | ADO.NET commands, Dapper, EF Core `FromSql…`/`ExecuteSql…` | Active Record connections, `find_by_sql`, pg, mysql2, sqlite3; heredocs | PDO, mysqli, pg functions, `DB::select` and similar, DBAL, `$wpdb` |
| ORM | JPA, Spring Data; Exposed tables and entities | EF Core `DbSet`, `[Table]`, `[Column]`, `ToTable()`, `IEntityTypeConfiguration`, LINQ on a set | Active Record models, chains and instances, single-table inheritance; Sequel | Eloquent, Laravel query builder; Doctrine entities (attributes and annotations), repositories, `EntityManager`, DQL |
| MongoDB | as Java | `GetCollection<T>()` collections | Mongoid; mongo driver | mongodb library; `mongodb/laravel-mongodb` models |
| Redis | as Java | StackExchange.Redis | redis-rb | phpredis, Predis, Laravel facade |
| HTTP endpoints | Spring, JAX-RS, Ktor `routing` | controllers (`[Route]`, `[HttpGet]`), minimal APIs with `MapGroup` | Rails `routes.rb` and `config/routes/*`, linked to controller actions; Sinatra | Laravel `Route` (groups, resources), Symfony `#[Route]`, Slim |
| Background jobs | as Java | `BackgroundService`, Quartz, MassTransit, Hangfire recurring jobs | Sidekiq, Active Job | Laravel queued jobs, Symfony message handlers |
| Migrations | SQL files | EF Core: ordered operations | Rails: ordered operations | Laravel: ordered operations; Doctrine `addSql` |
| Manifests | Gradle, Maven | `.csproj`, `packages.config`, `Directory.Packages.props` | `Gemfile` | `composer.json` |

Files in these languages are not named after what they hold, so a class is found by its full name
in all scanned files. If two classes fit, neither is used. A call through an interface is followed
when exactly one scanned class implements it (Kotlin, C#, PHP).

Ruby has no declared types. A constant counts as a model only if a scanned class of that name is
one, and a variable is followed only from an assignment such as `order = Order.find(id)`.
`order.lines.destroy_all` is not reported as deleting orders.

SQL is parsed with sqlglot, in the dialect of the driver's engine when it is known and in
sqlglot's generic dialect otherwise, with a
regular-expression fallback for statements sqlglot cannot parse (`ALTER TABLE`, policies,
triggers, grants). Statements that look like prose are ignored.

Libraries that are recognised in manifests and imports but have **no detector** (reported as
dependencies only): Koa, Beanie.

## Known limitations

- **Static only.** Code is never executed. Queries built at run time are reported as
  `uncertain` or not at all.
- **One level of cross-file resolution.** A client or model imported from another module is
  followed one import deep. Deeper re-exports, dependency-injection containers and
  factories are not followed.
- **Router prefixes.** Prefixes added when routers are mounted elsewhere
  (`app.include_router(router, prefix=...)`, `app.use("/api", router)`) are not applied; the
  route is reported with the path written at its definition.
- **No other languages.** Rust, Scala, Swift, Elixir and others are counted per language in
  each scan and listed in its limitations, but not analysed.
- **Java and Go gaps.** jOOQ, ent, MyBatis XML mappers, Liquibase and migrations written in Java
  or Go are not analysed. Spring property placeholders in names are kept as written.
  Cassandra and Neo4j drivers are not detected in any language.
- **Kotlin, C#, Ruby and PHP gaps.** Associations (`order.lines`) are not followed to their table.
  Stored procedures called by name, metaprogramming, NHibernate, Ktorm, jOOQ,
  CakePHP, CodeIgniter and Drupal data layers are not detected. A Laravel route file's own prefix
  (`/api`) is not added. WordPress tables are reported with the default prefix `wp_`, as inferred.
  Java code calling Kotlin classes is not linked; Kotlin calling Java is.
- **Kotlin syntax.** The Kotlin grammar cannot read some newer syntax. Such files are marked
  `parse_errors` and only partly analysed.
- **Wrappers and generated code.** Data access through internal helper libraries, code
  generators (for example, sqlc output) or minified bundles is not detected. Minified files and
  C# designer and model snapshot files are skipped.
- **Conventions can differ from reality.** Default table names come from framework
  conventions. Compare them with a schema snapshot before relying on them.
- **No production signal.** Facts describe what code *can* access, not what runs, how often
  or with which data.

## Privacy and resource limits

- Files whose names look like secrets (`.env*`, private keys, credential and keystore files)
  are skipped **unread** and listed as `skipped_sensitive`.
- Query text is **not stored** by default: each fact keeps a SHA-256 of the statement, the
  path, line range and symbol. Text is stored (clipped, with passwords and URL credentials
  redacted) only when the repository's **Store SQL text** setting is on.
- Checkouts live in a mode-0700 temporary directory and are deleted when the scan ends,
  whatever the outcome.
- Limits (see [configuration](configuration.md)): archive size, extracted size and file
  count, per-file size, files analysed, total scan time. Archives with links, devices,
  absolute paths or `..` are rejected.

## Running it locally

```bash
cd analysis
uv run python -c "from dbchangelab_analysis import scan_directory; r = scan_directory('../demo'); print(r.stats())"
```

`demo/` is a demonstration application (two services, PostgreSQL, MongoDB and Redis) used by
the golden test. It is demonstration data only.
