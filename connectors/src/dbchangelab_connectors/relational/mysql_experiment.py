"""MySQL and MariaDB experiments on a disposable database filled from the connection's database.

The account may only read outside databases named ``dbcl_exp_...``. Any other account is
refused, so the server itself keeps the statements away from real data. Tables and their rows
and views are copied; triggers, routines and events are not (seeing them needs rights that
would also allow changing them).
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING, Any

import sqlglot
from sqlglot import exp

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
from ..sdk.generate import Column
from ..sdk.policy import AdapterContext
from ..sdk.rehearsal import RehearsalContract, RehearsalResult, RehearsalSpec, State
from ..sdk.types import AccessMode
from ..sdk.workload import PlanReport, mysql_plan

if TYPE_CHECKING:
    from ..sdk.adapter import Adapter
    from .mysql import MySQLConfig

SETUP = (
    "GRANT SELECT, SHOW VIEW ON `<database>`.* TO the account; "
    "GRANT ALL PRIVILEGES ON `dbcl\\_exp\\_%`.* TO the account"
)
NOT_COPIED = "Triggers, routines and events are not copied, so their effect is not seen."
_COPIES = "`dbcl\\_exp\\_%`.*"
_READS = {"USAGE", "SELECT", "SHOW VIEW", "SHOW_ROUTINE", "SHOW DATABASES", "PROCESS"}
_ENGINES = {
    "InnoDB",
    "MyISAM",
    "MEMORY",
    "ARCHIVE",
    "CSV",
    "Aria",
}  # all local; not FEDERATED or MERGE
_GRANT = re.compile(r"^GRANT (?P<privs>.+?) ON (?P<on>.+?) TO ", re.IGNORECASE)
_DEFINER = re.compile(r" DEFINER=`(?:[^`]|``)*`@`(?:[^`]|``)*` SQL SECURITY (?:DEFINER|INVOKER) ")


def _name(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def check_grants(lines: Iterable[str]) -> None:
    """Refuse an account that could change anything except disposable copies."""
    copies = False
    for line in lines:
        if line.upper().startswith("REVOKE "):
            continue  # a partial revoke only takes rights away
        match = _GRANT.match(line)
        if match is None:
            raise ExperimentRefused(
                "the account has roles, whose rights are not checked; grant them directly: " + SETUP
            )
        if match["on"] == _COPIES:
            copies = copies or match["privs"].upper() == "ALL PRIVILEGES"
            continue
        granted = re.sub(r"\([^)]*\)", "", match["privs"]).upper().split(",")
        extra = sorted({p.strip() for p in granted} - _READS)
        if "WITH GRANT OPTION" in line.upper().rsplit(" TO ", 1)[-1]:
            extra.append("GRANT OPTION")
        if extra:
            raise ExperimentRefused(
                f"the account could change more than a copy ({', '.join(extra)[:200]}); use a "
                f"dedicated account: {SETUP}"
            )
    if not copies:
        raise ExperimentRefused("the account cannot create the disposable copy: " + SETUP)


class _Server:
    """Connections of the experiment's account."""

    def __init__(self, adapter: Adapter, config: MySQLConfig, context: AdapterContext) -> None:
        self._adapter, self._config, self._context = adapter, config, context

    def connect(self, database: str | None, *, write: bool) -> _Connection:
        from .mariadb import MariaDBSession
        from .mysql import MySQLSession

        base = MariaDBSession if self._adapter.info.engine == "mariadb" else MySQLSession

        class Writable(base):  # type: ignore[valid-type, misc]
            init_command = "SET SESSION TRANSACTION READ WRITE"

        config = self._config.model_copy(update={"database": database})
        kind = Writable if write else base
        return _Connection(kind(self._adapter, config, AccessMode.READ_ONLY, self._context))


class _Connection:
    def __init__(self, session: Any) -> None:
        self.session = session

    def rows(self, sql: str, params: Any = None, max_rows: int = 100_000) -> list[list[Any]]:
        rows: list[list[Any]] = self.session._run_read(sql, params, max_rows).rows
        return rows

    def run(self, sql: str) -> None:
        self.rows(sql, max_rows=1)

    @property
    def id(self) -> int:
        return int(self.session._conn.thread_id())

    def close(self) -> None:
        self.session.close()


def _base_tables(conn: _Connection, database: str) -> list[tuple[str, str]]:
    found = conn.rows(
        "SELECT table_name, engine FROM information_schema.tables "
        "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY 1",
        (database,),
    )
    return [(str(name), str(engine)) for name, engine in found]


def _columns(conn: _Connection, database: str, table: str) -> list[tuple[str, str, bool]]:
    """Name, type and whether the value is generated."""
    found = conn.rows(
        "SELECT column_name, data_type, generation_expression <> '' "
        "FROM information_schema.columns "
        "WHERE table_schema = %s AND table_name = %s ORDER BY column_name",
        (database, table),
    )
    return [(str(name), str(kind).lower(), bool(generated)) for name, kind, generated in found]


def _unqualified(table: str, source: str) -> str:
    database, dot, name = table.rpartition(".")
    if dot and database.strip("`").lower() != source.lower():
        raise ExperimentRefused(f"{table} is not in the connection's database")
    return name.strip("`")


_SPATIAL = {"geometry", "point", "linestring", "polygon", "multipoint", "multilinestring",
            "multipolygon", "geomcollection", "geometrycollection"}  # fmt: skip


class _Sandbox:
    isolation = "disposable database filled from the connection's database"
    dialect = "mysql"

    def __init__(self, server: _Server, admin: _Connection, name: str, source: str) -> None:
        self._server, self._admin, self._name, self._source = server, admin, name, source
        self._conn = server.connect(name, write=True)
        self.engine = self._conn.session.adapter.info.engine
        self.version = self._conn.session.server_info().version

    def execute(self, statement: str) -> None:
        self._conn.run(statement)

    def _read(self, sql: str, max_rows: int) -> QueryResult:
        self._conn.run("START TRANSACTION READ ONLY")
        try:
            result: QueryResult = self._conn.session._run_read(sql, None, max_rows)
            return result
        finally:
            self._conn.run("ROLLBACK")

    def run_query(self, sql: str) -> int:
        return len(self._read(sql, MAX_ROWS_FETCHED).rows)

    def explain(self, sql: str) -> PlanReport:
        return mysql_plan(self._read(f"EXPLAIN FORMAT=JSON {sql}", 1).rows[0][0])

    def size_bytes(self) -> int:
        return _size(self._conn, self._name)

    def analyze(self) -> None:
        tables = ", ".join(_name(t) for t, _ in _base_tables(self._conn, self._name))
        if tables:
            self._conn.run(f"ANALYZE TABLE {tables}")

    def query(self, sql: str, *, max_rows: int = MAX_ROWS_FETCHED) -> QueryResult:
        """A contract's query. It names the connection's database, and must read the copy."""
        tree = sqlglot.parse_one(sql, read="mysql")
        for table in tree.find_all(exp.Table):
            if table.db:
                if table.db.lower() != self._source.lower():
                    raise ExperimentRefused("a contract reads another database")
                table.set("db", exp.to_identifier(self._name, quoted=True))
        return self._read(tree.sql(dialect="mysql"), max_rows)

    def scalar(self, sql: str) -> Any:
        return self._conn.rows(sql)[0][0]

    def columns(self, table: str) -> tuple[str, list[Column]]:
        leaf = _unqualified(table, self._source)
        found = self._conn.rows(
            "SELECT column_name, data_type, column_type, is_nullable, column_default, extra, "
            "column_key, character_maximum_length, numeric_precision, numeric_scale "
            "FROM information_schema.columns WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            (self._name, leaf),
        )
        keys = {
            str(r[0])
            for r in self._conn.rows(
                "SELECT column_name FROM information_schema.statistics "
                "WHERE table_schema = %s AND table_name = %s AND non_unique = 0",
                (self._name, leaf),
            )
        }
        # The copy's foreign keys still name tables of its own database.
        links = self._conn.rows(
            "SELECT constraint_name, column_name, referenced_table_name, referenced_column_name "
            "FROM information_schema.key_column_usage WHERE table_schema = %s "
            "AND table_name = %s AND referenced_table_name IS NOT NULL",
            (self._name, leaf),
        )
        points = {
            str(column): (_name(str(parent)), _name(str(target)))
            for constraint, column, parent, target in links
            if sum(1 for other in links if other[0] == constraint) == 1
        }
        documents: set[str] = set()
        if self.engine == "mariadb":  # its JSON is text with a check
            checks = self._conn.rows(
                "SELECT check_clause FROM information_schema.check_constraints "
                "WHERE constraint_schema = %s AND table_name = %s",
                (self._name, leaf),
            )
            found_in = (re.match(r"json_valid\(`((?:[^`]|``)+)`\)", str(r[0])) for r in checks)
            documents = {m[1].replace("``", "`") for m in found_in if m}
        columns = []
        for name, kind, full, null, default, extra, _, length, precision, scale in found:
            choice = re.match(r"enum\('((?:[^']|'')*)'", str(full))
            automatic = str(extra).lower()
            columns.append(
                Column(
                    name=str(name), nullable=null == "YES",
                    type="json" if str(name) in documents else str(kind).lower(),
                    # MariaDB reports no default as the text NULL.
                    automatic=(default is not None and str(default) != "NULL")
                    or "auto_increment" in automatic or ("generated" in automatic
                    and "default_generated" not in automatic),
                    unique=str(name) in keys, max_length=length,
                    digits=None if precision is None or scale is None else precision - scale,
                    choice=choice[1].replace("''", "'") if choice else None,
                    references=points.get(str(name)),
                )
            )  # fmt: skip
        return _name(leaf), columns

    def begin(self) -> None:
        self.execute("START TRANSACTION")

    def commit(self) -> None:
        self.execute("COMMIT")

    def rollback(self) -> None:
        self.execute("ROLLBACK")

    def set_lock_timeout(self, milliseconds: int) -> None:
        seconds = max(1, round(milliseconds / 1000))  # MySQL counts in seconds
        self.execute(f"SET SESSION lock_wait_timeout = {seconds}")
        self.execute(f"SET SESSION innodb_lock_wait_timeout = {seconds}")

    def _end_session(self) -> None:
        """End the change's session on the server, also while a statement of it still runs."""
        number = self._conn.id
        alive = "SELECT 1 FROM information_schema.processlist WHERE id = %s"
        if self._admin.rows(alive, (number,)):
            self._admin.run(f"KILL CONNECTION {number}")
            for _ in range(200):
                if not self._admin.rows(alive, (number,)):
                    break
                time.sleep(0.05)
        self._conn.close()

    def interrupt(self) -> None:
        self._end_session()
        self._conn = self._server.connect(self._name, write=True)

    def block(self, table: str | None) -> Callable[[], None]:
        other = self._server.connect(self._name, write=True)
        try:
            other.run(f"LOCK TABLES {_name(_unqualified(table or '', self._source))} READ")
        except AdapterError as exc:
            other.close()
            raise ExperimentRefused(f"the table could not be locked: {exc.message}") from None
        return other.close

    def state(self) -> State:
        lines: list[str] = []
        data: dict[str, tuple[int, str]] = {}
        for table, _ in _base_tables(self._conn, self._name):
            definition = str(self._conn.rows(f"SHOW CREATE TABLE {_name(table)}")[0][1])
            definition = re.sub(r" AUTO_INCREMENT=\d+", "", definition)
            for line in definition.splitlines():
                lines.append(f"table {table}: {line.strip().rstrip(',')}")
            # Nulls are left out, so that adding an empty column changes no row.
            parts = []
            for column, kind, _ in _columns(self._conn, self._name, table):
                name = _name(column)
                raw = f"ST_AsBinary({name})" if kind in _SPATIAL else f"CAST({name} AS BINARY)"
                parts.append(f"CONCAT('{column.encode().hex()}=', HEX({raw}))")
            row = f"CONCAT_WS(',', {', '.join(parts)})"
            checksum = (
                f"SELECT COUNT(*), COALESCE(SUM(CAST(CONV(LEFT(SHA2({row}, 256), 15), 16, 10) "  # noqa: S608
                f"AS UNSIGNED)), 0) FROM {_name(table)}"
            )
            rows, total = self._conn.rows(checksum)[0]
            data[table] = (int(rows), str(total))
        for view, definition in self._conn.rows(
            "SELECT table_name, view_definition FROM information_schema.views "
            "WHERE table_schema = %s",
            (self._name,),
        ):
            lines.append(f"view {view}: {definition}")
        return State(schema_lines=sorted(lines), data=data)

    def destroy(self) -> bool:
        try:
            self._end_session()
            _drop(self._admin, self._name)
            return True
        except AdapterError:
            return False
        finally:
            self._admin.close()


def _size(conn: _Connection, database: str) -> int:
    if conn.session.adapter.info.engine == "mysql":  # MariaDB's figures are not cached
        conn.run("SET SESSION information_schema_stats_expiry = 0")
    found = conn.rows(
        "SELECT COALESCE(SUM(data_length + index_length), 0) FROM information_schema.tables "
        "WHERE table_schema = %s",
        (database,),
    )
    return int(found[0][0])


def _drop(admin: _Connection, name: str) -> bool:
    if not SANDBOX_NAME.match(name):
        return False
    admin.run(f"DROP DATABASE IF EXISTS {_name(name)}")
    return True


def _source_of(config: MySQLConfig) -> str:
    if not config.database:
        raise ExperimentRefused("name the database to copy in the connection")
    if config.database.lower() in ("mysql", "sys", "information_schema", "performance_schema"):
        raise ExperimentRefused("system databases cannot be copied")
    return config.database


def _check_account(server: _Server, source: str, max_bytes: int) -> None:
    conn = server.connect(source, write=False)
    try:
        if conn.session.server_info().flavour is not None:
            raise ExperimentRefused(
                "experiments were only verified on MySQL and MariaDB; for MariaDB use the "
                "MariaDB connector"
            )
        other = conn.rows(
            "SELECT table_name, table_type FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type NOT IN ('BASE TABLE', 'VIEW') LIMIT 1",
            (source,),
        )
        if other:  # sequences and system-versioned tables
            raise ExperimentRefused(f"{other[0][0]} is a {other[0][1]}, which is not copied")
        check_grants(str(row[0]) for row in conn.rows("SHOW GRANTS"))
        size = _size(conn, source)
        if size > max_bytes:
            raise ExperimentRefused(
                f"the database is {size // 2**20} MiB, above the {max_bytes // 2**20} MiB limit"
            )
        for table, engine in _base_tables(conn, source):
            if engine not in _ENGINES:
                raise ExperimentRefused(f"table {table} uses {engine}, which is not copied")
    finally:
        conn.close()


def _copy_tables(reader: _Connection, admin: _Connection, source: str, name: str) -> None:
    # Reading this way takes no locks on the source's rows.
    admin.run("SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED")
    admin.run("SET SESSION foreign_key_checks = 0")
    admin.run("SET SESSION sql_mode = 'NO_AUTO_VALUE_ON_ZERO'")  # rows are copied as they are
    admin.run(f"USE {_name(name)}")
    for table, _ in _base_tables(reader, source):
        admin.run(str(reader.rows(f"SHOW CREATE TABLE {_name(table)}")[0][1]))
        columns = ", ".join(
            _name(c) for c, _, generated in _columns(reader, source, table) if not generated
        )
        if columns:
            admin.run(
                f"INSERT INTO {_name(table)} ({columns}) "  # noqa: S608
                f"SELECT {columns} FROM {_name(source)}.{_name(table)}"
            )


def _copy_views(reader: _Connection, admin: _Connection, source: str) -> None:
    waiting = {}
    for (view,) in reader.rows(
        "SELECT table_name FROM information_schema.views WHERE table_schema = %s", (source,)
    ):
        # The server leaves the database name out when everything is in the current one.
        text = str(reader.rows(f"SHOW CREATE VIEW {_name(str(view))}")[0][1])
        if f"{_name(source)}." in text:
            raise ExperimentRefused(f"view {view} reads another database")
        waiting[str(view)] = _DEFINER.sub(" SQL SECURITY INVOKER ", text)
    while waiting:  # a view may need another one first
        error: AdapterError | None = None
        created = []
        for view, text in waiting.items():
            try:
                admin.run(text)
                created.append(view)
            except AdapterError as exc:
                error = exc
        if not created:
            raise ExperimentRefused(f"the views could not be copied: {error}")
        for view in created:
            del waiting[view]


def _clone(server: _Server, source: str, name: str, leftovers: list[str]) -> Any:
    """A new sandbox, and which leftover copies were removed first."""
    admin = server.connect(None, write=True)
    try:
        removed = [n for n in [*leftovers, name] if _drop(admin, n)]
        charset, collation = admin.rows(
            "SELECT default_character_set_name, default_collation_name "
            "FROM information_schema.schemata WHERE schema_name = %s",
            (source,),
        )[0]
        admin.run(f"CREATE DATABASE {_name(name)} CHARACTER SET {charset} COLLATE {collation}")
        reader = server.connect(source, write=False)
        try:
            _copy_tables(reader, admin, source, name)
            _copy_views(reader, admin, source)
        finally:
            reader.close()
        return _Sandbox(server, admin, name, source), removed
    except BaseException:
        try:
            _drop(admin, name)
        finally:
            admin.close()
        raise


def _check_name(name: str) -> None:
    if not SANDBOX_NAME.match(name):
        raise ExperimentRefused("invalid name for the disposable database")


def run(
    adapter: Adapter, config: MySQLConfig, context: AdapterContext, spec: ExperimentSpec,
    monitor: Monitor, *, sandbox_name: str, leftovers: list[str], max_bytes: int,
) -> tuple[ExperimentResult, list[str]]:  # fmt: skip
    """Returns the result and the leftover copies of earlier runs that were removed."""
    _check_name(sandbox_name)
    source = _source_of(config)
    statements, queries = validate(spec, "mysql")
    server = _Server(adapter, config, context)
    monitor("Checking the account", 0.05)
    _check_account(server, source, max_bytes)
    monitor("Copying the database", 0.1)
    sandbox, removed = _clone(server, source, sandbox_name, leftovers)
    result = finish(
        sandbox,
        lambda: conduct(sandbox, statements, queries, spec.iterations, monitor, spec.generate),
    )
    result.notes.append(NOT_COPIED)
    return result, removed


def rehearse(
    adapter: Adapter, config: MySQLConfig, context: AdapterContext, spec: RehearsalSpec,
    contracts: list[RehearsalContract], monitor: Monitor,
    *, sandbox_name: str, leftovers: list[str], max_bytes: int,
) -> tuple[RehearsalResult, list[str]]:  # fmt: skip
    _check_name(sandbox_name)
    source = _source_of(config)
    statements, recovery = rehearsal.validate(spec, "mysql")
    server = _Server(adapter, config, context)
    removed: list[str] = []
    monitor("Checking the account", 0.05)
    _check_account(server, source, max_bytes)

    def open_copy() -> _Sandbox:
        sandbox, gone = _clone(server, source, sandbox_name, leftovers)
        removed.extend(n for n in gone if n != sandbox_name)
        copy: _Sandbox = sandbox
        return copy

    result = rehearsal.conduct(open_copy, spec, statements, recovery, contracts, monitor)
    result.notes.append(NOT_COPIED)
    if spec.transactional:
        result.notes.append("MySQL commits before and after every DDL statement.")
    return result, sorted(set(removed))
