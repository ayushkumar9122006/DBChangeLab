"""Read Laravel and Doctrine migrations from their syntax tree (never executed).

Only ``up()`` is read. Laravel types are those of its PostgreSQL grammar, with ``type_mysql``
where MySQL and MariaDB get another one. Doctrine migrations are SQL inside ``addSql()``.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis.migrations.code import NotStatic, Recorder, Strings, sized, sql_default
from dbchangelab_analysis.migrations.model import DefaultKind, MigrationOperation, OpKind, Script
from dbchangelab_analysis.naming import plural, snake
from dbchangelab_analysis.parsing import StringValue, text

MEMBER_CALLS = {"member_call_expression", "nullsafe_member_call_expression"}
# Blueprint method: (type on PostgreSQL, type on MySQL when it is another one)
TYPES: dict[str, tuple[str, str | None]] = {
    "text": ("text", None), "tinyText": ("varchar(255)", "tinytext"),
    "mediumText": ("text", "mediumtext"), "longText": ("text", "longtext"),
    "integer": ("integer", None), "bigInteger": ("bigint", None),
    "smallInteger": ("smallint", None), "tinyInteger": ("smallint", "tinyint"),
    "mediumInteger": ("integer", "mediumint"), "double": ("double precision", None),
    "boolean": ("boolean", "tinyint(1)"), "json": ("json", None), "jsonb": ("jsonb", "json"),
    "date": ("date", None), "binary": ("bytea", "blob"), "uuid": ("uuid", "char(36)"),
    "ipAddress": ("inet", "varchar(45)"), "macAddress": ("macaddr", "varchar(17)"),
    "year": ("integer", "year"), "foreignId": ("bigint", "bigint unsigned"),
    "foreignUuid": ("uuid", "char(36)"),
}  # fmt: skip
INCREMENTS = {"id": "bigint", "bigIncrements": "bigint", "increments": "integer",
              "integerIncrements": "integer", "mediumIncrements": "integer",
              "smallIncrements": "smallint", "tinyIncrements": "smallint"}  # fmt: skip
TIMES = {"dateTime": "timestamp", "timestamp": "timestamp", "dateTimeTz": "timestamptz",
         "timestampTz": "timestamptz", "time": "time", "timeTz": "time with time zone"}  # fmt: skip
OTHER = {"string", "char", "decimal", "float", "enum", "set", "ulid", "foreignUlid", "geometry",
         "geography", "vector", "foreignIdFor", "rememberToken", "addColumn", "rawColumn",
         "softDeletes", "softDeletesTz", "computed"}  # fmt: skip
MORPHS = {"morphs": "bigint", "numericMorphs": "bigint", "uuidMorphs": "uuid",
          "ulidMorphs": "char(26)"}  # fmt: skip
KEYS = {"index": "index", "unique": "unique", "primary": "primary", "fullText": "fulltext",
        "spatialIndex": "spatialindex", "rawIndex": "raw"}  # fmt: skip
# Modifiers and settings that change nothing an operation records.
NEUTRAL = {
    "comment", "after", "first", "charset", "collation", "invisible", "from", "startingValue",
    "useCurrentOnUpdate", "references", "on", "onDelete", "onUpdate", "cascadeOnDelete",
    "cascadeOnUpdate", "restrictOnDelete", "restrictOnUpdate", "nullOnDelete", "noActionOnDelete",
    "noActionOnUpdate", "deferrable", "initiallyImmediate", "always", "persisted", "instant",
    "algorithm", "language", "unsigned", "autoIncrement", "nullable", "default", "useCurrent",
    "change", "generatedAs", "storedAs", "virtualAs", "constrained", "lock", "notValid", "online",
    "nullsNotDistinct", "using",
}  # fmt: skip
QUERY_WRITES = {
    **dict.fromkeys(("insert", "insertGetId", "insertOrIgnore", "insertUsing"), "data_insert"),
    **dict.fromkeys(("update", "increment", "decrement", "upsert", "updateOrInsert"),
                    "data_update"),
    "delete": "data_delete", "truncate": "truncate_table",
}  # fmt: skip
RUNS_SQL = {"statement", "unprepared", "insert", "update", "delete", "affectingStatement"}
QUERY_READS = {"get", "first", "count", "exists", "doesntExist", "pluck", "value", "find", "max"}
# change() redefines the column. From Laravel 11 what it does not repeat is removed; up to 10 it
# is kept. The scanner settles it when the manifest states the version.
UNSTATED = "Laravel 11 and later remove what change() does not repeat; Laravel 10 keeps it"

Chain = list[tuple[str, Node]]


def _args(call: Node | None) -> list[Node]:
    listed = call.child_by_field_name("arguments") if call is not None else None
    return [
        a.named_children[-1]
        for a in (listed.named_children if listed else [])
        if a.type == "argument" and a.named_children
    ]


def _chain(node: Node | None) -> tuple[str, Chain]:
    chain: Chain = []
    while node is not None and node.type in MEMBER_CALLS:
        chain.insert(0, (text(node.child_by_field_name("name")), node))
        node = node.child_by_field_name("object")
    if node is not None and node.type == "scoped_call_expression":
        chain.insert(0, (text(node.child_by_field_name("name")), node))
        return text(node.child_by_field_name("scope")).rsplit("\\", 1)[-1], chain
    return text(node), chain


def _closure(args: Sequence[Node]) -> tuple[str, list[Node]]:
    """First parameter and statements of the closure among the arguments."""
    for node in args:
        if node.type in ("anonymous_function", "anonymous_function_creation_expression",
                         "arrow_function"):  # fmt: skip
            listed = node.child_by_field_name("parameters")
            first = listed.named_children[0] if listed and listed.named_children else None
            body = node.child_by_field_name("body")
            name = text(first.child_by_field_name("name")) if first is not None else ""
            if body is None:
                return name, []
            return name, [body] if node.type == "arrow_function" else list(body.named_children)
    raise NotStatic


def _array(node: Node) -> list[Node]:
    return [c.named_children[-1] for c in node.named_children
            if c.type == "array_element_initializer" and c.named_children]  # fmt: skip


def _int(node: Node | None) -> int | None:
    return int(text(node).replace("_", "")) if node is not None and node.type == "integer" else None


def _true(args: Sequence[Node]) -> bool:
    return not args or text(args[0]).lower() != "false"


class _Php(Recorder):
    def __init__(self, strings: Strings, transaction: bool, laravel: bool) -> None:
        super().__init__(strings, transaction)
        self.laravel = laravel
        self.locals: dict[str, StringValue | None] = {}
        self.helpers: set[str] = set()

    def text(self, node: Node | None) -> str | None:
        if node is not None and node.type == "variable_name" and text(node) in self.locals:
            known = self.locals[text(node)]
            return known.value if known and not known.dynamic else None
        return super().text(node)

    def names(self, node: Node) -> list[str]:
        if node.type == "array_creation_expression":
            return [self.name(n) for n in _array(node)]
        return [self.name(node)]

    # -- statements ----------------------------------------------------------------------
    def body(self, nodes: Sequence[Node]) -> None:
        before = self.conditional
        for node in nodes:
            self.statement(node)
            if node.type in ("if_statement", "switch_statement") and _has_return(node):
                self.conditional = True  # what follows may not run
        self.conditional = before

    def statement(self, node: Node) -> None:
        kind = node.type
        if kind in ("expression_statement", "return_statement"):
            for child in node.named_children[:1]:
                self.expression(child)
        elif kind == "compound_statement":
            self.body(node.named_children)
        elif kind in ("if_statement", "foreach_statement", "for_statement", "while_statement",
                      "switch_statement", "try_statement", "else_clause", "else_if_clause",
                      "catch_clause", "finally_clause", "case_statement", "default_statement",
                      "switch_block", "do_statement", "colon_block"):  # fmt: skip
            with self.maybe():
                for child in node.named_children:
                    if child.type.endswith(("_statement", "_clause", "_block")):
                        self.statement(child)
        elif kind.endswith("call_expression"):
            self.expression(node)
        elif kind not in ("comment", "echo_statement", "empty_statement", "break_statement",
                          "continue_statement"):  # fmt: skip
            self.opaque(node, f"{kind.replace('_', ' ')} in up() is not understood")

    def expression(self, node: Node) -> None:
        if node.type == "assignment_expression":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            name = text(left)
            self.locals[name] = None if name in self.locals else self.strings(right)
            if right is not None and right.type.endswith("call_expression"):
                self.call(right, value=True)
        elif node.type.endswith("call_expression"):
            self.call(node, value=False)
        elif node.type in ("throw_expression", "integer", "boolean", "null", "variable_name"):
            return
        else:
            self.opaque(node, f"{node.type.replace('_', ' ')} in up() is not understood")

    def call(self, call: Node, value: bool) -> None:
        root, chain = _chain(call)
        try:
            if call.type == "function_call_expression":
                if not value and text(call.child_by_field_name("function")) not in (
                    "info", "logger", "dump", "sleep", "printf", "error_log",
                ):  # fmt: skip
                    self.opaque(call, "PHP code in up() is not analysed")
            elif root == "$this" and self.doctrine(call, chain):
                return
            elif root == "Schema" or (root == "$this" and chain[0][0] in ("schema", "getSchema")):
                self.schema(call, chain)
            elif root == "DB":
                self.db(call, chain, value)
            elif root == "$this" and chain[0][0] in self.helpers:
                self.opaque(call, f"calls the method {chain[0][0]}(), which is not followed")
            elif not value:
                what = root if root[:1].isupper() else "an object"
                self.opaque(call, f"PHP code ({what} ... {chain[-1][0]}()) is not analysed")
        except (NotStatic, IndexError):
            self.opaque(call, f"{chain[-1][0]}() with names or options built at runtime")

    def doctrine(self, call: Node, chain: Chain) -> bool:
        method = chain[0][0]
        if method == "addSql":
            self.sql(call, _args(chain[0][1])[0])
        elif method == "skipIf":
            self.conditional = True
        elif method not in ("abortIf", "warnIf", "write"):
            return False
        return True

    # -- facades -------------------------------------------------------------------------
    def db(self, call: Node, chain: Chain, value: bool) -> None:
        if chain[0][0] == "connection":
            chain = chain[1:]
        method, first = chain[0]
        args = _args(first)
        if method in RUNS_SQL:
            query = args[0]
            if query.type == "scoped_call_expression" and _args(query):  # DB::raw("...")
                query = _args(query)[0]
            self.sql(call, query)
        elif method == "table":
            names = [n for n, _ in chain[1:]]
            if (last := names[-1] if names else "") in QUERY_WRITES:
                kind = OpKind(QUERY_WRITES[last])
                has_where = None if kind.value in ("data_insert", "truncate_table") else any(
                    n.lower().startswith(("where", "orwhere")) or n == "find" for n in names
                )  # fmt: skip
                self.add(kind, call, table=self.name(args[0]), has_where=has_where)
            elif last not in QUERY_READS and not value:
                self.opaque(call, "PHP code around a query is not analysed")
        elif method == "transaction":
            self.body(_closure(args)[1])
        elif not value and method not in (
            "beginTransaction", "commit", "rollBack", "select", "selectOne", "raw",
            "getDriverName", "listen", "enableQueryLog", "disableQueryLog",
        ):  # fmt: skip
            self.opaque(call, f"DB::{method}() is not understood")

    def schema(self, call: Node, chain: Chain) -> None:
        while chain and chain[0][0] in ("connection", "schema", "getSchema"):
            chain = chain[1:]
        method, first = chain[0]
        args = _args(first)
        if method in ("create", "table", "createIfNotExists"):
            parameter, body = _closure(args[1:])
            _Blueprint(self, self.name(args[0]), parameter, method != "table").read(call, body)
        elif method in ("drop", "dropIfExists"):
            self.add(OpKind.DROP_TABLE, call, table=self.name(args[0]),
                     if_exists=method == "dropIfExists")  # fmt: skip
        elif method == "rename":
            self.add(OpKind.RENAME_TABLE, call, table=self.name(args[0]),
                     new_name=self.name(args[1]))  # fmt: skip
        elif method == "dropColumns":
            for column in self.names(args[1]):
                self.add(OpKind.DROP_COLUMN, call, table=self.name(args[0]), column=column)
        elif method in ("whenTableHasColumn", "whenTableDoesntHaveColumn"):
            parameter, body = _closure(args[2:])
            with self.maybe():
                _Blueprint(self, self.name(args[0]), parameter, False).read(call, body)
        elif method == "withoutForeignKeyConstraints":
            self.body(_closure(args)[1])
        elif method in ("disableForeignKeyConstraints", "enableForeignKeyConstraints"):
            self.add(OpKind.SESSION, call, name="foreign_key_checks")
        elif method == "ensureVectorExtensionExists":
            self.add(OpKind.CREATE_OBJECT, call, object_type="extension", name="vector",
                     if_exists=True)  # fmt: skip
        elif not method.startswith(("has", "get", "defaultStringLength", "morphUsing")):
            self.opaque(call, f"Schema::{method}() is not understood")


class _Blueprint:
    """The closure of Schema::create() and Schema::table()."""

    def __init__(self, reader: _Php, table: str, parameter: str, new: bool) -> None:
        self.r = reader
        self.table = table
        self.parameter = parameter
        self.new = new
        self.columns: list[str] = []
        self.references: list[str] = []
        self.keys: list[MigrationOperation] = []  # what follows CREATE TABLE
        self.stated: list[MigrationOperation] = []  # keys stated on a column come last

    def read(self, call: Node, body: Sequence[Node]) -> None:
        self.statements(body)
        if self.new:
            self.r.add(OpKind.CREATE_TABLE, call, table=self.table, columns=self.columns,
                       ref_table=self.references[0] if self.references else None)  # fmt: skip
            self.r.ops.extend(self.keys)
        self.r.ops.extend(self.stated)

    def statements(self, nodes: Sequence[Node]) -> None:
        for node in nodes:
            if node.type == "expression_statement":
                self.statements(node.named_children[:1])
            elif node.type in MEMBER_CALLS:
                self.call(node)
            elif node.type in ("if_statement", "foreach_statement", "compound_statement",
                               "else_clause", "else_if_clause"):  # fmt: skip
                inner = [c for c in node.named_children
                         if c.type.endswith(("_statement", "_clause"))]  # fmt: skip
                if node.type == "compound_statement":
                    self.statements(inner)
                else:
                    with self.r.maybe():
                        self.statements(inner)
            elif node.type == "assignment_expression":  # $table->engine = "InnoDB"
                left = node.child_by_field_name("left")
                if left is None or left.type != "member_access_expression":
                    self.r.opaque(node, "an assignment in a table definition is not followed")
            elif node.type not in ("comment", "return_statement"):
                self.r.opaque(node, "part of a table definition is not understood")

    def call(self, call: Node) -> None:
        root, chain = _chain(call)
        if root != self.parameter or not chain:
            self.r.statement(call)
            return
        method, first = chain[0]
        try:
            if not (self.column(call, method, _args(first), chain[1:])
                    or self.command(call, method, _args(first), chain[1:])):  # fmt: skip
                self.r.opaque(call, f"$table->{method}() is not understood")
        except (NotStatic, IndexError):
            self.r.opaque(call, f"$table->{method}() with names or options built at runtime")

    # -- columns -------------------------------------------------------------------------
    def type(self, method: str, args: Sequence[Node]) -> tuple[str | None, str | None]:
        """(PostgreSQL, MySQL or None when the same)."""
        size, scale = (_int(args[i]) if len(args) > i else None for i in (1, 2))
        if method in ("addColumn", "rawColumn"):
            return None, None
        if method in ("string", "enum", "char"):
            base = "char" if method == "char" else "varchar"
            if method == "enum":
                return "varchar(255)", "enum"
            return f"{base}({size or 255})", None
        if method == "decimal":
            return f"numeric({size or 8},{2 if scale is None else scale})", None
        if method == "float":
            single = size is not None and size <= 24
            return ("real" if single else "double precision"), "float" if single else None
        if method in ("ulid", "foreignUlid"):
            return "char(26)", None
        if method in TIMES:
            base = TIMES[method]
            plain = "datetime" if method.startswith("dateTime") else method.removesuffix("Tz")
            mysql = sized(plain, size or None)
            if " " in base:
                return f"time({size or 0}) with time zone", mysql
            return f"{base}({size or 0})", mysql
        if method in TYPES:
            return TYPES[method]
        return method.lower(), None

    def add_column(
        self, call: Node, name: str, types: tuple[str | None, str | None], *,
        nullable: bool = False, default: DefaultKind | None = None, inferred: bool = False,
        generated: Any = None, constraint: Any = None,
    ) -> None:  # fmt: skip
        if self.new:
            self.columns.append(name)
            return
        base, mysql = types
        self.r.add(OpKind.ADD_COLUMN, call, table=self.table, column=name, type=base,
                   type_mysql=mysql if mysql != base else None, nullable=nullable,
                   default=default, inferred=inferred, generated=generated,
                   constraint=constraint)  # fmt: skip

    def default(self, node: Node | None) -> DefaultKind | None:
        if node is None or text(node).lower() == "null":
            return None
        if node.type in ("scoped_call_expression", "object_creation_expression"):
            if text(node).lstrip("\\").startswith(("DB::raw", "new Expression", "new \\Illum")):
                inner = _args(node) or [
                    a.named_children[-1] for c in node.named_children if c.type == "arguments"
                    for a in c.named_children if a.named_children
                ]  # fmt: skip
                return sql_default(self.r.text(inner[0]) if inner else None)
            return "expression"
        return "constant"

    def shorthand(self, call: Node, method: str, args: list[Node]) -> bool:
        """Methods that make several columns, or a key and its column."""
        r = self.r
        if method in ("timestamps", "timestampsTz", "nullableTimestamps", "datetimes"):
            kind = {"timestampsTz": "timestampTz", "datetimes": "dateTime"}.get(method, "timestamp")
            size = _int(args[0]) if args else None
            base: str | None
            base, mysql = self.type(kind, [])
            if size is not None:
                base, mysql = sized(TIMES[kind], size), sized(
                    "datetime" if kind == "dateTime" else "timestamp", size or None
                )  # fmt: skip
            for name in ("created_at", "updated_at"):
                self.add_column(call, name, (base, mysql), nullable=True)
            return True
        nullable_morphs = method.startswith("nullable") and method[8:9].lower() + method[9:]
        if method in MORPHS or nullable_morphs in MORPHS:
            optional = method not in MORPHS
            name = r.name(args[0])
            kind = MORPHS[nullable_morphs if optional else method]  # type: ignore[index]
            mysql = {"bigint": "bigint unsigned", "uuid": "char(36)"}.get(kind)
            columns = [f"{name}_type", f"{name}_id"]
            self.add_column(call, columns[0], ("varchar(255)", None), nullable=optional)
            self.add_column(call, columns[1], (kind, mysql), nullable=optional)
            self.key(call, "index", columns, r.text(args[1]) if len(args) > 1 else None)
            return True
        if method in INCREMENTS:
            name = r.name(args[0]) if args else "id"
            self.add_column(call, name, (INCREMENTS[method], None), generated="serial",
                            constraint="primary_key")  # fmt: skip
            return True
        return False

    def named(self, method: str, args: list[Node]) -> tuple[str, tuple[str | None, str | None]]:
        r = self.r
        types: tuple[str | None, str | None]
        if method == "rememberToken":
            name, types = "remember_token", ("varchar(100)", None)
        elif method in ("softDeletes", "softDeletesTz"):
            name = r.name(args[0]) if args else "deleted_at"
            types = self.type("timestampTz" if method.endswith("Tz") else "timestamp", args)
        elif method == "foreignIdFor":
            stated = r.text(args[1]) if len(args) > 1 else None
            model = re.fullmatch(r"\\?(?:\w+\\)*(\w+)::class", text(args[0]))
            if stated is None and model is None:
                raise NotStatic
            name = stated or f"{snake(model[1])}_id"  # type: ignore[index]
            types = "bigint", "bigint unsigned"
        elif method == "addColumn":
            kind = r.name(args[0])
            name, types = r.name(args[1]), self.type(kind, args[1:2])
        else:
            name, types = r.name(args[0]), self.type(method, args)
        if method == "rawColumn":
            types = (None, None)
        return name, types

    def column(self, call: Node, method: str, args: list[Node], rest: Chain) -> bool:
        r = self.r
        modifiers = dict(rest)
        if method.startswith("unsigned") and (plain := method[8:9].lower() + method[9:]) in TYPES:
            method, modifiers = plain, {**modifiers, "unsigned": call}
        elif method == "unsignedDecimal":
            method = "decimal"
        unsigned = "unsigned" in modifiers
        if self.shorthand(call, method, args):
            return True
        if method not in TYPES and method not in TIMES and method not in OTHER:
            return False
        name, types = self.named(method, args)
        if unsigned:
            types = (types[0], f"{types[1] or types[0]} unsigned")
        nullable = method in ("rememberToken", "softDeletes", "softDeletesTz")
        if "nullable" in modifiers:
            nullable = _true(_args(modifiers["nullable"]))
        default = None
        if "default" in modifiers:
            default = self.default(next(iter(_args(modifiers["default"])), None))
        elif "useCurrent" in modifiers:
            default = "constant"
        generated = next((g for m, g in (
            ("storedAs", "stored"), ("virtualAs", "virtual"), ("generatedAs", "identity"),
            ("autoIncrement", "serial")) if m in modifiers), None)  # fmt: skip
        if generated in ("stored", "virtual") and "nullable" not in modifiers:
            nullable = False
        if "change" in modifiers:
            self.change(call, name, types, modifiers, nullable, default)
        else:
            self.add_column(call, name, types, nullable=nullable, default=default,
                            inferred=method == "foreignIdFor", generated=generated)  # fmt: skip
        for key in (k for k in KEYS if k in modifiers):
            given = _args(modifiers[key])
            if _true(given):
                self.key(call, key, [name], r.text(given[0]) if given else None, last=True)
        self.foreign(call, method, name, modifiers, args)
        for unknown in (n for n, _ in rest if n not in NEUTRAL and n not in KEYS):
            r.opaque(call, f"the column modifier {unknown}() is not understood")
        return True

    def change(
        self, call: Node, name: str, types: tuple[str | None, str | None],
        modifiers: dict[str, Node], nullable: bool, default: DefaultKind | None,
    ) -> None:  # fmt: skip
        r = self.r
        base, mysql = types
        r.add(OpKind.ALTER_COLUMN_TYPE, call, table=self.table, column=name, type=base,
              type_mysql=mysql if mysql != base else None)  # fmt: skip
        null = OpKind.DROP_NOT_NULL if nullable else OpKind.SET_NOT_NULL
        value = OpKind.SET_DEFAULT if default else OpKind.DROP_DEFAULT
        for kind, stated, given in (
            (null, "nullable" in modifiers, {"nullable": nullable}),
            (value, "default" in modifiers or "useCurrent" in modifiers, {"default": default}),
        ):
            op = r.add(kind, call, table=self.table, column=name, **given)
            if not stated:
                op.note, op.conditional = UNSTATED, True

    # -- keys ----------------------------------------------------------------------------
    def key_name(self, columns: list[str], kind: str) -> str:
        return re.sub(r"[-.]", "_", f"{self.table}_{'_'.join(columns)}_{kind}".lower())

    def key(
        self, call: Node, kind: str, columns: list[str], name: str | None, last: bool = False
    ) -> None:
        full: str | None = name or self.key_name(columns, KEYS[kind])
        if kind == "primary":  # each engine names it itself
            full = None
        if kind in ("unique", "primary"):
            op = self.r.add(
                OpKind.ADD_CONSTRAINT, call, table=self.table, columns=columns, name=full,
                constraint="unique" if kind == "unique" else "primary_key", inferred=name is None,
            )  # fmt: skip
        else:
            op = self.r.add(OpKind.CREATE_INDEX, call, table=self.table, columns=columns,
                            name=full, inferred=name is None)  # fmt: skip
        if self.new or last:
            self.r.ops.pop()
            (self.stated if last else self.keys).append(op)

    def foreign(
        self, call: Node, method: str, column: str, modifiers: dict[str, Node], args: list[Node]
    ) -> None:
        r = self.r
        name: str | None = None
        if "constrained" in modifiers:
            given = _args(modifiers["constrained"])
            stated = r.text(given[0]) if given and text(given[0]).lower() != "null" else None
            if given and stated is None and text(given[0]).lower() != "null":
                raise NotStatic
            name = r.text(given[2]) if len(given) > 2 else None
            target = stated or plural(re.sub(r"_[^_]*$", "", column))
        elif "references" in modifiers and "on" in modifiers:
            target = r.name(_args(modifiers["on"])[0])
        else:
            return
        self.add_foreign(call, [column], target, name)

    def add_foreign(self, call: Node, columns: list[str], target: str, name: str | None) -> None:
        op = self.r.add(
            OpKind.ADD_CONSTRAINT, call, constraint="foreign_key", table=self.table,
            columns=columns, ref_table=target, name=name or self.key_name(columns, "foreign"),
            inferred=name is None,
        )  # fmt: skip
        if self.new:
            self.r.ops.pop()
            self.keys.append(op)

    # -- commands ------------------------------------------------------------------------
    def drop(self, call: Node, *columns: str) -> None:
        for column in columns:
            self.r.add(OpKind.DROP_COLUMN, call, table=self.table, column=column)

    def drop_key(self, call: Node, kind: str, args: list[Node]) -> None:
        r = self.r
        stated = args[0] if args else None
        if stated is not None and stated.type == "array_creation_expression":
            name = self.key_name(r.names(stated), kind)
        elif stated is None and kind == "primary":
            name = f"{self.table}_pkey"
        else:
            name = r.name(stated)
        if kind in ("index", "fulltext", "spatialindex"):
            r.add(OpKind.DROP_INDEX, call, table=self.table, name=name)
        else:
            constraint = {"foreign": "foreign_key", "primary": "primary_key"}.get(kind, kind)
            r.add(OpKind.DROP_CONSTRAINT, call, table=self.table, name=name,
                  constraint=constraint)  # fmt: skip

    def command(self, call: Node, method: str, args: list[Node], rest: Chain) -> bool:
        r = self.r

        if method.startswith("drop"):
            return self.dropped(call, method, args)
        if method == "renameColumn":
            r.add(OpKind.RENAME_COLUMN, call, table=self.table, column=r.name(args[0]),
                  new_name=r.name(args[1]))  # fmt: skip
        elif method == "rename":
            r.add(OpKind.RENAME_TABLE, call, table=self.table, new_name=r.name(args[0]))
        elif method in KEYS:
            if method == "rawIndex":
                r.add(OpKind.CREATE_INDEX, call, table=self.table, name=r.name(args[1]))
                return True
            stated = args[1] if len(args) > 1 and text(args[1]).lower() != "null" else None
            name = r.name(stated) if stated is not None else None
            self.key(call, method, r.names(args[0]), name)
        elif method == "foreign":
            given = dict(rest)
            if "on" not in given:
                raise NotStatic
            self.add_foreign(call, r.names(args[0]), r.name(_args(given["on"])[0]),
                             r.name(args[1]) if len(args) > 1 else None)  # fmt: skip
        elif method == "renameIndex":
            r.add(OpKind.ALTER_OBJECT, call, object_type="index", table=self.table,
                  name=r.name(args[0]),
                  new_name=r.name(args[1]))  # fmt: skip
        elif method == "after":
            self.statements(_closure(args)[1])
        elif method in ("engine", "charset", "collation", "temporary", "comment", "innoDb"):
            if method == "comment" and not self.new:
                r.add(OpKind.METADATA, call, table=self.table)
        else:
            return False
        return True

    def dropped(self, call: Node, method: str, args: list[Node]) -> bool:
        r = self.r
        if method == "dropColumn":
            for node in args:
                self.drop(call, *r.names(node))
        elif method in ("drop", "dropIfExists"):
            r.add(OpKind.DROP_TABLE, call, table=self.table, if_exists=method == "dropIfExists")
        elif method in ("dropIndex", "dropUnique", "dropPrimary", "dropForeign", "dropFullText",
                        "dropSpatialIndex"):  # fmt: skip
            named = {"dropFullText": "fulltext", "dropSpatialIndex": "spatialindex"}
            self.drop_key(call, named.get(method, method[4:].lower()), args)
        elif method == "dropConstrainedForeignId":
            column = r.name(args[0])
            r.add(OpKind.DROP_CONSTRAINT, call, table=self.table, constraint="foreign_key",
                  name=self.key_name([column], "foreign"), inferred=True)  # fmt: skip
            self.drop(call, column)
        elif method in ("dropTimestamps", "dropTimestampsTz"):
            self.drop(call, "created_at", "updated_at")
        elif method in ("dropSoftDeletes", "dropSoftDeletesTz"):
            self.drop(call, r.name(args[0]) if args else "deleted_at")
        elif method == "dropRememberToken":
            self.drop(call, "remember_token")
        elif method == "dropMorphs":
            name = r.name(args[0])
            columns = [f"{name}_type", f"{name}_id"]
            r.add(OpKind.DROP_INDEX, call, table=self.table, name=self.key_name(columns, "index"),
                  inferred=True)  # fmt: skip
            self.drop(call, *columns)
        else:
            return False
        return True


def _has_return(node: Node) -> bool:
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type == "return_statement":
            return True
        if n.type not in ("anonymous_function", "arrow_function"):
            stack.extend(n.named_children)
    return False


def parse_php_migration(node: Node, strings: Strings, framework: str) -> Script:
    """``node``: the class (or anonymous class) of the migration."""
    body = node.child_by_field_name("body")
    members = list(body.named_children) if body else []
    transaction = True
    methods: dict[str, Node] = {}
    for member in members:
        if member.type == "property_declaration" and "$withinTransaction" in text(member):
            transaction = "false" not in text(member).lower()
        elif member.type == "method_declaration":
            name = text(member.child_by_field_name("name"))
            methods[name] = member
            if name == "isTransactional":
                transaction = "false" not in text(member).lower()
    reader = _Php(strings, transaction, framework == "laravel")
    reader.helpers = set(methods) - {"up", "down"}
    up = methods.get("up")
    block = up.child_by_field_name("body") if up is not None else None
    if block is not None:
        reader.body(block.named_children)
    return Script(operations=reader.ops)


def settle_laravel(operations: list[MigrationOperation], major: int) -> list[MigrationOperation]:
    """What change() left unsaid, once the version of Laravel is known."""
    out = []
    for op in operations:
        if op.note == UNSTATED:
            if major <= 10:
                continue
            op.note, op.conditional = None, False
        out.append(op)
    return out
