from pathlib import Path

from .helpers import facts, scan, summary


def test_prisma_mongodb_provider_maps_collections(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "schema.prisma": """
                datasource db {
                  provider = "mongodb"
                  url      = env("MONGO_URL")
                }
                model Event {
                  id   String @id @map("_id")
                  kind String
                  @@map("events")
                }
            """
        },
    )
    fact = facts(result, name="events")[0]
    assert (fact.target.kind.value, fact.target.engine, fact.certainty.value) == (
        "collection",
        "mongodb",
        "exact",
    )
    assert fact.target.fields == ["_id", "kind"]


def test_sql_files_queries_and_migrations(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "db/migration/V3__add_index.sql": """
                -- Flyway migration
                CREATE INDEX ix_orders_status ON orders (status);
                ALTER TABLE orders ENABLE ROW LEVEL SECURITY;
            """,
            "queries/report.sql": """
                SELECT o.id, c.email FROM orders o JOIN customers c ON c.id = o.customer_id
                WHERE o.created_at > :since;
            """,
        },
    )
    assert [(m.tool, m.version, m.language) for m in result.migrations] == [("flyway", "3", "sql")]
    got = summary(result)
    assert ("orders", "table", "ddl", "exact") in got
    assert ("customers", "table", "read", "exact") in got
    index_fact = facts(result, name="orders", op="ddl")
    assert {f.location.line for f in index_fact} == {2, 3}
    report = facts(result, name="customers")[0]
    assert report.location.line == 1 and report.location.end_line == 2


def test_manifests(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "package.json": """
                {"dependencies": {"pg": "^8.13.0", "left-pad": "1.0.0"},
                 "devDependencies": {"prisma": "6.1.0"}}
            """,
            "requirements.txt": """
                # comment
                SQLAlchemy[asyncio]>=2.0 ; python_version >= "3.10"
                -r other.txt
                git+https://example.invalid/x.git
                Django==5.1
            """,
            "pyproject.toml": """
                [project]
                dependencies = ["psycopg[binary]>=3.2", "requests"]
                [project.optional-dependencies]
                cache = ["redis>=5"]
                [tool.poetry.dependencies]
                python = "^3.12"
                pymongo = {version = "^4.10"}
            """,
            "setup.cfg": """
                [options]
                install_requires =
                    asyncpg>=0.30
            """,
            "web/package.json": "{ not json",
        },
    )
    manifest = {
        (d.ecosystem, d.name, d.version) for d in result.dependencies if d.source == "manifest"
    }
    assert manifest == {
        ("npm", "pg", "^8.13.0"),
        ("npm", "prisma", "6.1.0"),
        ("pypi", "sqlalchemy", ">=2.0"),
        ("pypi", "django", "==5.1"),
        ("pypi", "psycopg", ">=3.2"),
        ("pypi", "redis", ">=5"),
        ("pypi", "pymongo", "^4.10"),
        ("pypi", "asyncpg", ">=0.30"),
    }
    pg = next(d for d in result.dependencies if d.name == "pg")
    assert (pg.location.path, pg.location.line, pg.engine) == ("package.json", 1, "postgresql")
    assert any(
        d.path == "web/package.json" and "could not be parsed" in d.message
        for d in result.diagnostics
    )
