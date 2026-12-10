"""Client-side read-only guard for SQL engines.

Defence in depth on top of server-enforced read-only sessions: statements are
parsed (sqlglot, engine dialect) and anything that is not a plain query is
refused before it reaches the database. Functions with side effects cannot be
detected statically; the server-side read-only session covers those.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from dbchangelab_connectors.sdk.errors import ReadOnlyViolation

_FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Merge,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Into,
    exp.Lock,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Set,
    exp.Use,
    exp.Grant,
    exp.TruncateTable,
    exp.Copy,
    exp.LoadData,
)
_ALLOWED_ROOTS: tuple[type, ...] = (exp.Query, exp.Describe)


def assert_read_only_sql(sql: str, dialect: str) -> None:
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except ParseError as exc:
        raise ReadOnlyViolation("statement could not be parsed; refusing to run it") from exc
    if not statements:
        raise ReadOnlyViolation("empty statement")
    if len(statements) > 1:
        raise ReadOnlyViolation("multiple statements are not allowed")
    stmt = statements[0]
    if not isinstance(stmt, _ALLOWED_ROOTS):
        raise ReadOnlyViolation(f"only read queries are allowed (got {stmt.key.upper()})")
    for node in stmt.walk():
        if isinstance(node, _FORBIDDEN_NODES):
            raise ReadOnlyViolation(
                f"statement contains a forbidden operation ({node.key.upper()})"
            )
