"""Made-up rows for one table of a disposable copy.

Values are derived from a row number: nothing is read from real rows except the keys that a
foreign key points to. Columns with a default, identity or generated value are left to the
database. What cannot be generated is said, and nothing is guessed around it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel, ConfigDict, Field

MAX_GENERATED_ROWS = 1_000_000
BATCH_ROWS = 100_000


class GenerateRows(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table: str = Field(pattern=r"^[^\x00.`\"]{1,128}(\.[^\x00.`\"]{1,128})?$")
    rows: int = Field(ge=1, le=MAX_GENERATED_ROWS)


@dataclass
class Column:
    name: str
    type: str  # the engine's type name, lower case
    nullable: bool
    automatic: bool = False  # has a default, identity or generated value
    unique: bool = False  # alone or as part of a unique key
    max_length: int | None = None
    digits: int | None = None  # digits before the point
    choice: str | None = None  # first value of an enum
    references: tuple[str, str] | None = None  # quoted table, quoted column


class Generating(Protocol):
    dialect: str

    def columns(self, table: str) -> tuple[str, list[Column]]:
        """The quoted table name and its columns; no columns when there is no such table."""

    def execute(self, statement: str) -> None: ...
    def scalar(self, sql: str) -> Any: ...


class CannotGenerate(Exception):
    pass


_WHOLE = {"smallint": 30_000, "tinyint": 100, "int": 2**31, "integer": 2**31, "bigint": 2**62,
          "mediumint": 8_000_000}  # fmt: skip
_FRACTION = ("numeric", "decimal", "real", "double", "float")
_TEXT = ("char", "text", "clob")


def quote(name: str, dialect: str) -> str:
    mark = "`" if dialect == "mysql" else '"'
    return mark + name.replace(mark, mark * 2) + mark


def _numbers(rows: int) -> str:
    """0 .. rows-1 as column n, in SQL that every supported engine accepts."""
    digit = " UNION ALL ".join(f"SELECT {i}{' AS d' if i == 0 else ''}" for i in range(10))
    places = max(1, len(str(rows - 1)))
    sources = ", ".join(f"({digit}) d{i}" for i in range(places))
    total = " + ".join(f"d{i}.d * {10**i}" for i in range(places))
    return f"SELECT n FROM (SELECT {total} AS n FROM {sources}) x WHERE n < {rows}"  # noqa: S608


def _value(column: Column, dialect: str, start: int) -> str:
    """The SQL expression for one column, over the row number ``s.n``."""
    kind = column.type.split("(")[0].strip()
    n = f"(s.n + {start})"
    text_n = f"CONCAT('g', {n})" if dialect == "mysql" else f"('g' || {n})"
    if kind == "enum" and column.choice is not None:
        return "'" + column.choice.replace("'", "''") + "'"
    if kind in _WHOLE or kind.startswith("int"):
        limit = _WHOLE.get(kind, 2**31)
        return n if column.unique else f"({n} % {min(limit, 1000)})"
    if kind.startswith(_FRACTION):
        limit = 10 ** min(column.digits, 9) if column.digits is not None else 1000
        return f"({n} % {max(limit, 1)})"
    if "bool" in kind:
        return f"({n} % 2 = 0)" if dialect == "postgres" else f"({n} % 2)"
    if kind.startswith("timestamp") or kind in ("datetime", "date"):
        step = n if column.unique else f"({n} % 1000)"
        if dialect == "postgres":
            unit = "day" if kind == "date" else "minute"
            return f"(TIMESTAMP '2020-01-01' + {step} * INTERVAL '1 {unit}')"
        if dialect == "mysql":
            unit = "DAY" if kind == "date" else "MINUTE"
            return f"DATE_ADD('2020-01-01', INTERVAL {step} {unit})"
        function, sqlite_unit = ("date", "days") if kind == "date" else ("datetime", "minutes")
        return f"{function}('2020-01-01', '+' || {step} || ' {sqlite_unit}')"
    if kind == "uuid":
        return f"CAST(md5(CAST({n} AS text)) AS uuid)" if dialect == "postgres" else "UUID()"
    if kind in ("json", "jsonb"):
        return "'{}'"
    if any(part in kind for part in _TEXT) or kind in ("", "uniqueidentifier"):
        if column.max_length:
            if dialect == "mysql":
                return f"RIGHT({text_n}, {column.max_length})"
            if dialect == "postgres":
                return f"right({text_n}, {column.max_length})"
            return f"substr({text_n}, -{column.max_length})"
        return text_n
    if column.nullable:
        return "NULL"
    raise CannotGenerate(f"column {column.name} has type {column.type}, which is not generated")


def insert_statements(session: Generating, request: GenerateRows) -> list[str]:
    dialect = session.dialect
    table, columns = session.columns(request.table)
    if not columns:
        raise CannotGenerate("there is no such table")
    names: list[str] = []
    values: list[str] = []
    joins: list[str] = []
    existing = int(session.scalar(f"SELECT COUNT(*) FROM {table}"))  # noqa: S608
    for column in columns:
        if column.automatic:
            continue
        name = quote(column.name, dialect)
        if column.references:
            parent, key = column.references
            count = int(
                session.scalar(f"SELECT COUNT(*) FROM {parent} WHERE {key} IS NOT NULL")  # noqa: S608
            )
            if count == 0:
                if not column.nullable:
                    raise CannotGenerate(f"column {column.name} points to an empty table")
                value = "NULL"
            else:
                alias = f"p{len(joins)}"
                joins.append(
                    f" JOIN (SELECT {key} AS v, ROW_NUMBER() OVER (ORDER BY {key}) - 1 AS r "  # noqa: S608
                    f"FROM {parent} WHERE {key} IS NOT NULL) {alias} "
                    f"ON {alias}.r = s.n % {count}"
                )
                value = f"{alias}.v"
        else:
            # Past what is there, so that new keys do not meet old ones.
            start = existing + 1
            if column.unique and column.type.split("(")[0] in (*_WHOLE, "numeric", "decimal"):
                highest = session.scalar(f"SELECT MAX({name}) FROM {table}")  # noqa: S608
                start = int(highest or 0) + 1
            value = _value(column, dialect, start)
        names.append(name)
        values.append(value)
    if not names:
        raise CannotGenerate("every column has a default: there is nothing to vary")
    statements = []
    for first in range(0, request.rows, BATCH_ROWS):
        size = min(BATCH_ROWS, request.rows - first)
        numbers = f"SELECT n + {first} AS n FROM ({_numbers(size)}) b"  # noqa: S608
        statements.append(
            f"INSERT INTO {table} ({', '.join(names)}) "  # noqa: S608
            f"SELECT {', '.join(values)} FROM ({numbers}) s{''.join(joins)}"
        )
    return statements
