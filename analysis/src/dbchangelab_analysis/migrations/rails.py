"""Read Active Record migrations from their syntax tree (never executed).

Only the way up is read. Types are those Rails gives on PostgreSQL, with ``type_mysql`` where
MySQL and MariaDB get another one.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis.migrations.code import NotStatic, Recorder, Strings, sized, sql_default
from dbchangelab_analysis.migrations.model import DefaultKind, OpKind, Script
from dbchangelab_analysis.naming import plural, singular
from dbchangelab_analysis.parsing import StringValue, text

TYPES = {
    "string": "varchar", "text": "text", "bigint": "bigint", "float": "double precision",
    "datetime": "timestamp", "timestamp": "timestamp", "timestamptz": "timestamptz",
    "date": "date", "time": "time", "binary": "bytea", "blob": "bytea", "boolean": "boolean",
    "json": "json", "jsonb": "jsonb", "uuid": "uuid", "inet": "inet", "cidr": "cidr",
    "macaddr": "macaddr", "hstore": "hstore", "citext": "citext", "money": "money",
    "interval": "interval", "xml": "xml", "tsvector": "tsvector", "point": "point", "bit": "bit",
    "int4range": "int4range", "int8range": "int8range", "numrange": "numrange",
    "daterange": "daterange", "tsrange": "tsrange", "tstzrange": "tstzrange", "oid": "oid",
    "ltree": "ltree", "bigserial": "bigint", "serial": "integer",
}  # fmt: skip
MYSQL = {
    "string": "varchar(255)", "text": "text", "float": "float", "binary": "blob", "blob": "blob",
    "boolean": "tinyint(1)", "json": "json",
}  # fmt: skip
COLUMN_METHODS = {*TYPES, "integer", "decimal", "numeric", "virtual", "enum"}
IGNORED = {
    "say", "puts", "p", "print", "pp", "raise", "reset_column_information", "require", "sleep",
    "disable_ddl_transaction!", "disable_statement_timeout", "assume_migrated_upto_version",
    "connection", "logger", "info", "debug", "warn", "private", "table_exists?", "column_exists?",
    "index_exists?", "foreign_key_exists?", "clear_cache!", "schema_cache",
}  # fmt: skip
TRANSPARENT = {"up_only", "safety_assured", "say_with_time", "suppress_messages"}
RUNS_SQL = {"execute", "exec_query", "exec_update", "exec_delete", "exec_insert", "update",
            "insert", "delete"}  # fmt: skip

Options = dict[str, Node]


def _args(call: Node) -> tuple[list[Node], Options]:
    listed = call.child_by_field_name("arguments")
    given: list[Node] = []
    options: Options = {}
    for node in listed.named_children if listed else []:
        if node.type == "pair":
            _pair(node, options)
        elif node.type == "hash":
            for pair in node.named_children:
                _pair(pair, options)
        elif node.type in ("hash_splat_argument", "splat_argument"):
            options["**"] = node
        elif node.type not in ("block_argument", "comment"):
            given.append(node)
    return given, options


def _pair(pair: Node, options: Options) -> None:
    key, value = pair.child_by_field_name("key"), pair.child_by_field_name("value")
    if pair.type != "pair" or value is None:
        options["**"] = pair
    else:
        options[text(key).strip(":\"'")] = value


def _int(node: Node | None) -> int | None:
    return int(text(node).replace("_", "")) if node is not None and node.type == "integer" else None


def _is(node: Node | None, kind: str) -> bool:
    return node is not None and node.type == kind


def _block(call: Node) -> tuple[str, list[Node]]:
    """The name of a block's first parameter, and its statements."""
    block = call.child_by_field_name("block")
    if block is None:
        return "", []
    listed = block.child_by_field_name("parameters")
    body = block.child_by_field_name("body")
    first = listed.named_children[0] if listed and listed.named_children else None
    return text(first), list(body.named_children) if body else []


class _Rails(Recorder):
    def __init__(self, strings: Strings, version: tuple[int, int], transaction: bool) -> None:
        super().__init__(strings, transaction)
        self.version = version
        self.locals: dict[str, StringValue | None] = {}
        self.helpers: set[str] = set()

    # -- values --------------------------------------------------------------------------
    def text(self, node: Node | str | None) -> str | None:
        if isinstance(node, str):
            return node
        if node is not None and node.type == "identifier":
            known = self.locals.get(text(node))
            return known.value if known and not known.dynamic else None
        if node is not None and node.type == "array":
            return None
        return super().text(node)

    def names(self, node: Node | None) -> list[str]:
        if node is not None and node.type in ("array", "string_array", "symbol_array"):
            if node.type != "array":
                return [text(c) for c in node.named_children]
            return [self.name(c) for c in node.named_children]
        return [self.name(node)]

    def option(self, options: Options, key: str) -> str | None:
        """A stated name; None when the option is absent."""
        return self.name(options[key]) if key in options else None

    def default(self, node: Node | None) -> DefaultKind | None:
        if node is None or node.type == "nil":
            return None
        if node.type == "lambda":  # -> { "now()" }
            found = next((c for c in _walk(node) if c.type == "string"), None)
            return sql_default(self.text(found))
        if node.type in ("call", "identifier"):
            return "expression" if self.text(node) is None else "constant"
        return "constant"

    def type(self, kind: str, options: Options) -> dict[str, str | None]:
        """The column type on PostgreSQL and on MySQL."""
        kind = kind.lower()
        limit, precision = _int(options.get("limit")), _int(options.get("precision"))
        scale = _int(options.get("scale"))
        mysql: str | None = MYSQL.get(kind)
        if kind == "integer" or (kind == "primary_key" and self.version < (5, 1)):
            limit = limit or 4
            base = "smallint" if limit <= 2 else "integer" if limit <= 4 else "bigint"
            if limit in (1, 3):
                mysql = "tinyint" if limit == 1 else "mediumint"
        elif kind == "primary_key":
            base = "bigint"
        elif kind in ("decimal", "numeric"):
            base = sized("numeric", precision, scale)
            mysql = sized("numeric", precision or 10, scale or 0)
        elif kind in ("datetime", "timestamp", "timestamptz", "time"):
            if kind != "time" and self.version >= (7, 0) and "precision" not in options:
                precision = 6
            base = sized(TYPES[kind], precision)
            mysql = sized("datetime" if kind == "datetime" else kind, precision)
        elif kind in ("string", "bit") and limit:
            base = sized(TYPES[kind], limit)
            mysql = base
        elif kind == "enum":
            base = self.option(options, "enum_type") or self.option(options, "as") or "enum"
        else:
            base = TYPES.get(kind, kind)
        if "size" in options or (limit and kind in ("text", "binary", "blob")):
            mysql = None if kind in ("text", "binary", "blob") else mysql
        if _is(options.get("array"), "true"):
            base += "[]"
        if mysql and _is(options.get("unsigned"), "true"):
            mysql += " unsigned"
        elif _is(options.get("unsigned"), "true"):
            mysql = f"{base} unsigned"
        return {"type": base, "type_mysql": mysql if mysql != base else None}

    def static(self, options: Options) -> None:
        if "**" in options:
            raise NotStatic

    # -- statements ----------------------------------------------------------------------
    def body(self, nodes: list[Node]) -> None:
        before = self.conditional
        for node in nodes:
            self.statement(node)
            if _leaves(node):  # "return if ...": what follows may not run
                self.conditional = True
        self.conditional = before

    def statement(self, node: Node) -> None:
        kind = node.type
        if kind == "call":
            self.call(node)
        elif kind in ("if", "unless", "case", "while", "until", "for", "case_match"):
            with self.maybe():
                for part in _branches(node):
                    self.body(part)
        elif kind in ("if_modifier", "unless_modifier", "rescue_modifier"):
            with self.maybe():
                inner = node.child_by_field_name("body")
                self.body([inner] if inner is not None else [])
        elif kind in ("begin", "body_statement", "ensure", "parenthesized_statements"):
            self.body(list(node.named_children))
        elif kind == "rescue":
            with self.maybe():
                inner = node.child_by_field_name("body")
                self.body(list(inner.named_children) if inner else [])
        elif kind == "assignment":
            left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
            name = text(left)
            self.locals[name] = None if name in self.locals else self.strings(right)
            if right is not None and right.type == "call":
                self.call(right, value=True)
        elif kind == "identifier":
            if text(node) in self.helpers:
                self.opaque(node, f"calls the method {text(node)}, which is not followed")
        elif kind not in (
            "return", "comment", "heredoc_body", "nil", "true", "false", "string", "integer",
            "simple_symbol", "operator_assignment", "constant", "unary", "empty_statement",
        ):  # fmt: skip
            self.opaque(node, f"{kind.replace('_', ' ')} in the migration is not understood")

    def call(self, call: Node, value: bool = False) -> None:
        """``value``: the result is assigned, so an unknown call is a read, not a change."""
        receiver, method = call.child_by_field_name("receiver"), text(
            call.child_by_field_name("method")
        )  # fmt: skip
        owner = text(receiver)
        args, options = _args(call)
        parameter, block = _block(call)
        try:
            if method in RUNS_SQL and owner in (
                "", "connection", "ActiveRecord::Base.connection", "self.connection",
                "ApplicationRecord.connection", "self",
            ) and args:  # fmt: skip
                self.sql(call, args[0])
            elif receiver is not None and owner not in ("self", "connection"):
                self.foreign_call(call, receiver, method, block, value)
            elif method == "reversible":
                for part in block:  # dir.up { ... } runs, dir.down { ... } does not
                    if part.type == "call" and text(part.child_by_field_name("method")) == "up":
                        self.body(_block(part)[1])
            elif method in TRANSPARENT or method == "transaction":
                self.body(block)
            elif method in IGNORED or (value and not hasattr(self, f"op_{_plain(method)}")):
                return
            elif handler := getattr(self, f"op_{_plain(method)}", None):
                self.static(options)
                if method in ("create_table", "change_table", "create_join_table"):
                    handler(call, args, options, parameter, block)
                else:
                    handler(call, args, options)
            elif method in self.helpers:
                self.opaque(call, f"calls the method {method}, which is not followed")
            else:
                self.opaque(call, f"{method} is not understood")
        except (NotStatic, IndexError, KeyError):
            self.opaque(call, f"{method} with names or options built at runtime")

    def foreign_call(
        self, call: Node, receiver: Node, method: str, block: list[Node], value: bool
    ) -> None:
        if method in IGNORED or value or text(receiver) in ("Rails.logger", "$stdout", "STDOUT"):
            return
        if method in ("transaction",):
            self.body(block)
        elif method in ("each", "each_with_index", "times", "each_pair"):
            with self.maybe():
                self.body(block)
        else:
            root: Node | None = receiver
            while root is not None and root.type == "call":
                root = root.child_by_field_name("receiver") or root.child_by_field_name("method")
            known = root is not None and root.type in ("constant", "scope_resolution")
            what = f"{text(root)} ... {method}" if known else method
            self.opaque(call, f"Ruby code ({what}) is not analysed")

    # -- tables --------------------------------------------------------------------------
    def op_create_table(
        self, call: Node, args: list[Any], options: Options, parameter: str, block: list[Node],
        table: str | None = None,
    ) -> None:  # fmt: skip
        table = table or self.name(args[0])
        if _is(options.get("force"), "true") or "force" in options:
            self.add(OpKind.DROP_TABLE, call, table=table, if_exists=True,
                     cascade=text(options["force"]) == ":cascade")  # fmt: skip
        own = _Table(self, table, parameter, new=True)
        key = options.get("id")
        if not _is(key, "false"):
            named = options.get("primary_key")
            own.columns += self.names(named) if named is not None else ["id"]
        own.body(block)
        self.add(OpKind.CREATE_TABLE, call, table=table, columns=own.columns,
                 ref_table=own.references[0] if own.references else None,
                 if_exists=_is(options.get("if_not_exists"), "true"))  # fmt: skip
        self.ops.extend(own.after)

    def op_create_join_table(
        self, call: Node, args: list[Any], options: Options, parameter: str, block: list[Node]
    ) -> None:
        first, second = self.name(args[0]), self.name(args[1])
        table = self.option(options, "table_name") or _join(first, second)
        own = _Table(self, table, parameter, new=True)
        own.columns += [f"{singular(n)}_id" for n in (first, second)]
        own.body(block)
        self.add(OpKind.CREATE_TABLE, call, table=table, columns=own.columns, inferred=True)
        self.ops.extend(own.after)

    def op_change_table(
        self, call: Node, args: list[Any], options: Options, parameter: str, block: list[Node]
    ) -> None:
        own = _Table(self, self.name(args[0]), parameter, new=False)
        own.body(block)
        self.ops.extend(own.after)

    def op_drop_table(self, call: Node, args: list[Any], options: Options) -> None:
        for node in args:
            self.add(OpKind.DROP_TABLE, call, table=self.name(node),
                     if_exists=_is(options.get("if_exists"), "true"),
                     cascade=text(options.get("force")) == ":cascade")  # fmt: skip

    def op_drop_join_table(self, call: Node, args: list[Any], options: Options) -> None:
        table = self.option(options, "table_name") or _join(self.name(args[0]), self.name(args[1]))
        self.add(OpKind.DROP_TABLE, call, table=table, inferred=True)

    def op_rename_table(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.RENAME_TABLE, call, table=self.name(args[0]), new_name=self.name(args[1]))

    # -- columns -------------------------------------------------------------------------
    def op_add_column(self, call: Node, args: list[Any], options: Options) -> None:
        kind = self.name(args[2]) if len(args) > 2 else "string"
        self.column(call, self.name(args[0]), self.name(args[1]), kind, options)

    def op_add_columns(self, call: Node, args: list[Any], options: Options) -> None:
        for name in args[1:]:
            self.column(call, self.name(args[0]), self.name(name), self.name(options["type"]),
                        options)  # fmt: skip

    def column(self, call: Node, table: str, name: str, kind: str, options: Options) -> None:
        virtual = kind == "virtual" or ("as" in options and kind != "enum")
        real = self.option(options, "type") if kind == "virtual" else kind
        generated: str | None = None
        if virtual:
            stored = _is(options.get("stored"), "true")
            generated = "stored" if stored else "virtual"
        elif kind in ("serial", "bigserial") or kind == "primary_key":
            generated = "serial"
        self.add(
            OpKind.ADD_COLUMN, call, table=table, column=name,
            **self.type(real or "string", options),
            nullable=not _is(options.get("null"), "false") and kind != "primary_key",
            default=self.default(options.get("default")), generated=generated,
            constraint="primary_key" if kind == "primary_key" else None,
            if_exists=_is(options.get("if_not_exists"), "true"),
        )  # fmt: skip
        index = options.get("index")
        if index is not None and not _is(index, "false"):
            self.index(call, table, [name], _hash(index))

    def op_remove_column(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.DROP_COLUMN, call, table=self.name(args[0]), column=self.name(args[1]),
                 if_exists=_is(options.get("if_exists"), "true"))  # fmt: skip

    def op_remove_columns(self, call: Node, args: list[Any], options: Options) -> None:
        for name in args[1:]:
            self.add(OpKind.DROP_COLUMN, call, table=self.name(args[0]), column=self.name(name))

    def op_rename_column(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.RENAME_COLUMN, call, table=self.name(args[0]), column=self.name(args[1]),
                 new_name=self.name(args[2]))  # fmt: skip

    def op_change_column(self, call: Node, args: list[Any], options: Options) -> None:
        table, column = self.name(args[0]), self.name(args[1])
        self.add(OpKind.ALTER_COLUMN_TYPE, call, table=table, column=column,
                 **self.type(self.name(args[2]), options),
                 using_expression="using" in options or "cast_as" in options)  # fmt: skip
        if "default" in options:
            self.set_default(call, table, column, options["default"])
        if "null" in options:
            self.set_null(call, table, column, options["null"])

    def set_default(self, call: Node, table: str, column: str, node: Node) -> None:
        kind = self.default(node)
        self.add(OpKind.SET_DEFAULT if kind else OpKind.DROP_DEFAULT, call, table=table,
                 column=column, default=kind)  # fmt: skip

    def set_null(self, call: Node, table: str, column: str, node: Node) -> None:
        if node.type not in ("true", "false"):
            raise NotStatic
        nullable = node.type == "true"
        self.add(OpKind.DROP_NOT_NULL if nullable else OpKind.SET_NOT_NULL, call, table=table,
                 column=column, nullable=nullable)  # fmt: skip

    def op_change_column_default(self, call: Node, args: list[Any], options: Options) -> None:
        value = options["to"] if "to" in options else args[2]
        self.set_default(call, self.name(args[0]), self.name(args[1]), value)

    def op_change_column_null(self, call: Node, args: list[Any], options: Options) -> None:
        table, column = self.name(args[0]), self.name(args[1])
        if len(args) > 3 and args[2].type == "false" and args[3].type != "nil":
            self.add(OpKind.DATA_UPDATE, call, table=table, has_where=True)
        self.set_null(call, table, column, args[2])

    def op_add_timestamps(self, call: Node, args: list[Any], options: Options) -> None:
        for name in ("created_at", "updated_at"):
            self.column(call, self.name(args[0]), name, "datetime", options)
            if "null" not in options and self.version >= (5, 0):
                self.ops[-1].nullable = False

    def op_remove_timestamps(self, call: Node, args: list[Any], options: Options) -> None:
        for name in ("updated_at", "created_at"):
            self.add(OpKind.DROP_COLUMN, call, table=self.name(args[0]), column=name)

    # -- references ----------------------------------------------------------------------
    def reference(
        self, call: Node, table: str, name: str, options: Options, new: _Table | None = None
    ) -> None:
        kind = self.option(options, "type") or ("bigint" if self.version >= (5, 1) else "integer")
        polymorphic = options.get("polymorphic")
        poly = polymorphic is not None and not _is(polymorphic, "false")
        plain = {k: v for k, v in options.items() if k in ("null", "default", "limit")}
        columns = [f"{name}_type", f"{name}_id"] if poly else [f"{name}_id"]
        if new is not None:
            new.columns += [f"{name}_id", *([f"{name}_type"] if poly else [])]
        else:
            if poly:
                extra = _hash(polymorphic)
                shared = {k: v for k, v in plain.items() if k == "null"}  # not the default
                self.column(call, table, f"{name}_type", "string", {**shared, **extra})
            self.column(call, table, f"{name}_id", kind, plain)
        index = options.get("index")
        if not _is(index, "false") and (index is not None or self.version >= (5, 0)):
            given = _hash(index)
            short = poly and self.version >= (6, 0) and "name" not in given
            self.index(call, table, columns, given,
                       name=f"index_{table}_on_{name}" if short else None,
                       into=new.after if new else None)  # fmt: skip
        key = options.get("foreign_key")
        if key is not None and not _is(key, "false") and not poly:
            given = _hash(key)
            target = self.option(given, "to_table") or plural(name)
            if new is not None:
                new.references.append(target)
            else:
                self.foreign_key(call, table, target, given, columns)

    def op_add_reference(self, call: Node, args: list[Any], options: Options) -> None:
        for name in args[1:]:
            self.reference(call, self.name(args[0]), self.name(name), options)

    op_add_belongs_to = op_add_reference

    def op_remove_reference(self, call: Node, args: list[Any], options: Options) -> None:
        table, name = self.name(args[0]), self.name(args[1])
        key = options.get("foreign_key")
        if key is not None and not _is(key, "false"):
            self.add(OpKind.DROP_CONSTRAINT, call, table=table, constraint="foreign_key",
                     name=_fk_name(table, f"{name}_id"), inferred=True)  # fmt: skip
        self.add(OpKind.DROP_COLUMN, call, table=table, column=f"{name}_id")
        poly = options.get("polymorphic")
        if poly is not None and not _is(poly, "false"):
            self.add(OpKind.DROP_COLUMN, call, table=table, column=f"{name}_type")

    op_remove_belongs_to = op_remove_reference

    # -- indexes and constraints ---------------------------------------------------------
    def index(
        self, call: Node, table: str, columns: list[str], options: Options,
        name: str | None = None, into: list[Any] | None = None,
    ) -> None:  # fmt: skip
        given = self.option(options, "name") or name
        algorithm = text(options.get("algorithm")).lstrip(":").lower()
        op = self.add(
            OpKind.CREATE_INDEX, call, table=table, columns=columns,
            name=given or _index_name(table, columns) if columns else given,
            unique=_is(options.get("unique"), "true"), inferred=given is None,
            concurrently=algorithm == "concurrently",
            algorithm=algorithm.upper() if algorithm in ("inplace", "copy") else None,
            if_exists=_is(options.get("if_not_exists"), "true"),
        )  # fmt: skip
        if into is not None:
            self.ops.pop()
            into.append(op)

    def index_columns(self, node: Node) -> list[str]:
        """Empty for an expression index such as ``"lower(email)"``."""
        names = self.names(node)
        return names if all(re.fullmatch(r"\w+", n) for n in names) else []

    def op_add_index(self, call: Node, args: list[Any], options: Options) -> None:
        self.index(call, self.name(args[0]), self.index_columns(args[1]), options)

    def op_remove_index(self, call: Node, args: list[Any], options: Options) -> None:
        self.drop_index(call, self.name(args[0]), args[1] if len(args) > 1 else None, options)

    def drop_index(self, call: Node, table: str, column: Node | None, options: Options) -> None:
        column = options.get("column", column)
        columns = self.index_columns(column) if column is not None else []
        name = self.option(options, "name") or (_index_name(table, columns) if columns else None)
        if name is None:
            raise NotStatic
        self.add(OpKind.DROP_INDEX, call, table=table, name=name, inferred="name" not in options,
                 concurrently=text(options.get("algorithm")) == ":concurrently",
                 if_exists=_is(options.get("if_exists"), "true"))  # fmt: skip

    def op_rename_index(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.ALTER_OBJECT, call, object_type="index", table=self.name(args[0]),
                 name=self.name(args[1]),
                 new_name=self.name(args[2]))  # fmt: skip

    def foreign_key(
        self, call: Node, table: str, target: str, options: dict[str, Any],
        columns: list[str] | None = None,
    ) -> None:  # fmt: skip
        if columns is None:
            named = options.get("column")
            columns = self.names(named) if named is not None else [f"{singular(target)}_id"]
        stated = self.option(options, "name") if options.get("name") is not None else None
        self.add(OpKind.ADD_CONSTRAINT, call, constraint="foreign_key", table=table,
                 ref_table=target, columns=columns, inferred=stated is None,
                 name=stated or (_fk_name(table, columns[0]) if len(columns) == 1 else None),
                 not_valid=_is(options.get("validate"), "false"))  # fmt: skip

    def op_add_foreign_key(self, call: Node, args: list[Any], options: Options) -> None:
        self.foreign_key(call, self.name(args[0]), self.name(args[1]), options)

    def op_remove_foreign_key(self, call: Node, args: list[Any], options: Options) -> None:
        table = self.name(args[0])
        name = self.option(options, "name")
        if name is None:
            column = self.option(options, "column")
            if column is None:
                target = args[1] if len(args) > 1 else options.get("to_table")
                column = f"{singular(self.name(target))}_id"
            name = _fk_name(table, column)
        self.add(OpKind.DROP_CONSTRAINT, call, table=table, constraint="foreign_key", name=name,
                 inferred="name" not in options)  # fmt: skip

    def op_validate_foreign_key(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.VALIDATE_CONSTRAINT, call, table=self.name(args[0]),
                 name=self.option(options, "name"), constraint="foreign_key")  # fmt: skip

    def op_add_check_constraint(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.ADD_CONSTRAINT, call, constraint="check", table=self.name(args[0]),
                 name=self.option(options, "name"),
                 not_valid=_is(options.get("validate"), "false"))  # fmt: skip

    def op_remove_check_constraint(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.DROP_CONSTRAINT, call, constraint="check", table=self.name(args[0]),
                 name=self.option(options, "name"))  # fmt: skip

    def op_validate_check_constraint(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.VALIDATE_CONSTRAINT, call, table=self.name(args[0]), constraint="check",
                 name=self.option(options, "name"))  # fmt: skip

    def op_add_unique_constraint(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.ADD_CONSTRAINT, call, constraint="unique", table=self.name(args[0]),
                 columns=self.names(args[1]) if len(args) > 1 else [],
                 using_index="using_index" in options,
                 name=self.option(options, "name"))  # fmt: skip

    # -- other objects -------------------------------------------------------------------
    def op_enable_extension(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.CREATE_OBJECT, call, object_type="extension", name=self.name(args[0]),
                 if_exists=True)  # fmt: skip

    def op_disable_extension(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.DROP_OBJECT, call, object_type="extension", name=self.name(args[0]),
                 if_exists=True)  # fmt: skip

    def op_create_enum(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.CREATE_OBJECT, call, object_type="type", name=self.name(args[0]))

    def op_drop_enum(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.DROP_OBJECT, call, object_type="type", name=self.name(args[0]))

    def op_create_schema(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.CREATE_OBJECT, call, object_type="schema", name=self.name(args[0]))

    def op_drop_schema(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.DROP_OBJECT, call, object_type="schema", name=self.name(args[0]))

    def op_change_table_comment(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.METADATA, call, table=self.name(args[0]))

    def op_change_column_comment(self, call: Node, args: list[Any], options: Options) -> None:
        self.add(OpKind.METADATA, call, table=self.name(args[0]), column=self.name(args[1]))


class _Table:
    """``t.string :name`` inside create_table and change_table."""

    def __init__(self, reader: _Rails, table: str, parameter: str, new: bool) -> None:
        self.r = reader
        self.table = table
        self.parameter = parameter
        self.new = new
        self.columns: list[str] = []
        self.references: list[str] = []
        self.after: list[Any] = []  # indexes a new table gets once it exists

    def body(self, nodes: list[Node]) -> None:
        for node in nodes:
            if node.type in ("if_modifier", "unless_modifier", "if", "unless"):
                with self.r.maybe():
                    inner = node.child_by_field_name("body")
                    parts = _branches(node) if inner is None else [[inner]]
                    for part in parts:
                        self.body(part)
            elif node.type == "call":
                self.call(node)
            elif node.type not in ("comment", "heredoc_body", "assignment"):
                self.r.opaque(node, "part of a table definition is not understood")

    def call(self, call: Node) -> None:
        r = self.r
        method = text(call.child_by_field_name("method"))
        if text(call.child_by_field_name("receiver")) != self.parameter or not self.parameter:
            r.call(call)
            return
        args, options = _args(call)
        try:
            r.static(options)
            if method in COLUMN_METHODS or method in ("column", "primary_key"):
                kind = method
                if method == "column":
                    kind, args = r.name(args[1]), args[:1]
                for node in args:
                    self.column(call, r.name(node), kind, options)
            elif method == "timestamps":
                for name in ("created_at", "updated_at"):
                    self.column(call, name, "datetime", options, required=True)
            elif method in ("references", "belongs_to"):
                for node in args:
                    r.reference(call, self.table, r.name(node), options, self if self.new else None)
            elif method == "index":
                r.index(call, self.table, r.index_columns(args[0]), options,
                        into=self.after if self.new else None)  # fmt: skip
            elif method == "foreign_key":
                if self.new:
                    self.references.append(r.name(args[0]))
                else:
                    r.foreign_key(call, self.table, r.name(args[0]), options)
            elif method in ("check_constraint", "exclusion_constraint", "unique_constraint"):
                if not self.new:
                    kind = method.removesuffix("_constraint")
                    r.add(OpKind.ADD_CONSTRAINT, call, table=self.table, constraint=kind,
                          name=r.option(options, "name"))  # fmt: skip
            elif not self.new and self.change(call, method, args, options):
                pass
            else:
                r.opaque(call, f"t.{method} is not understood")
        except (NotStatic, IndexError, KeyError):
            r.opaque(call, f"t.{method} with names or options built at runtime")

    def column(
        self, call: Node, name: str, kind: str, options: Options, required: bool = False
    ) -> None:
        r = self.r
        if not self.new:
            r.column(call, self.table, name, kind, options)
            if required and "null" not in options and r.version >= (5, 0):
                r.ops[-1].nullable = False
            return
        self.columns.append(name)
        index = options.get("index")
        if index is not None and not _is(index, "false"):
            r.index(call, self.table, [name], _hash(index), into=self.after)

    def change(self, call: Node, method: str, args: list[Any], options: Options) -> bool:
        r = self.r
        if method == "remove":
            for node in args:
                r.add(OpKind.DROP_COLUMN, call, table=self.table, column=r.name(node))
        elif method == "rename":
            r.add(OpKind.RENAME_COLUMN, call, table=self.table, column=r.name(args[0]),
                  new_name=r.name(args[1]))  # fmt: skip
        elif method == "remove_index":
            r.drop_index(call, self.table, args[0] if args else None, options)
        elif method == "remove_timestamps":
            for name in ("updated_at", "created_at"):
                r.add(OpKind.DROP_COLUMN, call, table=self.table, column=name)
        elif method in ("change", "change_default", "change_null", "remove_references",
                        "remove_belongs_to", "remove_foreign_key", "rename_index",
                        "remove_check_constraint"):  # fmt: skip
            # The same as the statement of that name with the table put first.
            name = {"change": "change_column", "change_default": "change_column_default",
                    "change_null": "change_column_null",
                    "remove_references": "remove_reference",
                    "remove_belongs_to": "remove_reference"}.get(method, method)  # fmt: skip
            getattr(r, f"op_{name}")(call, [self.table, *args], options)
        else:
            return False
        return True


def _walk(node: Node) -> list[Node]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(n.named_children))
    return out


def _branches(node: Node) -> list[list[Node]]:
    out = []
    for child in node.named_children:
        if child.type in ("then", "do", "else"):
            out.append(list(child.named_children))
        elif child.type in ("elsif", "when", "in_clause"):
            out.extend(_branches(child))
    return out


def _leaves(node: Node) -> bool:
    """Whether the statement may end the migration early."""
    return node.type in ("if", "unless", "if_modifier", "unless_modifier", "case") and any(
        n.type == "return" for n in _walk(node)
    )


def _hash(node: Node | None) -> Options:
    options: Options = {}
    if node is not None and node.type == "hash":
        for pair in node.named_children:
            _pair(pair, options)
    if "**" in options:
        raise NotStatic
    return options


def _plain(method: str) -> str:
    return method.rstrip("!?")


def _join(first: str, second: str) -> str:
    """The name of a join table: a common prefix is written once (catalog_orders, catalog_items)."""
    return re.sub(r"^(.+_)(.+)\0\1(.+)", r"\1\2_\3", "\0".join(sorted((first, second)))).replace(
        "\0", "_"
    )


def _index_name(table: str, columns: list[str]) -> str:
    return f"index_{table}_on_{'_and_'.join(columns)}"


def _fk_name(table: str, column: str) -> str:
    digest = hashlib.sha256(f"{table}_{column}_fk".encode()).hexdigest()
    return f"fk_rails_{digest[:10]}"


def parse_rails_migration(node: Node, strings: Strings) -> Script:
    """``node``: the class that inherits from ``ActiveRecord::Migration``."""
    body = node.child_by_field_name("body")
    members = list(body.named_children) if body else []
    stated = re.search(r"\[(\d+)\.(\d+)\]", text(node.child_by_field_name("superclass")))
    version = (int(stated[1]), int(stated[2])) if stated else (4, 2)
    transaction = not any(text(m).startswith("disable_ddl_transaction!") for m in members)
    reader = _Rails(strings, version, transaction)
    methods = {
        text(m.child_by_field_name("name")): m
        for m in members if m.type in ("method", "singleton_method")
    }  # fmt: skip
    reader.helpers = set(methods) - {"up", "down", "change"}
    up = methods.get("change") or methods.get("up")
    inner = up.child_by_field_name("body") if up is not None else None
    if inner is not None:
        reader.body(list(inner.named_children))
    return Script(operations=reader.ops)
