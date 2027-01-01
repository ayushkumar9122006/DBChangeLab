"""Parse SQL migration scripts (PostgreSQL, MySQL, SQLite DDL) into change operations.

A hand-written reader of the DDL forms it knows. Anything else becomes an ``opaque``
operation, so a migration is never reported as fully analysed when part of it was not.
"""

from __future__ import annotations

import itertools
from typing import Any

from dbchangelab_analysis.migrations.lexer import Token, statements
from dbchangelab_analysis.migrations.model import (
    ConstraintKind,
    DefaultKind,
    MigrationOperation,
    OpKind,
    Script,
)

MAX_STATEMENTS = 2000
VOLATILE_FUNCTIONS = {
    "random", "rand", "gen_random_uuid", "uuid_generate_v1", "uuid_generate_v4", "uuid",
    "clock_timestamp", "timeofday", "nextval", "sysdate",
}  # fmt: skip
STABLE_DEFAULTS = {
    "now", "current_timestamp", "current_date", "current_time", "localtime", "localtimestamp",
    "current_user", "transaction_timestamp", "statement_timestamp",
}  # fmt: skip
# Words that end a column's type or default expression.
_COLUMN_STOP = {
    "NOT", "NULL", "DEFAULT", "PRIMARY", "UNIQUE", "REFERENCES", "CHECK", "CONSTRAINT",
    "GENERATED", "COLLATE", "AUTO_INCREMENT", "AUTOINCREMENT", "COMMENT", "FIRST", "AFTER",
    "AS", "ON", "DEFERRABLE", "KEY", "VIRTUAL", "STORED", "USING", "INVISIBLE", "VISIBLE",
}  # fmt: skip


class _Unknown(Exception):
    pass


class _Cursor:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.i = 0

    @property
    def done(self) -> bool:
        return self.i >= len(self.tokens)

    def peek(self, offset: int = 0) -> str:
        j = self.i + offset
        return self.tokens[j].upper if j < len(self.tokens) else ""

    def next(self) -> Token:
        if self.done:
            raise _Unknown
        token = self.tokens[self.i]
        self.i += 1
        return token

    def accept(self, *words: str) -> bool:
        """Consume the words if they come next, in order."""
        if all(self.peek(n) == w for n, w in enumerate(words)):
            self.i += len(words)
            return True
        return False

    def expect(self, *words: str) -> None:
        if not self.accept(*words):
            raise _Unknown

    def ident(self) -> str:
        """A possibly qualified name."""
        token = self.next()
        if token.kind not in ("word", "quoted"):
            raise _Unknown
        parts = [token.name]
        while self.peek() == ".":
            self.i += 1
            parts.append(self.next().name)
        return ".".join(parts)

    def group(self) -> list[Token]:
        """The tokens inside the parentheses that come next."""
        self.expect("(")
        depth = 1
        inner: list[Token] = []
        while True:
            token = self.next()
            if token.upper == "(":
                depth += 1
            elif token.upper == ")":
                depth -= 1
                if depth == 0:
                    return inner
            inner.append(token)

    def rest(self) -> list[Token]:
        tokens = self.tokens[self.i :]
        self.i = len(self.tokens)
        return tokens


def split_commas(tokens: list[Token]) -> list[list[Token]]:
    parts: list[list[Token]] = [[]]
    depth = 0
    for token in tokens:
        if token.upper in ("(", "["):
            depth += 1
        elif token.upper in (")", "]"):
            depth -= 1
        if token.upper == "," and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token)
    return [p for p in parts if p]


def _column_names(group: list[Token]) -> list[str]:
    """Column names of an index or key list; expressions are kept out."""
    names = []
    for part in split_commas(group):
        head = part[0]
        is_call = len(part) > 1 and part[1].upper == "(" and part[2:3][0].kind != "number"
        if head.kind in ("word", "quoted") and not is_call:
            names.append(head.name)
    return names


def classify_default(tokens: list[Token]) -> DefaultKind:
    words = [t.text.lower() for t in tokens if t.kind == "word"]
    calls = {
        t.text.lower()
        for i, t in enumerate(tokens[:-1])
        if t.kind == "word" and tokens[i + 1].upper == "("
    }
    if calls & VOLATILE_FUNCTIONS:
        return "volatile"
    if words == ["null"]:
        return "null"
    if calls - STABLE_DEFAULTS:
        return "expression"
    return "constant"


def _render_type(tokens: list[Token]) -> str:
    out = ""
    for token in tokens:
        text = token.name if token.kind == "quoted" else token.text
        if token.kind == "word":
            text = text.lower()
        if out and token.upper not in ("(", ")", ",", "[", "]", ".") and out[-1] not in "([,.":
            out += " "
        out += text
    return out


def _expression(c: _Cursor) -> list[Token]:
    """Tokens of an expression: up to the next column-constraint word outside parentheses."""
    out: list[Token] = []
    depth = 0
    while not c.done:
        word = c.peek()
        if depth == 0 and out and word in _COLUMN_STOP:
            break
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
        out.append(c.next())
    return out


def column_definition(c: _Cursor, op: MigrationOperation) -> None:
    """Type and column constraints, filled into ``op``."""
    type_tokens: list[Token] = []
    depth = 0
    while not c.done:
        word = c.peek()
        if depth == 0 and word in _COLUMN_STOP:
            break
        depth += (word == "(") - (word == ")")
        type_tokens.append(c.next())
    op.type = _render_type(type_tokens) or None
    if op.type and op.type.split("(")[0] in ("serial", "bigserial", "smallserial"):
        op.generated, op.nullable = "serial", False
    while not c.done:
        if c.accept("NOT", "NULL"):
            op.nullable = False
        elif c.accept("NOT"):
            c.next()  # NOT DEFERRABLE, NOT VALID ...
        elif c.accept("NULL"):
            op.nullable = True
        elif c.accept("DEFAULT"):
            op.default = classify_default(_expression(c))
        elif c.accept("PRIMARY", "KEY"):
            op.constraint, op.nullable = "primary_key", False
        elif c.accept("UNIQUE"):
            c.accept("KEY")
            op.unique = True
        elif c.accept("REFERENCES"):
            op.ref_table = c.ident()
            if c.peek() == "(":
                c.group()
        elif c.accept("CHECK"):
            c.group()
            op.note = "has a CHECK constraint"
        elif c.accept("AUTO_INCREMENT") or c.accept("AUTOINCREMENT"):
            op.generated = "auto_increment"
        elif c.accept("GENERATED"):
            c.accept("ALWAYS") or c.accept("BY", "DEFAULT")
            c.expect("AS")
            if c.accept("IDENTITY"):
                op.generated = "identity"
                if c.peek() == "(":
                    c.group()
            else:
                c.group()
                op.generated = "virtual" if c.peek() != "STORED" else "stored"
                c.accept("STORED") or c.accept("VIRTUAL")
        elif c.accept("AS"):
            c.group()
            op.generated = "stored" if c.accept("STORED") else "virtual"
        else:
            c.next()
    if op.nullable is None:
        op.nullable = True


def _table_constraint(c: _Cursor, op: MigrationOperation) -> bool:
    """A table constraint at the cursor, filled into ``op``."""
    if c.accept("CONSTRAINT") and c.peek() not in ("PRIMARY", "UNIQUE", "FOREIGN", "CHECK"):
        op.name = c.ident()
    kind: ConstraintKind
    if c.accept("PRIMARY", "KEY"):
        kind = "primary_key"
    elif c.accept("UNIQUE"):
        c.accept("KEY") or c.accept("INDEX")
        kind = "unique"
    elif c.accept("FOREIGN", "KEY"):
        kind = "foreign_key"
    elif c.accept("CHECK"):
        kind = "check"
    elif c.accept("EXCLUDE"):
        kind = "exclusion"
    else:
        return False
    op.constraint = kind
    if c.accept("USING", "INDEX"):
        op.using_index = True
        op.name = op.name or c.ident()
    elif c.accept("USING"):
        c.next()
    if not c.done and c.peek() != "(" and kind in ("unique", "foreign_key"):
        op.name = op.name or c.ident()  # MySQL: UNIQUE KEY name (...)
    if c.peek() == "(":
        group = c.group()
        if kind != "check":
            op.columns = _column_names(group)
    if c.accept("REFERENCES"):
        op.ref_table = c.ident()
    words = [t.upper for t in c.rest()]
    op.not_valid = any(a == "NOT" and b == "VALID" for a, b in itertools.pairwise(words))
    return True


class _Parser:
    def __init__(self, tokens: list[Token], in_transaction: bool | None) -> None:
        self.c = _Cursor(tokens)
        self.line = tokens[0].line
        self.in_transaction = in_transaction
        self.ops: list[MigrationOperation] = []

    def add(self, kind: OpKind, **fields: Any) -> MigrationOperation:
        op = MigrationOperation(
            kind=kind, line=self.line, in_transaction=self.in_transaction, **fields
        )
        self.ops.append(op)
        return op

    def parse(self) -> None:
        c = self.c
        if c.accept("ALTER", "TABLE"):
            self.alter_table()
        elif c.accept("ALTER", "INDEX"):
            missing_ok = c.accept("IF", "EXISTS")
            name = c.ident()
            c.expect("RENAME", "TO")
            self.add(OpKind.ALTER_OBJECT, object_type="index", name=name, new_name=c.ident(),
                     if_exists=missing_ok)  # fmt: skip
        elif c.accept("CREATE"):
            self.create()
        elif c.accept("DROP"):
            self.drop()
        elif c.accept("TRUNCATE"):
            c.accept("TABLE")
            c.accept("ONLY")
            self.name_list(OpKind.TRUNCATE_TABLE)
        elif c.accept("RENAME", "TABLE"):
            while True:
                old = c.ident()
                c.expect("TO")
                self.add(OpKind.RENAME_TABLE, table=old, new_name=c.ident())
                if not c.accept(","):
                    break
        elif c.accept("UPDATE"):
            c.accept("ONLY")
            table = c.ident()
            self.add(OpKind.DATA_UPDATE, table=table, has_where=self._has_where())
        elif c.accept("DELETE", "FROM"):
            c.accept("ONLY")
            table = c.ident()
            self.add(OpKind.DATA_DELETE, table=table, has_where=self._has_where())
        elif c.accept("INSERT") or c.accept("REPLACE"):
            c.accept("IGNORE")
            c.expect("INTO")
            self.add(OpKind.DATA_INSERT, table=c.ident())
        elif c.peek() in ("BEGIN", "COMMIT", "ROLLBACK", "START", "SAVEPOINT", "END"):
            self.add(OpKind.TRANSACTION, name=c.next().upper)
        elif c.accept("SET") or c.accept("PRAGMA") or c.accept("RESET"):
            c.accept("SESSION") or c.accept("LOCAL")
            self.add(OpKind.SESSION, name=c.next().text.lower() if not c.done else None)
        elif c.accept("COMMENT") or c.accept("GRANT") or c.accept("REVOKE") or c.accept("ANALYZE"):
            self.add(OpKind.METADATA)
        else:
            raise _Unknown

    def _has_where(self) -> bool:
        depth = 0
        for token in self.c.rest():
            depth += (token.upper == "(") - (token.upper == ")")
            if depth == 0 and token.upper == "WHERE":
                return True
        return False

    def name_list(self, kind: OpKind, **fields: Any) -> None:
        names = [self.c.ident()]
        while self.c.accept(","):
            names.append(self.c.ident())
        cascade = any(t.upper == "CASCADE" for t in self.c.rest())
        for name in names:
            self.add(kind, table=name, cascade=cascade, **fields)

    def create(self) -> None:
        c = self.c
        replace = c.accept("OR", "REPLACE")
        unique = c.accept("UNIQUE")
        c.accept("FULLTEXT") or c.accept("SPATIAL")
        temporary = c.accept("TEMPORARY") or c.accept("TEMP")
        c.accept("UNLOGGED")
        if c.accept("INDEX"):
            concurrently = c.accept("CONCURRENTLY")
            if_exists = c.accept("IF", "NOT", "EXISTS")
            name = None if c.peek() == "ON" else c.ident()
            c.expect("ON")
            c.accept("ONLY")
            table = c.ident()
            if c.accept("USING"):
                c.next()
            op = self.add(
                OpKind.CREATE_INDEX, table=table, name=name, unique=unique,
                concurrently=concurrently, if_exists=if_exists, columns=_column_names(c.group()),
            )  # fmt: skip
            words = [t.text.upper() for t in c.rest()]
            _online_options(op, words)
        elif c.accept("TABLE"):
            if_exists = c.accept("IF", "NOT", "EXISTS")
            table = c.ident()
            op = self.add(OpKind.CREATE_TABLE, table=table, if_exists=if_exists)
            if temporary:
                op.note = "temporary table"
            if c.peek() == "(":
                for part in split_commas(c.group()):
                    item = _Cursor(part)
                    if item.peek() not in (
                        "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "CONSTRAINT", "KEY", "INDEX",
                        "EXCLUDE", "LIKE", "FULLTEXT", "SPATIAL",
                    ):  # fmt: skip
                        op.columns.append(item.next().name)
                    words = [t.upper for t in part]
                    for i, word in enumerate(words):
                        if word == "REFERENCES" and i + 1 < len(part):
                            op.ref_table = _Cursor(part[i + 1 :]).ident()
        else:
            materialized = c.accept("MATERIALIZED")
            kind = c.next().upper
            if kind not in ("VIEW", "TYPE", "SCHEMA", "SEQUENCE", "EXTENSION", "DOMAIN"):
                raise _Unknown
            c.accept("IF", "NOT", "EXISTS")
            self.add(
                OpKind.CREATE_OBJECT, name=c.ident(), if_exists=replace,
                object_type="materialized view" if materialized else kind.lower(),
            )  # fmt: skip

    def drop(self) -> None:
        c = self.c
        if c.accept("TABLE") or c.accept("TEMPORARY", "TABLE"):
            if_exists = c.accept("IF", "EXISTS")
            self.name_list(OpKind.DROP_TABLE, if_exists=if_exists)
        elif c.accept("INDEX"):
            concurrently = c.accept("CONCURRENTLY")
            if_exists = c.accept("IF", "EXISTS")
            while True:
                name = c.ident()
                table = c.ident() if c.accept("ON") else None
                self.add(
                    OpKind.DROP_INDEX, name=name, table=table, concurrently=concurrently,
                    if_exists=if_exists,
                )  # fmt: skip
                if not c.accept(","):
                    break
        else:
            materialized = c.accept("MATERIALIZED")
            kind = c.next().upper
            if kind not in ("VIEW", "TYPE", "SCHEMA", "SEQUENCE", "EXTENSION", "DOMAIN"):
                raise _Unknown
            if_exists = c.accept("IF", "EXISTS")
            name = c.ident()
            self.add(
                OpKind.DROP_OBJECT, name=name, if_exists=if_exists,
                object_type="materialized view" if materialized else kind.lower(),
                cascade=any(t.upper == "CASCADE" for t in c.rest()),
            )  # fmt: skip

    def alter_table(self) -> None:
        c = self.c
        c.accept("IF", "EXISTS")
        c.accept("ONLY")
        table = c.ident()
        options: list[str] = []
        first = len(self.ops)
        for part in split_commas(c.rest()):
            words = [t.text.upper() for t in part]
            if words[0] in ("ALGORITHM", "LOCK"):
                options.extend(words)
                continue
            start = len(self.ops)
            try:
                self.action(_Cursor(part), table)
            except _Unknown:
                del self.ops[start:]
                self.add(
                    OpKind.OPAQUE, table=table,
                    note=f"ALTER TABLE action '{' '.join(words[:2])}' is not understood",
                )  # fmt: skip
        for op in self.ops[first:]:
            _online_options(op, options)

    def action(self, c: _Cursor, table: str) -> None:
        if c.accept("ADD"):
            self.add_action(c, table)
        elif c.accept("DROP"):
            self.drop_action(c, table)
        elif c.accept("ALTER"):
            c.accept("COLUMN")
            column = c.ident()
            if c.accept("SET", "DATA", "TYPE") or c.accept("TYPE"):
                op = self.add(OpKind.ALTER_COLUMN_TYPE, table=table, column=column)
                type_tokens: list[Token] = []
                while not c.done and c.peek() not in ("USING", "COLLATE"):
                    type_tokens.append(c.next())
                op.type = _render_type(type_tokens)
                op.using_expression = any(t.upper == "USING" for t in c.rest())
            elif c.accept("SET", "NOT", "NULL"):
                self.add(OpKind.SET_NOT_NULL, table=table, column=column, nullable=False)
            elif c.accept("DROP", "NOT", "NULL"):
                self.add(OpKind.DROP_NOT_NULL, table=table, column=column, nullable=True)
            elif c.accept("SET", "DEFAULT"):
                self.add(
                    OpKind.SET_DEFAULT, table=table, column=column,
                    default=classify_default(c.rest()),
                )  # fmt: skip
            elif c.accept("DROP", "DEFAULT"):
                self.add(OpKind.DROP_DEFAULT, table=table, column=column)
            else:
                raise _Unknown
        elif c.accept("MODIFY"):
            c.accept("COLUMN")
            op = self.add(OpKind.ALTER_COLUMN, table=table, column=c.ident())
            column_definition(c, op)
        elif c.accept("CHANGE"):
            c.accept("COLUMN")
            old, new = c.ident(), c.ident()
            if old != new:
                self.add(OpKind.RENAME_COLUMN, table=table, column=old, new_name=new)
            op = self.add(OpKind.ALTER_COLUMN, table=table, column=new)
            column_definition(c, op)
        elif c.accept("RENAME"):
            if c.accept("TO") or c.accept("AS"):
                self.add(OpKind.RENAME_TABLE, table=table, new_name=c.ident())
            elif c.peek() in ("CONSTRAINT", "INDEX", "KEY"):
                kind = c.next().upper.lower()
                name = c.ident()
                c.expect("TO")
                self.add(
                    OpKind.ALTER_OBJECT, table=table, name=name, object_type=kind,
                    new_name=c.ident(),
                )  # fmt: skip
            else:
                c.accept("COLUMN")
                column = c.ident()
                if c.accept("TO"):
                    self.add(OpKind.RENAME_COLUMN, table=table, column=column, new_name=c.ident())
                elif c.done:  # MySQL: RENAME new_table_name
                    self.add(OpKind.RENAME_TABLE, table=table, new_name=column)
                else:
                    raise _Unknown
        elif c.accept("VALIDATE", "CONSTRAINT"):
            self.add(OpKind.VALIDATE_CONSTRAINT, table=table, name=c.ident())
        elif c.accept("CONVERT", "TO") or c.accept("FORCE") or c.accept("ENGINE"):
            self.add(OpKind.REBUILD_TABLE, table=table)
        elif c.peek() in ("ENABLE", "DISABLE", "OWNER", "REPLICA", "COMMENT", "AUTO_INCREMENT"):
            self.add(OpKind.METADATA, table=table)
        else:
            raise _Unknown

    def add_action(self, c: _Cursor, table: str) -> None:
        if c.peek() in ("CONSTRAINT", "PRIMARY", "UNIQUE", "FOREIGN", "CHECK", "EXCLUDE"):
            op = self.add(OpKind.ADD_CONSTRAINT, table=table)
            if not _table_constraint(c, op):
                raise _Unknown
            return
        if c.peek() in ("INDEX", "KEY", "FULLTEXT", "SPATIAL"):
            c.accept("FULLTEXT") or c.accept("SPATIAL")
            c.accept("INDEX") or c.accept("KEY")
            name = None if c.peek() == "(" else c.ident()
            if c.accept("USING"):
                c.next()
            self.add(OpKind.CREATE_INDEX, table=table, name=name, columns=_column_names(c.group()))
            return
        c.accept("COLUMN")
        if_exists = c.accept("IF", "NOT", "EXISTS")
        if c.peek() == "(":  # MySQL: ADD (a int, b int)
            for part in split_commas(c.group()):
                item = _Cursor(part)
                op = self.add(OpKind.ADD_COLUMN, table=table, column=item.ident())
                column_definition(item, op)
            return
        op = self.add(OpKind.ADD_COLUMN, table=table, column=c.ident(), if_exists=if_exists)
        column_definition(c, op)

    def drop_action(self, c: _Cursor, table: str) -> None:
        def constraint(kind: ConstraintKind, name: str | None) -> None:
            self.add(
                OpKind.DROP_CONSTRAINT, table=table, name=name, constraint=kind,
                cascade=any(t.upper == "CASCADE" for t in c.rest()),
            )  # fmt: skip

        if c.accept("CONSTRAINT"):
            c.accept("IF", "EXISTS")
            constraint("unknown", c.ident())
        elif c.accept("PRIMARY", "KEY"):
            constraint("primary_key", None)
        elif c.accept("FOREIGN", "KEY"):
            constraint("foreign_key", c.ident())
        elif c.accept("CHECK"):
            constraint("check", c.ident())
        elif c.accept("INDEX") or c.accept("KEY"):
            self.add(OpKind.DROP_INDEX, table=table, name=c.ident())
        else:
            c.accept("COLUMN")
            if_exists = c.accept("IF", "EXISTS")
            column = c.ident()
            self.add(
                OpKind.DROP_COLUMN, table=table, column=column, if_exists=if_exists,
                cascade=any(t.upper == "CASCADE" for t in c.rest()),
            )  # fmt: skip


def _online_options(op: MigrationOperation, words: list[str]) -> None:
    """MySQL ``ALGORITHM=x`` and ``LOCK=y``."""
    for i, word in enumerate(words):
        if word in ("ALGORITHM", "LOCK"):
            value = next((w for w in words[i + 1 : i + 3] if w != "="), None)
            if word == "ALGORITHM":
                op.algorithm = value
            else:
                op.lock = value


def parse_sql_script(text: str, *, in_transaction: bool | None = None) -> Script:
    script = Script()
    found = statements(text)
    if len(found) > MAX_STATEMENTS:
        script.notes.append(
            f"{len(found)} statements; only the first {MAX_STATEMENTS} were analysed"
        )
        script.operations.append(
            MigrationOperation(kind=OpKind.OPAQUE, note="statement limit reached")
        )
        found = found[:MAX_STATEMENTS]
    for tokens in found:
        parser = _Parser(tokens, in_transaction)
        try:
            parser.parse()
        except _Unknown:
            words = [t.upper for t in tokens[:2] if t.kind == "word"]
            parser.ops = []
            parser.add(
                OpKind.OPAQUE,
                note=f"statement '{' '.join(words) or '?'} ...' is not understood",
            )
        script.operations.extend(parser.ops)
    return script
