"""What an operation does while it runs, per engine: locks, table scans and rewrites.

These rules describe PostgreSQL 13-17, MySQL 8.0/8.4 and MariaDB 10.11/11.4 (InnoDB),
and SQLite. The tests (``test_change_behaviour.py``) execute the statements
against real servers and compare the locks, rewrites, online-DDL algorithms and failures with
what is stated here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from dbchangelab_analysis.migrations import MigrationOperation, OpKind

from app.changes.types import (
    SqlType,
    TypeChange,
    classify_change,
    parse_type,
    postgres_keeps_storage,
)

Work = Literal["metadata", "scan", "rewrite", "index_build", "rows", "none", "unknown"]


@dataclass(frozen=True)
class Behaviour:
    work: Work  # what grows with the table
    lock: str | None  # engine's name for the lock held while working
    blocks_reads: bool
    blocks_writes: bool
    algorithm: str | None = None  # online DDL: INSTANT, NOCOPY (MariaDB), INPLACE or COPY
    note: str | None = None


@dataclass(frozen=True)
class Context:
    engine: str  # postgresql, mysql, mariadb, sqlite
    version: tuple[int, ...]  # () when unknown
    old_type: SqlType | None = None
    old_nullable: bool | None = None
    charset_bytes: int = 4  # bytes per character (MySQL VARCHAR length-byte class)


def parse_version(text: str | None) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in (text or "").split("."):
        digits = ""
        for ch in piece:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
        if digits != piece:
            break
    return tuple(parts)


# -- PostgreSQL -----------------------------------------------------------------------------
_AE = "ACCESS EXCLUSIVE"


def _pg(work: Work, lock: str = _AE, note: str | None = None) -> Behaviour:
    return Behaviour(
        work,
        lock,
        blocks_reads=lock == _AE,
        blocks_writes=lock in (_AE, "SHARE", "SHARE ROW EXCLUSIVE"),
        note=note,
    )


def _postgresql(op: MigrationOperation, ctx: Context) -> Behaviour | None:
    k = op.kind
    if k is OpKind.ADD_COLUMN:
        if op.default == "volatile" or op.generated in ("serial", "identity", "stored"):
            return _pg("rewrite", note="Each existing row needs its own value.")
        if op.default == "expression":
            return _pg("unknown", note="A volatile default expression rewrites the table.")
        if op.unique or op.constraint == "primary_key":
            return _pg("index_build")
        return _pg("metadata")
    if k is OpKind.ALTER_COLUMN_TYPE:
        new = parse_type(op.type)
        if ctx.old_type is None or new is None:
            return _pg("unknown", note="The current type is not known.")
        if op.using_expression or not postgres_keeps_storage(ctx.old_type, new):
            return _pg("rewrite", note="The table and its indexes are rewritten.")
        return _pg("metadata")
    if k is OpKind.SET_NOT_NULL:
        return _pg("scan")
    if k is OpKind.ALTER_COLUMN:  # a framework's full redefinition, sent as several statements
        new = parse_type(op.type)
        if op.type is not None and (ctx.old_type is None or new is None):
            return _pg("unknown", note="The current type is not known.")
        if ctx.old_type and new and not postgres_keeps_storage(ctx.old_type, new):
            return _pg("rewrite", note="The table and its indexes are rewritten.")
        return _pg("scan" if op.nullable is False and ctx.old_nullable is not False else "metadata")
    if k is OpKind.CREATE_INDEX:
        if op.concurrently:
            return _pg("index_build", "SHARE UPDATE EXCLUSIVE")
        return _pg("index_build", "SHARE")
    if k is OpKind.DROP_INDEX:
        return _pg("metadata", "SHARE UPDATE EXCLUSIVE" if op.concurrently else _AE)
    if k is OpKind.ADD_CONSTRAINT:
        if op.constraint == "foreign_key":
            return _pg("metadata" if op.not_valid else "scan", "SHARE ROW EXCLUSIVE")
        if op.constraint == "check":
            return _pg("metadata" if op.not_valid else "scan")
        return _pg("metadata" if op.using_index else "index_build")
    if k is OpKind.VALIDATE_CONSTRAINT:
        return _pg("scan", "SHARE UPDATE EXCLUSIVE")
    if k in (OpKind.DATA_UPDATE, OpKind.DATA_DELETE):
        return _pg("rows", "ROW EXCLUSIVE", note="Updated rows stay locked until commit.")
    if k is OpKind.REBUILD_TABLE:
        return _pg("rewrite")
    if k in (
        OpKind.DROP_TABLE, OpKind.RENAME_TABLE, OpKind.TRUNCATE_TABLE, OpKind.DROP_COLUMN,
        OpKind.RENAME_COLUMN, OpKind.DROP_NOT_NULL, OpKind.SET_DEFAULT, OpKind.DROP_DEFAULT,
        OpKind.DROP_CONSTRAINT,
    ):  # fmt: skip
        return _pg("metadata")
    return None


# -- MySQL ----------------------------------------------------------------------------------
def _my(algorithm: str, work: Work, *, dml: bool = True, note: str | None = None) -> Behaviour:
    return Behaviour(
        work,
        "metadata lock (brief)" if dml else "SHARED (writes wait)",
        blocks_reads=False,
        blocks_writes=not dml,
        algorithm=algorithm,
        note=note,
    )


def _mysql_type_change(ctx: Context, new: SqlType | None) -> Behaviour:
    old = ctx.old_type
    if old is None or new is None:
        return Behaviour("unknown", None, False, True, note="The current type is not known.")
    if (
        old.base == new.base == "varchar"
        and classify_change(old, new) is TypeChange.WIDENING
        and old.args
        and new.args
        # The length prefix is 1 byte up to 255 bytes, 2 bytes above; it cannot grow in place.
        and (old.args[0] * ctx.charset_bytes <= 255) == (new.args[0] * ctx.charset_bytes <= 255)
    ):
        return _my("INPLACE", "metadata")
    return _my("COPY", "rewrite", dml=False)


def _mysql(op: MigrationOperation, ctx: Context) -> Behaviour | None:
    k = op.kind
    since = ctx.version or (8, 4)
    if k is OpKind.ADD_COLUMN:
        if op.generated == "stored":
            return _my("COPY", "rewrite", dml=False)
        if op.generated == "auto_increment":
            return _my("INPLACE", "rewrite", dml=False)
        if op.default in ("volatile", "expression"):
            return _my("COPY", "rewrite", dml=False)
        if op.unique or op.constraint == "primary_key":
            return _my("INPLACE", "index_build")
        return _my("INSTANT" if since >= (8, 0, 12) else "INPLACE", "metadata")
    if k is OpKind.DROP_COLUMN:
        return _my("INSTANT", "metadata") if since >= (8, 0, 29) else _my("INPLACE", "rewrite")
    if k is OpKind.RENAME_COLUMN:
        return _my("INSTANT" if since >= (8, 0, 28) else "INPLACE", "metadata")
    if k in (OpKind.RENAME_TABLE, OpKind.SET_DEFAULT, OpKind.DROP_DEFAULT):
        return _my("INSTANT", "metadata")
    if k in (OpKind.ALTER_COLUMN, OpKind.ALTER_COLUMN_TYPE):
        new = parse_type(op.type)
        if ctx.old_type is None:
            return _mysql_type_change(ctx, new)
        if new is not None and new != ctx.old_type:
            return _mysql_type_change(ctx, new)
        if op.nullable is not None and op.nullable != ctx.old_nullable:
            return _my("INPLACE", "rewrite", note="The table is rebuilt; writes continue.")
        return _my("INPLACE", "metadata")
    if k in (OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL):
        return _my("INPLACE", "rewrite", note="The table is rebuilt; writes continue.")
    if k is OpKind.CREATE_INDEX:
        return _my("INPLACE", "index_build")
    if k is OpKind.DROP_INDEX:
        return _my("INPLACE", "metadata")
    if k is OpKind.ADD_CONSTRAINT:
        if op.constraint == "unique":
            return _my("INPLACE", "index_build")
        if op.constraint == "primary_key":
            return _my("INPLACE", "rewrite")
        return _my("COPY", "rewrite", dml=False)  # foreign key (with checks on), CHECK
    if k is OpKind.DROP_CONSTRAINT:
        if op.constraint == "primary_key":
            return _my("COPY", "rewrite", dml=False)
        if op.constraint == "unknown":
            return Behaviour("unknown", None, False, False, note="Constraint type not known.")
        return _my("INPLACE", "metadata")
    if k is OpKind.REBUILD_TABLE:
        return _my("COPY", "rewrite", dml=False)
    if k in (OpKind.DROP_TABLE, OpKind.TRUNCATE_TABLE):
        return Behaviour("metadata", "exclusive metadata lock", True, True)
    if k in (OpKind.DATA_UPDATE, OpKind.DATA_DELETE):
        return Behaviour("rows", "row locks", False, False, note="Rows stay locked until commit.")
    return None


# -- MariaDB --------------------------------------------------------------------------------
def _maria_type_change(ctx: Context, new: SqlType | None, copy: Behaviour) -> Behaviour:
    old = ctx.old_type
    if old is None or new is None:
        return Behaviour("unknown", None, False, True, note="The current type is not known.")
    if (
        old.base == new.base == "varchar"
        and classify_change(old, new) is TypeChange.WIDENING
        and old.args
        and new.args
    ):
        before, after = (t.args[0] * ctx.charset_bytes for t in (old, new))
        # Only values of 128 to 255 bytes are stored differently once longer ones are allowed.
        if before <= 127 or before > 255 or after <= 255:
            return _my("INSTANT", "metadata")
    return copy


def _mariadb(op: MigrationOperation, ctx: Context) -> Behaviour | None:
    k = op.kind
    # From 11.2 a copying ALTER lets writes continue; an unknown version is taken as older.
    copy = _my("COPY", "rewrite", dml=ctx.version >= (11, 2))
    rebuild = _my("INPLACE", "rewrite", note="The table is rebuilt; writes continue.")
    if k is OpKind.ADD_COLUMN:
        if op.generated == "auto_increment":
            return _my("INPLACE", "rewrite", dml=False)
        if op.generated == "stored" or op.default == "volatile":
            return copy
        if op.default == "expression":
            return Behaviour(
                "unknown", None, False, True, note="A volatile default expression copies the table."
            )
        if op.unique or op.constraint == "primary_key":
            return _my("INPLACE", "index_build")
        return _my("INSTANT", "metadata")
    if k is OpKind.DROP_COLUMN:
        return _my("INSTANT", "metadata", note="NOCOPY instead when the column is indexed.")
    if k in (OpKind.RENAME_COLUMN, OpKind.RENAME_TABLE, OpKind.SET_DEFAULT, OpKind.DROP_DEFAULT):
        return _my("INSTANT", "metadata")
    if k in (OpKind.ALTER_COLUMN, OpKind.ALTER_COLUMN_TYPE):
        new = parse_type(op.type)
        if ctx.old_type is None or (new is not None and new != ctx.old_type):
            return _maria_type_change(ctx, new, copy)
        if op.nullable is not None and op.nullable != ctx.old_nullable:
            return rebuild
        return _my("INSTANT", "metadata")
    if k in (OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL, OpKind.REBUILD_TABLE):
        return rebuild
    if k is OpKind.CREATE_INDEX:
        return _my("NOCOPY", "index_build")
    if k is OpKind.DROP_INDEX:
        return _my("NOCOPY", "metadata")
    if k is OpKind.ADD_CONSTRAINT:
        if op.constraint == "unique":
            return _my("NOCOPY", "index_build")
        return _my("INPLACE", "rewrite") if op.constraint == "primary_key" else copy
    if k is OpKind.DROP_CONSTRAINT:
        if op.constraint == "primary_key":
            return copy
        if op.constraint in ("foreign_key", "check"):
            return _my("INSTANT", "metadata")
        return _my("NOCOPY", "metadata")  # a unique key; anything else is cheaper still
    return _mysql(op, ctx)  # dropping, truncating and changing rows are the same


# -- SQLite ---------------------------------------------------------------------------------
_SQLITE_UNSUPPORTED = {
    OpKind.ALTER_COLUMN, OpKind.ALTER_COLUMN_TYPE, OpKind.SET_DEFAULT, OpKind.DROP_DEFAULT,
    OpKind.VALIDATE_CONSTRAINT, OpKind.TRUNCATE_TABLE,
}  # fmt: skip
# Added in SQLite 3.53: SET/DROP NOT NULL, adding a CHECK and dropping a named constraint.
_SQLITE_353 = {
    OpKind.SET_NOT_NULL, OpKind.DROP_NOT_NULL, OpKind.ADD_CONSTRAINT, OpKind.DROP_CONSTRAINT,
}  # fmt: skip


def sqlite_rejects(op: MigrationOperation, version: tuple[int, ...]) -> str | None:
    """Why SQLite would refuse the statement, if it would. An unknown version is treated
    as older than 3.53."""
    rebuild = "the table has to be rebuilt."
    if op.kind in _SQLITE_UNSUPPORTED:
        return f"SQLite has no such statement; {rebuild}"
    if op.kind in _SQLITE_353:
        if op.kind is OpKind.ADD_CONSTRAINT and op.constraint != "check":
            return f"SQLite cannot add this constraint to a table; {rebuild}"
        if version < (3, 53):
            return f"SQLite supports this only from 3.53; on older versions {rebuild}"
    if op.concurrently:
        return "SQLite has no CONCURRENTLY."
    if op.kind is OpKind.ADD_COLUMN:
        if op.unique or op.constraint == "primary_key":
            return "SQLite cannot add a UNIQUE or PRIMARY KEY column."
        if op.nullable is False and op.default in (None, "null"):
            return "SQLite requires a non-null default to add a NOT NULL column."
        if op.generated == "stored":
            return "SQLite cannot add a STORED generated column."
    return None


def _sqlite(op: MigrationOperation, ctx: Context) -> Behaviour | None:
    def lite(work: Work) -> Behaviour:
        return Behaviour(work, "database write lock", False, True)

    if op.kind is OpKind.DROP_COLUMN:
        return lite("rewrite")
    if op.kind in _SQLITE_353:
        if sqlite_rejects(op, ctx.version):
            return None
        scans = op.kind in (OpKind.SET_NOT_NULL, OpKind.ADD_CONSTRAINT)
        return lite("scan" if scans else "metadata")
    if op.kind is OpKind.CREATE_INDEX:
        return lite("index_build")
    if op.kind in (OpKind.DATA_UPDATE, OpKind.DATA_DELETE):
        return lite("rows")
    if op.kind in (
        OpKind.ADD_COLUMN, OpKind.RENAME_COLUMN, OpKind.RENAME_TABLE, OpKind.DROP_TABLE,
        OpKind.DROP_INDEX,
    ):  # fmt: skip
        return lite("metadata")
    return None


SUPPORTED_ENGINES = {
    "postgresql": _postgresql,
    "mysql": _mysql,
    "mariadb": _mariadb,
    "sqlite": _sqlite,
}


def behaviour(op: MigrationOperation, ctx: Context) -> Behaviour | None:
    """None when the operation takes no table lock of interest (or the engine is not
    supported)."""
    rules = SUPPORTED_ENGINES.get(ctx.engine)
    return rules(op, ctx) if rules else None
