"""Find the tables, columns and operations a SQL text refers to (sqlglot)."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError, TokenError

from dbchangelab_analysis.model import Operation
from dbchangelab_analysis.parsing import DYNAMIC

MAX_QUERY_TEXT = 4000

# Engine hint -> sqlglot dialect
DIALECTS = {
    "postgresql": "postgres",
    "mysql": "mysql",
    "sqlite": "sqlite",
    "mssql": "tsql",
    "oracle": "oracle",
}

_SQL_START = re.compile(
    r"^\s*(?:/\*.*?\*/\s*|--[^\n]*\n\s*)*"
    r"(select|insert|update|delete|with|create|alter|drop|truncate|merge|replace|upsert)\b",
    re.IGNORECASE | re.DOTALL,
)
_BRACKETS = re.compile(r"\b(?:from|join|into|update|table)\s+\[\w", re.IGNORECASE)
_BARE_TRUNCATE = re.compile(r'^\s*truncate\s+[\w."`]+(\s*,\s*[\w."`]+)*\s*;?\s*$', re.IGNORECASE)
_BARE_SELECT = re.compile(r"^\s*select\s+[^\s]+\s*;?\s*$", re.IGNORECASE)
_SQL_BODY = re.compile(r"\b(from|into|table|set|values|join|index|view)\b", re.IGNORECASE)
# Bind-parameter styles of the drivers we recognise: %s, %(name)s, $1, :name, ?, @p
_PARAMS = re.compile(r"%\((\w+)\)s|%s|\$\d+|(?<![:\w]):[A-Za-z_]\w*|\?|@\w+")

_SECRETS = re.compile(
    r"(?i)(password|passwd|pwd|secret|token|api[_-]?key)(\s*(?:=|:|\bTO\b|\bBY\b)\s*)"
    r"('[^']*'|\"[^\"]*\"|\S+)"
)
# CREATE/ALTER USER ... PASSWORD 'x', IDENTIFIED BY 'x'
_PASSWORD_LITERAL = re.compile(r"(?i)(\b(?:PASSWORD|IDENTIFIED\s+BY)\s+)('[^']*'|\"[^\"]*\")")
_URL_CREDENTIALS = re.compile(r"(\w+://[^:/\s]+:)[^@\s]+@")
# Statements sqlglot keeps as an opaque Command (e.g. ALTER TABLE ... ENABLE ROW LEVEL
# SECURITY, CREATE POLICY ... ON t, CREATE TRIGGER ... ON t): the target table is still stated
# literally, so it is taken from the text.
_IDENT = r'((?:"[^"]+"|`[^`]+`|[\w$]+)(?:\.(?:"[^"]+"|`[^`]+`|[\w$]+))?)'
_COMMAND_TARGETS = (
    re.compile(r"^\s*ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?" + _IDENT, re.IGNORECASE),
    re.compile(
        r"^\s*(?:CREATE|ALTER|DROP)\s+POLICY\s+(?:IF\s+EXISTS\s+)?\S+\s+ON\s+" + _IDENT,
        re.IGNORECASE,
    ),
    re.compile(
        r"^\s*(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:CONSTRAINT\s+)?TRIGGER|DROP\s+TRIGGER)"
        r"\s+(?:IF\s+EXISTS\s+)?\S+\s+.*?\bON\s+" + _IDENT,
        re.IGNORECASE | re.DOTALL,
    ),
    re.compile(
        r"^\s*(?:GRANT|REVOKE)\s+.*?\bON\s+(?:TABLE\s+)?" + _IDENT + r"\s+(?:TO|FROM)\b",
        re.IGNORECASE | re.DOTALL,
    ),
)
# sqlglot logs a warning for every statement it falls back on; the fallback is handled here.
logging.getLogger("sqlglot").setLevel(logging.ERROR)


def looks_like_sql(value: str) -> bool:
    match = _SQL_START.match(value)
    if not match:
        return False
    if _SQL_BODY.search(value):
        return True
    # SELECT without FROM: only expressions such as "SELECT 1" or "SELECT now()".
    keyword = match.group(1).lower()
    if keyword == "truncate":
        return bool(_BARE_TRUNCATE.match(value))
    return keyword == "select" and bool(_BARE_SELECT.match(value))


def redact(query: str) -> str:
    """Remove literal credentials that sometimes appear in query text."""
    query = _URL_CREDENTIALS.sub(r"\1***@", query)
    query = _PASSWORD_LITERAL.sub(r"\1'***'", query)
    return _SECRETS.sub(lambda m: m.group(1) + m.group(2) + "'***'", query)


def clip(query: str) -> str:
    query = redact(query.strip())
    return query if len(query) <= MAX_QUERY_TEXT else query[:MAX_QUERY_TEXT] + " …"


def digest(query: str) -> str:
    return hashlib.sha256(" ".join(query.split()).encode()).hexdigest()


@dataclass
class TableAccess:
    name: str  # as written, possibly schema-qualified
    operation: Operation
    fields: list[str] = field(default_factory=list)
    dynamic: bool = False  # the table name itself is built at runtime


@dataclass
class SqlAnalysis:
    parsed: bool
    tables: list[TableAccess] = field(default_factory=list)
    statements: int = 0
    error: str | None = None
    dynamic_table: bool = False


def _table_name(table: exp.Table) -> str:
    parts = [p for p in (table.catalog, table.db, table.name) if p]
    return ".".join(parts)


def _command_tables(stmt: exp.Expr) -> list[TableAccess]:
    sql = stmt.sql()
    for pattern in _COMMAND_TARGETS:
        match = pattern.match(sql)
        if match:
            name = match.group(1).replace('"', "").replace("`", "")
            if name.upper() in ("ALL", "SCHEMA", "DATABASE", "FUNCTION", "SEQUENCE"):
                return []
            return [TableAccess(name, Operation.DDL, dynamic=DYNAMIC in name)]
    return []


def _statement_tables(stmt: exp.Expr) -> list[TableAccess]:
    if isinstance(stmt, exp.Command):
        return _command_tables(stmt)
    if type(stmt).__name__ in ("Grant", "Revoke"):  # privileges on a table are DDL
        kind = stmt.args.get("kind")
        securable = stmt.args.get("securable")
        if (kind is None or str(kind).upper() == "TABLE") and isinstance(securable, exp.Table):
            name = _table_name(securable)
            return [TableAccess(name, Operation.DDL, dynamic=DYNAMIC in name)]
        return []
    ctes = {c.alias_or_name.lower() for c in stmt.find_all(exp.CTE)}
    tables = [t for t in stmt.find_all(exp.Table) if t.name and t.name.lower() not in ctes]
    if not tables:
        return []
    target: exp.Table | None = None
    write_op = Operation.READ
    if isinstance(stmt, (exp.Insert, exp.Update, exp.Merge)):
        write_op = Operation.WRITE
        target = stmt.this if isinstance(stmt.this, exp.Table) else stmt.this.find(exp.Table)
    elif isinstance(stmt, exp.Delete):
        write_op = Operation.DELETE
        target = stmt.this if isinstance(stmt.this, exp.Table) else stmt.find(exp.Table)
    elif isinstance(stmt, exp.TruncateTable):
        write_op = Operation.DELETE
    elif isinstance(stmt, (exp.Create, exp.Alter, exp.Drop)):
        write_op = Operation.DDL
        target = stmt.find(exp.Table)
    aliases: dict[str, str] = {}
    for t in tables:
        name = _table_name(t)
        aliases[t.alias_or_name.lower()] = name
        aliases[t.name.lower()] = name
    names = list(dict.fromkeys(_table_name(t) for t in tables))
    access: dict[tuple[str, Operation], TableAccess] = {}
    target_name = _table_name(target) if target is not None else None
    for t in tables:
        name = _table_name(t)
        if (
            isinstance(stmt, exp.TruncateTable)
            or (write_op in (Operation.DDL,) and target_name is None)
            or (target_name is not None and name == target_name and t is target)
        ):
            op = write_op
        else:
            op = Operation.READ
        key = (name, op)
        if key not in access:
            access[key] = TableAccess(name, op, dynamic=DYNAMIC in name)
    # Columns: qualified ones by alias; unqualified ones only when one table is referenced.
    for col in stmt.find_all(exp.Column):
        if not col.name or col.name == DYNAMIC or isinstance(col.this, exp.Star):
            continue
        owner = (
            aliases.get(col.table.lower()) if col.table else (names[0] if len(names) == 1 else None)
        )
        if owner is None:
            continue
        for acc in access.values():
            if acc.name == owner and col.name not in acc.fields:
                acc.fields.append(col.name)
    # Columns listed in INSERT (...) belong to the write target.
    if isinstance(stmt, exp.Insert) and isinstance(stmt.this, exp.Schema):
        for ident in stmt.this.expressions:
            for acc in access.values():
                if acc.name == target_name and acc.operation == Operation.WRITE:
                    name = ident.name if hasattr(ident, "name") else str(ident)
                    if name and name not in acc.fields:
                        acc.fields.append(name)
    return list(access.values())


def analyze(query: str, engine: str | None = None) -> SqlAnalysis:
    """Parse ``query`` (which may contain several statements)."""
    normalised = _PARAMS.sub(lambda m: "NULL", query) if engine != "sqlite-raw" else query
    dialects: list[str | None] = [DIALECTS[engine]] if engine in DIALECTS else []
    if "`" in query:  # only MySQL quotes names this way
        dialects.append("mysql")
    if _BRACKETS.search(query):  # only SQL Server and SQLite quote names this way
        dialects.append("tsql")
    dialects.append(None)  # generic fallback
    # "UPDATE t SET " + strings.Join(assignments, ", "): keep the statement parseable.
    last_error = None
    for dialect in dict.fromkeys(dialects):
        try:
            statements = [s for s in sqlglot.parse(normalised, read=dialect) if s is not None]
        except (ParseError, TokenError) as exc:
            last_error = str(exc).splitlines()[0][:300]
            continue
        result = SqlAnalysis(parsed=True, statements=len(statements))
        for stmt in statements:
            for acc in _statement_tables(stmt):
                if acc.dynamic:
                    result.dynamic_table = True
                    continue
                result.tables.append(acc)
        return result
    return SqlAnalysis(parsed=False, error=last_error)
