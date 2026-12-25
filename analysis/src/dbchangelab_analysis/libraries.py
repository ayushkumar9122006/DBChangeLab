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


# Maven artifacts, and the import prefixes that show one is used.
MAVEN: dict[str, Library] = {
    "java.sql": Library("driver"),  # standard library; says nothing about the engine
    "postgresql": Library("driver", "postgresql", R),
    "mysql-connector-j": Library("driver", "mysql", R),
    "mysql-connector-java": Library("driver", "mysql", R),
    "mariadb-java-client": Library("driver", "mariadb", R),
    "sqlite-jdbc": Library("driver", "sqlite", R),
    "spring-jdbc": Library("driver", None, R),
    "spring-boot-starter-jdbc": Library("driver", None, R),
    "spring-data-jpa": Library("orm", None, R),
    "spring-boot-starter-data-jpa": Library("orm", None, R),
    "spring-data-jdbc": Library("orm", None, R),
    "spring-boot-starter-data-jdbc": Library("orm", None, R),
    "jakarta.persistence-api": Library("orm", None, R),
    "hibernate-core": Library("orm", None, R),
    "mybatis": Library("orm", None, R),
    "mybatis-spring-boot-starter": Library("orm", None, R),
    "jdbi3-core": Library("orm", None, R),
    "flyway-core": Library("migration_tool", None, R),
    "liquibase-core": Library("migration_tool", None, R),
    "mongodb-driver-sync": Library("driver", "mongodb", D),
    "mongodb-driver-reactivestreams": Library("driver", "mongodb", D),
    "spring-data-mongodb": Library("orm", "mongodb", D),
    "spring-boot-starter-data-mongodb": Library("orm", "mongodb", D),
    "jedis": Library("driver", "redis", K),
    "lettuce-core": Library("driver", "redis", K),
    "spring-data-redis": Library("driver", "redis", K),
    "spring-boot-starter-data-redis": Library("driver", "redis", K),
    "spring-web": Library("web_framework"),
    "spring-boot-starter-web": Library("web_framework"),
    "spring-boot-starter-webflux": Library("web_framework"),
    "jakarta.ws.rs-api": Library("web_framework"),
    "spring-kafka": Library("job_framework"),
}
JAVA_IMPORTS: dict[str, str] = {
    "java.sql.": "java.sql", "javax.sql.": "java.sql",
    "org.springframework.jdbc.": "spring-jdbc",
    "org.springframework.data.jpa.": "spring-data-jpa",
    "org.springframework.data.jdbc.": "spring-data-jdbc",
    "jakarta.persistence.": "jakarta.persistence-api",
    "javax.persistence.": "jakarta.persistence-api",
    "org.hibernate.": "hibernate-core", "org.apache.ibatis.": "mybatis",
    "org.jdbi.": "jdbi3-core",
    "org.springframework.data.mongodb.": "spring-data-mongodb",
    "com.mongodb.reactivestreams.": "mongodb-driver-reactivestreams",
    "com.mongodb.": "mongodb-driver-sync",
    "redis.clients.jedis.": "jedis", "io.lettuce.": "lettuce-core",
    "org.springframework.data.redis.": "spring-data-redis",
    "org.springframework.web.": "spring-web",
    "jakarta.ws.rs.": "jakarta.ws.rs-api", "javax.ws.rs.": "jakarta.ws.rs-api",
    "org.springframework.kafka.": "spring-kafka",
}  # fmt: skip

# Go modules, without a major version suffix.
GO: dict[str, Library] = {
    "database/sql": Library("driver"),  # standard library; says nothing about the engine
    "github.com/lib/pq": Library("driver", "postgresql", R),
    "github.com/jackc/pgx": Library("driver", "postgresql", R),
    "github.com/go-sql-driver/mysql": Library("driver", "mysql", R),
    "github.com/mattn/go-sqlite3": Library("driver", "sqlite", R),
    "modernc.org/sqlite": Library("driver", "sqlite", R),
    "github.com/jmoiron/sqlx": Library("driver", None, R),
    "gorm.io/gorm": Library("orm", None, R),
    "gorm.io/driver/postgres": Library("driver", "postgresql", R),
    "gorm.io/driver/mysql": Library("driver", "mysql", R),
    "gorm.io/driver/sqlite": Library("driver", "sqlite", R),
    "go.mongodb.org/mongo-driver": Library("driver", "mongodb", D),
    "github.com/redis/go-redis": Library("driver", "redis", K),
    "github.com/go-redis/redis": Library("driver", "redis", K),
    "github.com/gin-gonic/gin": Library("web_framework"),
    "github.com/labstack/echo": Library("web_framework"),
    "github.com/go-chi/chi": Library("web_framework"),
    "github.com/gofiber/fiber": Library("web_framework"),
    "github.com/gorilla/mux": Library("web_framework"),
    "github.com/robfig/cron": Library("job_framework"),
    "github.com/hibiken/asynq": Library("job_framework", "redis", K),
}


def go_module(path: str) -> str | None:
    """The known module an import path belongs to: '.../pgx/v5/pgxpool' -> '.../pgx'."""
    for module in GO:
        if path == module or path.startswith(module + "/"):
            return module
    return None
