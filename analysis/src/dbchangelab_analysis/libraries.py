"""Known database drivers, ORMs and frameworks, by ecosystem."""

from __future__ import annotations

from dataclasses import dataclass

from dbchangelab_analysis.model import Family


@dataclass(frozen=True)
class Library:
    category: str  # driver, orm, web_framework, job_framework
    engine: str | None = None
    family: Family = Family.UNKNOWN


R, D, K = Family.RELATIONAL, Family.DOCUMENT, Family.KEY_VALUE

PYPI: dict[str, Library] = {
    "psycopg": Library("driver", "postgresql", R),
    "psycopg2": Library("driver", "postgresql", R),
    "psycopg2-binary": Library("driver", "postgresql", R),
    "asyncpg": Library("driver", "postgresql", R),
    "pymysql": Library("driver", "mysql", R),
    "mysqlclient": Library("driver", "mysql", R),
    "mysql-connector-python": Library("driver", "mysql", R),
    "aiomysql": Library("driver", "mysql", R),
    "aiosqlite": Library("driver", "sqlite", R),
    "pymongo": Library("driver", "mongodb", D),
    "motor": Library("driver", "mongodb", D),
    "redis": Library("driver", "redis", K),
    "aioredis": Library("driver", "redis", K),
    "sqlalchemy": Library("orm", None, R),
    "sqlmodel": Library("orm", None, R),
    "django": Library("web_framework", None, R),
    "mongoengine": Library("orm", "mongodb", D),
    "beanie": Library("orm", "mongodb", D),
    "alembic": Library("migration_tool", None, R),
    "fastapi": Library("web_framework"),
    "flask": Library("web_framework"),
    "starlette": Library("web_framework"),
    "celery": Library("job_framework"),
    "rq": Library("job_framework"),
    "dramatiq": Library("job_framework"),
}

# Python import names that differ from their distribution names.
PY_IMPORTS: dict[str, str] = {
    "psycopg": "psycopg", "psycopg2": "psycopg2", "asyncpg": "asyncpg", "pymysql": "pymysql",
    "MySQLdb": "mysqlclient", "mysql": "mysql-connector-python", "aiomysql": "aiomysql",
    "sqlite3": "sqlite3", "aiosqlite": "aiosqlite", "pymongo": "pymongo", "motor": "motor",
    "redis": "redis", "aioredis": "aioredis", "sqlalchemy": "sqlalchemy",
    "sqlmodel": "sqlmodel", "django": "django", "mongoengine": "mongoengine",
    "beanie": "beanie", "alembic": "alembic", "fastapi": "fastapi", "flask": "flask",
    "starlette": "starlette", "celery": "celery", "rq": "rq", "dramatiq": "dramatiq",
}  # fmt: skip
PYPI["sqlite3"] = Library("driver", "sqlite", R)  # standard library

NPM: dict[str, Library] = {
    "pg": Library("driver", "postgresql", R),
    "postgres": Library("driver", "postgresql", R),
    "@neondatabase/serverless": Library("driver", "postgresql", R),
    "mysql": Library("driver", "mysql", R),
    "mysql2": Library("driver", "mysql", R),
    "better-sqlite3": Library("driver", "sqlite", R),
    "sqlite3": Library("driver", "sqlite", R),
    "mongodb": Library("driver", "mongodb", D),
    "mongoose": Library("orm", "mongodb", D),
    "ioredis": Library("driver", "redis", K),
    "redis": Library("driver", "redis", K),
    "@prisma/client": Library("orm", None, R),
    "prisma": Library("orm", None, R),
    "typeorm": Library("orm", None, R),
    "sequelize": Library("orm", None, R),
    "drizzle-orm": Library("orm", None, R),
    "knex": Library("orm", None, R),
    "express": Library("web_framework"),
    "fastify": Library("web_framework"),
    "koa": Library("web_framework"),
    "@nestjs/common": Library("web_framework"),
    "@nestjs/core": Library("web_framework"),
    "bullmq": Library("job_framework", "redis", K),
    "bull": Library("job_framework", "redis", K),
    "node-cron": Library("job_framework"),
    "agenda": Library("job_framework", "mongodb", D),
}


def npm_package(module: str) -> str:
    """'drizzle-orm/pg-core' -> 'drizzle-orm', '@prisma/client/x' -> '@prisma/client'."""
    parts = module.split("/")
    if module.startswith("@") and len(parts) >= 2:
        return "/".join(parts[:2])
    return parts[0]


def drizzle_engine(module: str) -> str | None:
    return {"pg-core": "postgresql", "mysql-core": "mysql", "sqlite-core": "sqlite"}.get(
        module.rsplit("/", 1)[-1]
    )
