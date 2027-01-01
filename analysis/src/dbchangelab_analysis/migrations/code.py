"""What the readers of Rails, Laravel, Doctrine and Entity Framework migrations share."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis.migrations.lexer import statements
from dbchangelab_analysis.migrations.model import DefaultKind, MigrationOperation, OpKind
from dbchangelab_analysis.migrations.sql import classify_default, parse_sql_script
from dbchangelab_analysis.parsing import StringValue


class NotStatic(Exception):
    """A name or option is only known when the migration runs."""


Strings = Callable[[Node | None], StringValue | None]


def sql_default(text: str | None) -> DefaultKind:
    """The kind of default a SQL expression gives; the expression itself is not kept."""
    if text is None:
        return "expression"
    found = statements(text)
    return classify_default(found[0]) if found else "constant"


def sized(base: str, *args: int | None) -> str:
    given = [str(a) for a in args if a is not None]
    return f"{base}({','.join(given)})" if given else base


class Recorder:
    def __init__(self, strings: Strings, in_transaction: bool | None) -> None:
        self.strings = strings
        self.ops: list[MigrationOperation] = []
        self.in_transaction = in_transaction
        self.conditional = False

    def add(self, kind: OpKind, node: Node, **fields: Any) -> MigrationOperation:
        op = MigrationOperation(
            kind=kind, line=node.start_point[0] + 1,
            **{"in_transaction": self.in_transaction, "conditional": self.conditional, **fields},
        )  # fmt: skip
        self.ops.append(op)
        return op

    def opaque(self, node: Node, note: str) -> None:
        self.add(OpKind.OPAQUE, node, note=note)

    @contextmanager
    def maybe(self) -> Iterator[None]:
        """Statements that run only on some paths."""
        before, self.conditional = self.conditional, True
        try:
            yield
        finally:
            self.conditional = before

    def text(self, node: Node | None) -> str | None:
        """A string that is completely known, or None."""
        value = self.strings(node)
        return value.value if value is not None and not value.dynamic else None

    def name(self, node: Node | None) -> str:
        value = self.text(node)
        if not value:
            raise NotStatic
        return value

    def sql(self, call: Node, query: Node | None, in_transaction: bool | None = None) -> None:
        text = self.text(query)
        if text is None:
            self.opaque(call, "SQL is built at runtime")
            return
        # A string on one line starts on its own line; a block of text on the one after.
        assert query is not None
        for op in parse_sql_script(text).operations:
            op.line = min(query.start_point[0] + op.line, call.end_point[0] + 1)
            op.in_transaction = self.in_transaction if in_transaction is None else in_transaction
            op.conditional = self.conditional
            self.ops.append(op)
