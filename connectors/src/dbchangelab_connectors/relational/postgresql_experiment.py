"""PostgreSQL experiments on a clone made with ``CREATE DATABASE ... TEMPLATE``.

The account must own the source database and hold no server-wide powers, so that the
statements it runs can only affect the clone. The source is only read.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from ..sdk import rehearsal
from ..sdk.adapter import QueryResult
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
from ..sdk.files import PrivateTempFiles
from ..sdk.generate import Column, quote
from ..sdk.policy import AdapterContext
from ..sdk.rehearsal import RehearsalContract, RehearsalResult, RehearsalSpec, State
from ..sdk.workload import PlanReport, postgres_plan
from .base import to_result

MAINTENANCE_DATABASE = "postgres"

_NOT_SYSTEM = "NOT IN ('pg_catalog', 'information_schema', 'pg_toast')"
# One line per column, index, constraint, view and sequence of the user schemas.
_SCHEMA = (
    "SELECT format('column %s.%s.%s %s null=%s default=%s', table_schema, table_name, "  # noqa: S608
    "column_name, data_type, is_nullable, coalesce(column_default, '-')) "
    f"FROM information_schema.columns WHERE table_schema {_NOT_SYSTEM} "
    "UNION ALL SELECT format('index %s valid=%s', pg_get_indexdef(x.indexrelid), x.indisvalid) "
    "FROM pg_index x JOIN pg_class c ON c.oid = x.indexrelid "
    f"JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname {_NOT_SYSTEM} "
    "UNION ALL SELECT format('constraint %s on %s: %s validated=%s', k.conname, "
    "k.conrelid::regclass, pg_get_constraintdef(k.oid), k.convalidated) FROM pg_constraint k "
    f"JOIN pg_namespace n ON n.oid = k.connamespace WHERE n.nspname {_NOT_SYSTEM} "
    "UNION ALL SELECT format('view %s.%s: %s', schemaname, viewname, definition) "
    f"FROM pg_views WHERE schemaname {_NOT_SYSTEM} "
    "UNION ALL SELECT format('sequence %s.%s', schemaname, sequencename) "
    f"FROM pg_sequences WHERE schemaname {_NOT_SYSTEM}"
)
_TABLES = (
    "SELECT n.nspname, c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "  # noqa: S608
    f"WHERE c.relkind = 'r' AND n.nspname {_NOT_SYSTEM} ORDER BY 1, 2"
)

_COLUMNS = (
    "SELECT c.table_schema, c.column_name, c.data_type, c.udt_name, c.is_nullable, "
    "c.column_default, c.is_identity, c.is_generated, c.character_maximum_length, "
    "c.numeric_precision, c.numeric_scale, "
    "(SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
    "WHERE t.typname = c.udt_name ORDER BY e.enumsortorder LIMIT 1) "
    "FROM information_schema.columns c "
    "WHERE c.table_schema = coalesce(%s::text, current_schema()) AND c.table_name = %s "
    "ORDER BY c.ordinal_position"
)
_UNIQUE = (
    "SELECT a.attname FROM pg_index x JOIN pg_attribute a ON a.attrelid = x.indrelid "
    "AND a.attnum = ANY(x.indkey) WHERE x.indrelid = %s::regclass AND x.indisunique"
)
_FOREIGN = (
    "SELECT a.attname, k.confrelid::regclass::text, b.attname, cardinality(k.conkey) "
    "FROM pg_constraint k "
    "JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY(k.conkey) "
    "JOIN pg_attribute b ON b.attrelid = k.confrelid AND b.attnum = k.confkey[1] "
    "WHERE k.conrelid = %s::regclass AND k.contype = 'f'"
)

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
    from psycopg import errors, sql

    if not SANDBOX_NAME.match(name):
        return False
    # FORCE only disconnects sessions on the disposable database itself (PostgreSQL 13+).
    drop = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
    with _errors():
        try:
            admin.execute(drop + sql.SQL(" WITH (FORCE)"))
        except errors.InsufficientPrivilege:
            # On PostgreSQL 13, FORCE is refused while an autovacuum worker is in the copy.
            # A plain DROP DATABASE cancels such workers itself.
            admin.execute(drop)
    return True


def _type_name(kind: str, udt: str, enum_label: str | None) -> str:
    if enum_label is not None:
        return "enum"
    return udt if kind == "USER-DEFINED" else kind


class _Sandbox:
    isolation = "disposable database cloned with CREATE DATABASE ... TEMPLATE"
    engine = "postgresql"
    dialect = "postgres"

    def __init__(self, admin: Any, clone: Any, name: str, connect: Callable[[], Any]) -> None:
        self._admin, self._conn, self._name, self._connect = admin, clone, name, connect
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

    def query(self, sql: str, *, max_rows: int = MAX_ROWS_FETCHED) -> QueryResult:
        with _errors(), self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            cur.execute(sql)
            return to_result(cur, max_rows)

    def scalar(self, sql: str) -> Any:
        with _errors():
            return self._conn.execute(sql).fetchone()[0]

    def columns(self, table: str) -> tuple[str, list[Column]]:
        schema, _, leaf = table.rpartition(".")
        with _errors():
            found = self._conn.execute(_COLUMNS, [schema or None, leaf]).fetchall()
            if not found:
                return "", []
            schema = found[0][0]
            name = quote(schema, "postgres") + "." + quote(leaf, "postgres")
            keys = {r[0] for r in self._conn.execute(_UNIQUE, [name]).fetchall()}
            points = {}
            for column, parent, target, width in self._conn.execute(_FOREIGN, [name]).fetchall():
                if width == 1:
                    points[column] = (parent, quote(target, "postgres"))
        return name, [
            Column(
                name=c, type=_type_name(kind, udt, label), nullable=null == "YES",
                automatic=default is not None or identity == "YES" or generated == "ALWAYS",
                unique=c in keys, max_length=length,
                digits=None if precision is None or scale is None else precision - scale,
                choice=label, references=points.get(c),
            )
            for _, c, kind, udt, null, default, identity, generated, length, precision, scale, label
            in found
        ]  # fmt: skip

    def begin(self) -> None:
        self.execute("BEGIN")

    def commit(self) -> None:
        self.execute("COMMIT")

    def rollback(self) -> None:
        self.execute("ROLLBACK")

    def set_lock_timeout(self, milliseconds: int) -> None:
        with _errors():
            self._conn.execute("SELECT set_config('lock_timeout', %s, false)", [str(milliseconds)])

    def interrupt(self) -> None:
        # The server ends the migration's session, then a new one is opened.
        pid = self._conn.info.backend_pid
        with _errors():
            self._admin.execute("SELECT pg_terminate_backend(%s)", [pid])
            for _ in range(100):
                alive = "SELECT 1 FROM pg_stat_activity WHERE pid = %s"
                if self._admin.execute(alive, [pid]).fetchone() is None:
                    break
                time.sleep(0.05)
        self._conn.close()
        self._conn = self._connect()

    def block(self, table: str | None) -> Callable[[], None]:
        from psycopg import sql

        other = self._connect()
        other.autocommit = False
        name = sql.Identifier(*(table or "").split("."))
        try:
            with _errors():
                other.execute(sql.SQL("LOCK TABLE {} IN SHARE ROW EXCLUSIVE MODE").format(name))
        except AdapterError as exc:
            other.close()
            raise ExperimentRefused(f"the table could not be locked: {exc.message}") from None
        release: Callable[[], None] = other.close
        return release

    def state(self) -> State:
        with _errors():
            lines = [row[0] for row in self._conn.execute(_SCHEMA).fetchall()]
            data = {}
            for schema, table in self._conn.execute(_TABLES).fetchall():
                from psycopg import sql

                # Nulls are left out, so that adding an empty column changes no row.
                checksum = sql.SQL(
                    "SELECT count(*), coalesce(sum(hashtextextended("
                    "jsonb_strip_nulls(to_jsonb(t))::text, 0)), 0) FROM {} AS t"
                ).format(sql.Identifier(schema, table))
                rows, total = self._conn.execute(checksum).fetchone()
                data[f"{schema}.{table}"] = (int(rows), str(total))
        return State(schema_lines=sorted(lines), data=data)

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


def _clone(
    config: Any, context: AdapterContext, files: Any, name: str, leftovers: list[str]
) -> tuple[_Sandbox, list[str]]:
    """A new sandbox, and which leftover copies were removed first."""
    from psycopg import sql

    def connect() -> Any:
        conn = _connect(config, context, name, files)
        conn.autocommit = True
        return conn

    admin = _connect(config, context, MAINTENANCE_DATABASE, files)
    admin.autocommit = True
    try:
        removed = [n for n in [*leftovers, name] if _drop(admin, n)]
        with _errors():
            create = sql.SQL("CREATE DATABASE {} TEMPLATE {}")
            admin.execute(create.format(sql.Identifier(name), sql.Identifier(config.database)))
    except BaseException:
        admin.close()
        raise
    try:
        clone = connect()
    except BaseException:
        _drop(admin, name)
        admin.close()
        raise
    return _Sandbox(admin, clone, name, connect), removed


def _check_name(name: str) -> None:
    if not SANDBOX_NAME.match(name):
        raise ExperimentRefused("invalid name for the disposable database")


def run(
    config: Any, context: AdapterContext, spec: ExperimentSpec, monitor: Monitor,
    *, sandbox_name: str, leftovers: list[str], max_bytes: int,
) -> tuple[ExperimentResult, list[str]]:  # fmt: skip
    """Returns the result and the leftover copies of earlier runs that were removed."""
    _check_name(sandbox_name)
    statements, queries = validate(spec, "postgres")
    files = PrivateTempFiles()
    try:
        monitor("Checking the account", 0.05)
        _check_account(config, context, files, max_bytes)
        monitor("Cloning the database", 0.1)
        sandbox, removed = _clone(config, context, files, sandbox_name, leftovers)
        result = finish(
            sandbox,
            lambda: conduct(sandbox, statements, queries, spec.iterations, monitor, spec.generate),
        )
        return result, removed
    finally:
        files.cleanup()


def rehearse(
    config: Any, context: AdapterContext, spec: RehearsalSpec,
    contracts: list[RehearsalContract], monitor: Monitor,
    *, sandbox_name: str, leftovers: list[str], max_bytes: int,
) -> tuple[RehearsalResult, list[str]]:  # fmt: skip
    _check_name(sandbox_name)
    statements, recovery = rehearsal.validate(spec, "postgres")
    files = PrivateTempFiles()
    removed: list[str] = []
    try:
        monitor("Checking the account", 0.05)
        _check_account(config, context, files, max_bytes)

        def open_copy() -> _Sandbox:
            sandbox, gone = _clone(config, context, files, sandbox_name, leftovers)
            removed.extend(n for n in gone if n != sandbox_name)
            return sandbox

        result = rehearsal.conduct(open_copy, spec, statements, recovery, contracts, monitor)
        return result, sorted(set(removed))
    finally:
        files.cleanup()
