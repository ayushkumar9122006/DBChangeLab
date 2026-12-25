# After release 0.1.0, round 4: Kotlin, C#, Ruby and PHP source analysis

The original plan is **still not finished**: see "Not implemented".

## Implemented

- **Four languages, nine in total:** Kotlin, C#, Ruby and PHP join
  Python, JavaScript, TypeScript, Java and Go (SQL files and Prisma schemas aside). For each one a scan finds SQL, ORM models, MongoDB
  and Redis use, HTTP endpoints, background jobs, migrations, dependencies and calls between files.
  The full list of libraries is in [source analysis](../source-analysis.md).
- **Classes are found by name across files**, because in these languages a file name does not say
  what is inside.
- **Results appear in the existing source pages, dependency graph and change impact.** No API or
  database change was needed.

## Important files

`analysis/src/dbchangelab_analysis/`: `detectors/{kotlin,csharp,ruby,php}.py`, `scanner.py`
(`ClassIndex`), `libraries.py`, `detectors/files.py` (manifests), `detectors/java.py` (now also the
base of Kotlin). Tests: `analysis/tests/test_{kotlin,csharp,ruby,php}.py`.

## Decisions

- **Kotlin reuses the Java detector.** It overrides only how the syntax is read, and adds Exposed
  and Ktor.
- **When two classes fit a name, neither is used.** A missing link is better than a wrong one.
- **Ruby models must be found in the scan.** `Thing.find(1).delete` is ignored unless `Thing` is a
  scanned model.
- **C# designer and snapshot files are skipped** as generated code. They repeat the whole model for
  every migration.
- **Grammars:** the official tree-sitter packages, all under the MIT licence.

## Tests

| Suite | Result |
|---|---|
| Analysis | 84 passed (19 new) |
| Backend | 251 passed, 47 skipped (they need MySQL or MariaDB; that code did not change) |
| Frontend | 67 passed |
| Connector unit | 243 passed |
| Smoke test on the Compose stack, also with a real GitHub scan of this repository | passed |
| Production drill | passed |

The connector conformance suite was not run locally, because no connector changed. CI runs it.
The scan of `demo/` changed only in its version, its list of detectors and its limitations text.

## Checked on real projects

Downloaded as public archives and only read, never run: petclinic-kotlin, Exposed, Corda, a Ktor
starter, a Ktor RealWorld app, the Spring Boot Kotlin tutorial; eShopOnWeb, CleanArchitecture,
Bitwarden server; Mastodon, Discourse; Monica, the Symfony demo, BookStack, WordPress.

| Language | Files read | Partly read (syntax errors) | Failed |
|---|---|---|---|
| Kotlin | 2,857 | 83 | 0 |
| C# | 6,622 | 2 | 0 |
| Ruby | 16,935 | 3 | 0 |
| PHP | 7,220 | 9 | 0 |

- This shows that the analyser copes with real code. Samples of the findings were read by hand.
  **It is not a measurement of accuracy**: there was no reference list to compare with.
- It led to fixes: split Rails route files, `nameof()` table names, Ruby models with the same name
  in different modules, inherited Sidekiq jobs, WordPress placeholders, and a method wrongly taken
  for a Redis command.
- In Mastodon's `app` folder, 229 of the 232 lines found by a text search for job calls are linked
  to their job.
- **Time:** the largest, Discourse (13,537 Ruby files), took about 2¼ minutes with three other scans
  running. The platform stops a scan after 15 minutes.

## Real integrations verified

GitHub, by scanning this repository through the running platform. The four new languages were run
inside the shipped backend image on the test samples, but no Kotlin, C#, Ruby or PHP repository
was scanned through the platform's GitHub connection.

## Not implemented

- Ordered operations of Entity Framework, Rails and Laravel migrations, for migration analysis.
- Associations between models, stored procedures called by name, metaprogramming.
- Other languages, such as Rust, Scala, Swift and Elixir.
- **From the original plan, needing the owner:** SQL Server, DynamoDB Local and Oracle (licences),
  Snowflake, BigQuery and cloud services (paid accounts), a GitHub App, a Claude API key, mail and
  sign-in providers, an independent security review.
- **From the original plan, still buildable:** further databases such as Db2, Couchbase, Solr,
  Druid, Pinot, JanusGraph, Memgraph, QuestDB, VictoriaMetrics and Aerospike; email verification.

## Known limitations

- Default table names follow each framework's convention and are marked *inferred*.
- A scan keeps at most 50,000 calls. Bitwarden and Discourse reach that limit.
- The Kotlin grammar cannot read some newer syntax; 83 files above were read only in part.
- See [source analysis](../source-analysis.md) for the gaps per language.

## Security

- Scanned code is parsed, never executed. Gemfiles and project files are read as text.
- The rules on secret files, stored query text and size limits apply unchanged.
- No independent security review has taken place.

## Next objectives

The owner's decision on licences and accounts, or migration operations for Rails, Laravel and
Entity Framework.

## CI

No change to the workflow.
