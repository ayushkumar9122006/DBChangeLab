"""PostgreSQL experiments on a clone made with ``CREATE DATABASE ... TEMPLATE``.

The account must own the source database and hold no server-wide powers, so that the
statements it runs can only affect the clone. The source is only read.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from ..sdk.errors import AdapterError
from ..sdk.experiment import (
    MAX_ROWS_FETCHED,
    SANDBOX_NAME,
    ExperimentRefused,
    ExperimentResult,
    ExperimentSpec,
    Monitor,
    conduct,
    finish,
    validate,
)
from ..sdk.policy import AdapterContext
from ..sdk.workload import PlanReport, postgres_plan

MAINTENANCE_DATABASE = "postgres"

_ACCOUNT = (
    "SELECT r.rolsuper OR r.rolcreaterole OR r.rolreplication, r.rolcreatedb, "
    "pg_has_role(d.datdba, 'MEMBER'), pg_database_size(d.oid), "
    "EXISTS (SELECT 1 FROM pg_roles p WHERE p.rolname IN ('pg_execute_server_program', "
    "'pg_read_server_files', 'pg_write_server_files') AND pg_has_role(p.oid, 'MEMBER')) "
    "FROM pg_roles r, pg_database d WHERE r.rolname = current_user "
    "AND d.datname = current_database()"
)
_REMOTE = (
    "SELECT (SELECT count(*) FROM pg_foreign_server) + "
    "(SELECT count(*) FROM pg_extension WHERE extname IN ('dblink', 'postgres_fdw'))"
)


def _connect(config: Any, context: AdapterContext, database: str, files: Any) -> Any:
    import psycopg

    from .postgresql import _connection_arguments, _map_error

    kwargs = _connection_arguments(config, context, files)
    timeout_ms = min(config.statement_timeout_s, context.max_operation_timeout_s) * 1000
    kwargs["dbname"] = database
    kwargs["options"] = f"-c statement_timeout={timeout_ms} -c lock_timeout={min(timeout_ms, 5000)}"
    try:
        context.host_policy.check(config.host, config.port)
        return psycopg.connect(**kwargs)
    except psycopg.Error as exc:
        raise _map_error(exc) from None


@contextmanager
def _errors() -> Iterator[None]:
    import psycopg

    from .postgresql import _map_error

    try:
        yield
    except psycopg.Error as exc:
        raise _map_error(exc) from None


def _drop(admin: Any, name: str) -> bool:
    from psycopg import sql

    if not SANDBOX_NAME.match(name):
        return False
    # FORCE only disconnects sessions on the disposable database itself (PostgreSQL 13+).
    with _errors():
        admin.execute(
            sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
        )
    return True


class _Sandbox:
    isolation = "disposable database cloned with CREATE DATABASE ... TEMPLATE"
    engine = "postgresql"
    dialect = "postgres"

    def __init__(self, admin: Any, clone: Any, name: str) -> None:
        self._admin, self._conn, self._name = admin, clone, name
        number = clone.info.server_version
        self.version = f"{number // 10000}.{number % 10000}"

    def execute(self, statement: str) -> None:
        with _errors():
            self._conn.execute(statement)

    def run_query(self, sql: str) -> int:
        with _errors(), self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql)
            return len(cur.fetchmany(MAX_ROWS_FETCHED))

    def explain(self, sql: str) -> PlanReport:
        with _errors(), self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(f"EXPLAIN (FORMAT JSON) {sql}")
            return postgres_plan(cur.fetchone()[0])

    def size_bytes(self) -> int:
        with _errors():
            return int(
                self._conn.execute("SELECT pg_database_size(current_database())").fetchone()[0]
            )

    def analyze(self) -> None:
        self.execute("ANALYZE")

    def destroy(self) -> bool:
        try:
            self._conn.close()
            return _drop(self._admin, self._name)
        except AdapterError:
            return False
        finally:
            self._admin.close()


def _check_account(config: Any, context: AdapterContext, files: Any, max_bytes: int) -> None:
    with _connect(config, context, config.database, files) as source, _errors():
        powerful, createdb, owner, size, files_role = source.execute(_ACCOUNT).fetchone()
        remote = source.execute(_REMOTE).fetchone()[0]
    if powerful or files_role:
        raise ExperimentRefused(
            "the account has server-wide powers (superuser, CREATEROLE, replication or server "
            "files); use a dedicated account for experiments"
        )
    if not createdb or not owner:
        raise ExperimentRefused(
            "the account needs CREATEDB and must own the connection's database to clone it"
        )
    if remote:
        raise ExperimentRefused(
            "the database can reach other servers (foreign servers or dblink), so changes to a "
            "clone could have effects outside it"
        )
    if size > max_bytes:
        raise ExperimentRefused(
            f"the database is {size // 2**20} MiB, above the {max_bytes // 2**20} MiB limit"
        )


def run(
    config: Any, context: AdapterContext, spec: ExperimentSpec, monitor: Monitor,
    *, sandbox_name: str, leftovers: list[str], max_bytes: int,
) -> tuple[ExperimentResult, list[str]]:  # fmt: skip
    """Returns the result and the leftover copies of earlier runs that were removed."""
    from psycopg import sql

    from ..sdk.files import PrivateTempFiles

    if not SANDBOX_NAME.match(sandbox_name):
        raise ExperimentRefused("invalid name for the disposable database")
    statements, queries = validate(spec, "postgres")
    files = PrivateTempFiles()
    try:
        monitor("Checking the account", 0.05)
        _check_account(config, context, files, max_bytes)
        admin = _connect(config, context, MAINTENANCE_DATABASE, files)
        admin.autocommit = True
        try:
            removed = [n for n in [*leftovers, sandbox_name] if _drop(admin, n)]
            monitor("Cloning the database", 0.1)
            with _errors():
                admin.execute(
                    sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                        sql.Identifier(sandbox_name), sql.Identifier(config.database)
                    )
                )
        except BaseException:
            admin.close()
            raise
        try:
            clone = _connect(config, context, sandbox_name, files)
            clone.autocommit = True
        except BaseException:
            _drop(admin, sandbox_name)
            admin.close()
            raise
        sandbox = _Sandbox(admin, clone, sandbox_name)
        result = finish(
            sandbox, lambda: conduct(sandbox, statements, queries, spec.iterations, monitor)
        )
        return result, removed
    finally:
        files.cleanup()
