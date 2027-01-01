"""Read Knex, Sequelize and TypeORM migrations from their syntax tree (never executed).

Only the way up is read. What the libraries do on their own (names of keys and indexes, types
per engine, the order Knex sends things in) follows Knex 3, Sequelize 6 and TypeORM 0.3; the
tests compare it with the SQL those versions send.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis.migrations.code import NotStatic, Recorder, Strings, sized, sql_default
from dbchangelab_analysis.migrations.model import DefaultKind, MigrationOperation, OpKind, Script
from dbchangelab_analysis.migrations.modules import FUNCTIONS, Loader, Module, Modules, read_module
from dbchangelab_analysis.parsing import text

Types = tuple[str | None, str | None]  # PostgreSQL (and everything else), MySQL
WRAPPERS = ("await_expression", "parenthesized_expression", "as_expression",
            "non_null_expression", "satisfies_expression", "type_assertion",
            "unary_expression")  # fmt: skip
LITERALS = ("number", "true", "false", "string", "template_string", "object", "array")
# Calls that do not concern the database.
HARMLESS = {"console", "logger", "log", "Math", "JSON", "Object", "Date", "process", "assert"}
# Methods that log or fill a list, when the database is not involved.
HARMLESS_METHODS = {"push", "add", "set", "info", "warn", "error", "debug", "trace", "log"}
HANDLES = {"queryRunner", "queryInterface", "knex"}
READS = re.compile(r"\s*(SELECT|SHOW|PRAGMA|DESCRIBE|EXPLAIN)\b", re.I)
ITERATORS = {"forEach", "map", "reduce", "each", "mapSeries"}
NOW = "CURRENT_TIMESTAMP"
NO_UP = "the up function was not found"


@dataclass
class Step:
    """One ``.method(args)`` of a chain."""

    name: str
    args: list[Node]
    node: Node
    called: bool = True


def unwrap(node: Node | None) -> Node | None:
    while node is not None and node.type in WRAPPERS and node.named_children:
        if node.type == "unary_expression" and not text(node).startswith("void"):
            break
        node = node.named_children[0]
    if node is not None and node.type == "sequence_expression":  # (0, utils.addTable)(...)
        return unwrap(node.named_children[-1])
    return node


def arguments(call: Node) -> list[Node]:
    listed = call.child_by_field_name("arguments")
    return [a for a in listed.named_children if a.type != "comment"] if listed else []


def chain(node: Node | None) -> tuple[Node | None, list[Step]]:
    """``a.b(1).c`` as its root ``a`` and the steps ``b(1)`` and ``c``."""
    steps: list[Step] = []
    node = unwrap(node)
    while node is not None:
        if node.type == "call_expression":
            function = unwrap(node.child_by_field_name("function"))
            if function is not None and function.type == "member_expression":
                name = text(function.child_by_field_name("property"))
                steps.append(Step(name, arguments(node), node))
                node = unwrap(function.child_by_field_name("object"))
                continue
            steps.append(Step("", arguments(node), node))
            node = function
        elif node.type == "member_expression":
            steps.append(Step(text(node.child_by_field_name("property")), [], node, called=False))
            node = unwrap(node.child_by_field_name("object"))
        else:
            break
    steps = steps[::-1]
    # The grammar can read ``await (0, f)(x)`` as a call of ``await``.
    if node is not None and text(node) == "await" and steps and steps[0].name == "":
        called = steps[0].args
        if len(called) == 2 and text(called[0]) == "0":
            root, before = chain(called[-1])
            rest = steps[1:]
            if rest and rest[0].name == "" and before and not before[-1].called:
                method = before.pop()  # x.name(args), written as (0, x.name)(args)
                rest[0] = Step(method.name, rest[0].args, rest[0].node)
            return root, [*before, *rest]
    return node, steps


def pairs(node: Node | None) -> dict[str, Node]:
    """The keys of an object literal. A spread hides names, so it is not readable."""
    if node is None or node.type != "object":
        raise NotStatic
    out: dict[str, Node] = {}
    for item in node.named_children:
        if item.type == "pair":
            key, value = item.child_by_field_name("key"), item.child_by_field_name("value")
            if key is None or value is None or key.type == "computed_property_name":
                raise NotStatic
            out[text(key).strip("'\"`")] = value
        elif item.type == "shorthand_property_identifier":
            out[text(item)] = item
        elif item.type == "method_definition":
            out[text(item.child_by_field_name("name"))] = item
        elif item.type == "spread_element":
            raise NotStatic
    return out


def walk(node: Node) -> list[Node]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(n.named_children))
    return out


def true(node: Node | None) -> bool:
    return node is not None and text(node) == "true"


def parameters(function: Node) -> list[str]:
    """Parameter names; for ``({ context: q })`` the name inside."""
    single = function.child_by_field_name("parameter")
    listed = function.child_by_field_name("parameters")
    found = [single] if single is not None else list(listed.named_children if listed else [])
    names = []
    for item in found:
        target = item.child_by_field_name("pattern") or item
        if target.type == "object_pattern":
            inner = [n for n in walk(target) if n.type in (
                "identifier", "shorthand_property_identifier_pattern")]  # fmt: skip
            known = [text(n) for n in inner if len(inner) == 1 or text(n) in HANDLES]
            names.append(known[-1] if known else "")
        elif target.type == "assignment_pattern":
            names.append(text(target.child_by_field_name("left")))
        elif target.type == "identifier":
            names.append(text(target))
    return names


class _Reader(Recorder):
    """Follows the statements of ``up``; what a database call means is up to the library."""

    def __init__(self, strings: Strings, in_transaction: bool, constants: dict[str, Node]) -> None:
        super().__init__(strings, in_transaction)
        self.constants = constants
        self.handles: set[str] = set()
        self.aliases: dict[str, Node] = {}  # const schema = knex.schema
        self.helpers: dict[str, Node] = {}
        self.following: list[str] = []
        self.module: Module | None = None  # the file being read
        self.modules: Modules | None = None
        self.at: Node | None = None  # the migration's line, while another file is read

    def add(self, kind: OpKind, node: Node, **fields: Any) -> MigrationOperation:
        return super().add(kind, self.at if self.at is not None else node, **fields)

    def sql(self, call: Node, query: Node | None, in_transaction: bool | None = None) -> None:
        before = len(self.ops)
        super().sql(call, query, in_transaction)
        if self.at is not None:
            for op in self.ops[before:]:
                op.line = self.at.start_point[0] + 1

    # -- values --------------------------------------------------------------------------
    def resolve(self, node: Node | None) -> Node | None:
        """The literal behind a constant, otherwise the node itself."""
        node = unwrap(node)
        seen = 0
        while node is not None and text(node) in self.constants and seen < 5 and (
            node.type in ("identifier", "shorthand_property_identifier")
        ):  # fmt: skip
            node, seen = unwrap(self.constants[text(node)]), seen + 1
        return node

    def text(self, node: Node | None) -> str | None:
        node = self.resolve(node)
        if node is not None and node.type == "binary_expression":
            sides = [self.text(node.child_by_field_name(s)) for s in ("left", "right")]
            if "+" not in text(node) or None in sides:
                return None
            return "".join(s for s in sides if s is not None)
        if node is not None and node.type == "template_string" and any(
            c.type == "template_substitution" for c in node.named_children
        ):  # fmt: skip
            parts = []
            for child in node.named_children:
                if child.type == "string_fragment":
                    parts.append(text(child))
                elif child.type == "escape_sequence":
                    parts.append(text(child)[1:])  # a backquote or a dollar sign
                else:
                    parts.append(self.text(next(iter(child.named_children), None)) or "")
                    if not parts[-1]:
                        return None
            return "".join(parts)
        return super().text(node)

    def names(self, node: Node | None) -> list[str]:
        node = self.resolve(node)
        if node is not None and node.type == "array":
            return [self.name(n) for n in node.named_children if n.type != "comment"]
        return [self.name(node)]

    def options(self, node: Node | None) -> dict[str, Node]:
        """An options object, empty when there is none."""
        node = self.resolve(node)
        return pairs(node) if node is not None and node.type == "object" else {}

    def number(self, node: Node | None) -> int | None:
        value = text(self.resolve(node))
        return int(value) if value.isdigit() else None

    def uses_handle(self, node: Node) -> bool:
        return any(
            n.type in ("identifier", "shorthand_property_identifier") and text(n) in self.handles
            for n in walk(node)
        )

    # -- statements ----------------------------------------------------------------------
    def function(self, node: Node | None, *handles: str) -> None:
        """Read the body of a function that gets called here."""
        node = self.resolve(node)
        if node is None or node.type not in FUNCTIONS:
            return
        before = set(self.handles)
        self.handles.update(h for h in handles if h)
        body = node.child_by_field_name("body")
        if body is not None and body.type == "statement_block":
            self.body(list(body.named_children))
        elif body is not None:
            self.expression(body)
        self.handles = before

    def body(self, nodes: list[Node]) -> None:
        before = self.conditional
        for node in nodes:
            self.statement(node)
            if node.type == "if_statement" and any(
                n.type == "return_statement" for n in walk(node)
            ):
                self.conditional = True  # what follows may not run
        self.conditional = before

    def statement(self, node: Node) -> None:
        kind = node.type
        if kind in ("expression_statement", "return_statement"):
            for child in node.named_children:
                self.expression(child)
        elif kind in ("lexical_declaration", "variable_declaration"):
            for item in (n for n in node.named_children if n.type == "variable_declarator"):
                value, name = item.child_by_field_name("value"), item.child_by_field_name("name")
                self.declared(text(name), value)
                if value is not None and unwrap(value).type not in FUNCTIONS:  # type: ignore[union-attr]
                    self.expression(value, kept=True)
        elif kind == "statement_block":
            self.body(list(node.named_children))
        elif kind == "try_statement":
            block = node.child_by_field_name("body")
            self.body(list(block.named_children) if block else [])
            for part in ("handler", "finalizer"):
                clause = node.child_by_field_name(part)
                inner = clause.child_by_field_name("body") if clause else None
                if inner is not None:
                    with self.maybe():
                        self.body(list(inner.named_children))
        elif kind in ("if_statement", "for_statement", "for_in_statement", "while_statement",
                      "do_statement", "switch_statement", "else_clause", "switch_body",
                      "switch_case", "switch_default"):  # fmt: skip
            with self.maybe():
                for child in node.named_children:
                    if child.type.endswith(("_statement", "_clause", "_block", "_body", "_case",
                                            "_default", "_declaration")):  # fmt: skip
                        self.statement(child)
        elif kind == "function_declaration":
            self.helpers[text(node.child_by_field_name("name"))] = node

    def declared(self, name: str, value: Node | None) -> None:
        value = unwrap(value)
        if value is None or not name:
            return
        if name.startswith("{"):  # const { queryRunner } = context
            self.handles.update(HANDLES & set(re.findall(r"\w+", name)))
            return
        root, steps = chain(value)
        if text(root) in self.handles and not any(s.called for s in steps):
            self.aliases[name] = value
            self.handles.add(name)
            return
        if value.type in FUNCTIONS:
            self.helpers[name] = value
        elif value.type in (*LITERALS, "new_expression", "binary_expression"):
            self.constants[name] = value
        else:
            self.constants.pop(name, None)

    def expression(self, node: Node, kept: bool = False) -> None:
        """``kept``: the result goes into a variable, so a call without a handle only computes."""
        inner = unwrap(node)
        if inner is None or inner.type in FUNCTIONS or inner.type == "comment":
            return
        if inner.type in ("ternary_expression", "binary_expression"):
            with self.maybe():
                for child in inner.named_children:
                    if unwrap(child).type == "call_expression":  # type: ignore[union-attr]
                        self.expression(child)
        elif inner.type == "assignment_expression":
            if (right := inner.child_by_field_name("right")) is not None:
                self.constants.pop(text(inner.child_by_field_name("left")), None)
                self.expression(right, kept=True)
        elif inner.type == "array":
            for child in inner.named_children:
                self.expression(child, kept)
        elif inner.type == "call_expression":
            self.call(inner, kept)
        elif self.uses_handle(inner) and inner.type not in ("member_expression", "identifier"):
            self.opaque(inner, "a statement that uses the database is not understood")

    def call(self, node: Node, kept: bool) -> None:
        root, steps = chain(node)
        name = text(root)
        while name in self.aliases and root is not None:
            root, before = chain(self.aliases[name])
            steps = [*before, *steps]
            name = text(root)
        # promise.then(next).catch(handle): what comes before, then the callbacks.
        for i, step in enumerate(steps):
            if step.called and step.name in ("then", "catch", "finally") and i:
                self.expression(steps[i - 1].node, kept)
                for later in steps[i:]:
                    for callback in later.args:
                        if later.name == "catch":
                            with self.maybe():
                                self.function(callback)
                        else:
                            self.function(callback)
                return
        last = steps[-1]
        if name == "Promise":
            for arg in last.args:
                self.expression(self.resolve(arg) or arg, kept)
        elif name in self.handles:
            if kept and last.args and READS.match(text(self.resolve(last.args[0])).strip("`'\"")):
                return  # a query whose result is used
            try:
                self.database(node, steps)
            except (NotStatic, KeyError, IndexError):
                known = next((s.name for s in reversed(steps) if s.called and s.name), "a call")
                self.opaque(node, f"{known}() with names or options built at runtime")
        elif last.name in ITERATORS and self.uses_handle(node):
            with self.maybe():
                for arg in last.args:
                    self.function(arg)
        elif root is not None and root.type == "identifier" and len(steps) == 1 and (
            name in self.helpers and name not in self.following
        ):  # a helper of the same file, called with the handle  # fmt: skip
            self.follow(name, self.helpers[name], last.args)
        elif root is not None and root.type == "this" and len(steps) == 1 and (
            f"this.{last.name}" in self.helpers and f"this.{last.name}" not in self.following
        ):  # a method of the migration class  # fmt: skip
            self.follow(f"this.{last.name}", self.helpers[f"this.{last.name}"], last.args)
        elif self.imported(node, name, steps):
            return
        elif last.name == "push" and self.uses_handle(node):  # statements collected to run later
            for arg in last.args:
                self.expression(arg)
        elif name in HARMLESS or last.name in ("commit", "rollback") or (
            not self.uses_handle(node) and (kept or last.name in HARMLESS_METHODS)
        ):  # fmt: skip
            return
        else:
            self.opaque(node, f"calls {last.name or name}(), which is not followed")

    def follow(self, name: str, helper: Node, args: list[Node]) -> None:
        """Read a helper with its parameters bound to what it is called with."""
        given = [text(unwrap(a)) in self.handles for a in args]
        values = [self.resolve(a) for a in args]
        named = parameters(helper)
        self.following.append(name)
        outer = dict(self.constants)
        for i, n in enumerate(named):
            self.constants.pop(n, None)
            value = values[i] if i < len(values) else None
            if value is not None and value.type in LITERALS and n:
                self.constants[n] = value
        self.function(helper, *(n for n, used in zip(named, given, strict=False) if used))
        self.constants = outer
        self.following.pop()

    def imported(self, node: Node, name: str, steps: list[Step]) -> bool:
        """Follow a helper of another file that is given the database handle."""
        if self.module is None or self.modules is None or name not in self.module.imports:
            return False
        spec, export = self.module.imports[name]
        last = steps[-1]
        if not any(text(unwrap(a)) in self.handles for a in last.args):
            return False
        if len(steps) != 1:
            return False
        member = last.name  # empty for helper(knex), a name for helpers.addColumns(knex)
        if member and export not in (None, "default"):
            return False
        module = self.modules.module(self.module.path, spec)
        found = self.modules.export(module, member or export or "default") if module else None
        if found is None:
            return False
        target, local, helper = found
        key = f"{target.path}:{local}"
        if helper.type not in FUNCTIONS or key in self.following or len(self.following) > 5:
            return False
        # Inside that file its own names apply.
        given = [text(unwrap(a)) in self.handles for a in last.args]
        saved = self.module, self.helpers, self.constants, self.at
        before = len(self.ops)
        values = [self.resolve(a) for a in last.args]
        bound = {
            f"__given{i}": v for i, v in enumerate(values) if v is not None and v.type in LITERALS
        }
        self.at = self.at if self.at is not None else node
        self.module = target
        self.helpers = dict(target.functions)
        self.constants = self.literals(target) | bound
        named = parameters(helper)
        for i, n in enumerate(named):
            self.constants.pop(n, None)
            if f"__given{i}" in bound and n:
                self.constants[n] = bound[f"__given{i}"]
        self.following.append(key)
        self.function(helper, *(n for n, used in zip(named, given, strict=False) if used))
        self.following.pop()
        self.module, self.helpers, self.constants, self.at = saved
        added = self.ops[before:]
        if added and all(op.kind is OpKind.OPAQUE for op in added):
            del self.ops[before:]  # nothing was read: one note is enough
            return False
        return True

    def literals(self, module: Module) -> dict[str, Node]:
        """The constants of a file, those it imports included."""
        found: dict[str, Node] = {}
        if self.modules is not None:
            for local, (spec, export) in module.imports.items():
                other = self.modules.module(module.path, spec) if export else None
                value = self.modules.export(other, export) if other and export else None
                if value and value[2].type in (*LITERALS, "binary_expression"):
                    found[local] = value[2]
        kinds = (*LITERALS, "binary_expression")
        return found | {k: v for k, v in module.constants.items() if v.type in kinds}

    def database(self, node: Node, steps: list[Step]) -> None:
        raise NotImplementedError


# -- Knex ------------------------------------------------------------------------------------

# Column types by method. None for MySQL: the same as for PostgreSQL.
KNEX_TYPES: dict[str, Types] = {
    "integer": ("integer", "int"), "int": ("integer", "int"),
    "biginteger": ("bigint", None), "bigint": ("bigint", None),
    "tinyint": ("smallint", "tinyint"), "smallint": ("smallint", None),
    "mediumint": ("integer", "mediumint"), "text": ("text", None),
    "tinytext": ("text", "tinytext"), "mediumtext": ("text", "mediumtext"),
    "longtext": ("text", "longtext"), "float": ("real", "float(8,2)"),
    "double": ("double precision", "double"), "real": ("real", None),
    "boolean": ("boolean", None), "bool": ("boolean", None), "date": ("date", None),
    "time": ("time", None), "year": ("integer", "year"), "binary": ("bytea", "blob"),
    "json": ("json", None), "jsonb": ("jsonb", "json"), "uuid": ("uuid", "char(36)"),
    "geometry": ("geometry", None), "geography": ("geography", "geometry"),
    "point": ("point", None), "enu": ("text", "enum"), "enum": ("text", "enum"),
    "increments": ("integer", "int unsigned"), "bigincrements": ("bigint", "bigint unsigned"),
    "string": ("varchar", None), "varchar": ("varchar", None), "char": ("char", None),
    "decimal": ("numeric", None), "datetime": ("timestamptz", "datetime"),
    "timestamp": ("timestamptz", "timestamp"), "specifictype": (None, None),
}  # fmt: skip
KNEX_DROPS = {"dropIndex": "index", "dropUnique": "unique", "dropForeign": "foreign",
              "dropPrimary": "pkey"}  # fmt: skip
KNEX_READS = {"hasTable", "hasColumn", "fn", "client", "destroy", "select", "first", "pluck",
              "count", "queryBuilder", "isTransaction", "commit", "rollback"}  # fmt: skip
KNEX_TABLE_OPTIONS = {"comment", "engine", "charset", "collate", "inherits", "queryContext"}
KNEX_OBJECTS = {"Schema": "schema", "Extension": "extension", "View": "view",
                "MaterializedView": "materialized view"}  # fmt: skip


@dataclass
class _Column:
    name: str
    types: Types
    node: Node
    generated: Any = None
    nullable: bool | None = None
    default: DefaultKind | None = None
    alter: bool = False
    fixed_null: bool = False  # alter({ alterNullable: false })
    conditional: bool = False


@dataclass
class _Table:
    """What a table callback collects before Knex turns it into statements."""

    name: str
    columns: list[_Column] = field(default_factory=list)
    later: list[Callable[[], Any]] = field(default_factory=list)
    references: list[str] = field(default_factory=list)


class _Knex(_Reader):
    def declared(self, name: str, value: Node | None) -> None:
        super().declared(name, value)
        root, steps = chain(value)
        if text(root) in self.handles and [s.name for s in steps] == ["transaction"]:
            self.handles.add(name)  # const trx = await knex.transaction()

    def database(self, node: Node, steps: list[Step]) -> None:
        first = steps[0]
        if first.name == "schema" and not first.called:
            self.schema(steps[1:])
        elif first.name == "raw":
            self.raw(node, first.args)
        elif first.name == "transaction":
            self.transaction(first)
        elif first.name == "batchInsert":
            self.add(OpKind.DATA_INSERT, node, table=self.name(first.args[0]))
        elif first.name not in KNEX_READS:
            self.query(node, steps)

    def transaction(self, step: Step) -> None:
        before, self.in_transaction = self.in_transaction, True
        for arg in step.args:
            function = self.resolve(arg)
            if function is not None and function.type in FUNCTIONS:
                self.function(function, *parameters(function)[:1])
        self.in_transaction = before

    def raw(self, call: Node, args: list[Node]) -> None:
        if "??" in (self.text(args[0]) or ""):
            raise NotStatic  # a name is filled in
        self.sql(call, args[0])

    def query(self, node: Node, steps: list[Step]) -> None:
        """``knex("orders").where(...).update(...)``"""
        called = {s.name: s for s in steps if s.called}
        kind = next((k for k, methods in (
            (OpKind.DATA_UPDATE, ("update", "increment", "decrement")),
            (OpKind.DATA_DELETE, ("del", "delete")), (OpKind.TRUNCATE_TABLE, ("truncate",)),
            (OpKind.DATA_INSERT, ("insert", "upsert")),
        ) if any(m in called for m in methods)), None)  # fmt: skip
        if kind is None:
            return  # only reads
        source = next(called[m] for m in ("", "into", "from", "table") if m in called)
        where = any(re.match(r"(where|andWhere|orWhere)", m) for m in called)
        changes = kind in (OpKind.DATA_UPDATE, OpKind.DATA_DELETE)
        self.add(kind, node, table=self.name(source.args[0]).split(" ")[0],
                 has_where=where if changes else None)  # fmt: skip

    # -- schema builder ------------------------------------------------------------------
    def schema(self, steps: list[Step]) -> None:
        prefix = ""
        for step in steps:
            if step.name == "withSchema":
                prefix = self.name(step.args[0]) + "."
                continue
            try:
                known = self.schema_step(step, prefix)
            except (NotStatic, KeyError, IndexError):
                self.opaque(step.node, f"{step.name}() with names or options built at runtime")
                continue
            if not known:
                self.opaque(step.node, f"{step.name}() is not understood")

    def schema_step(self, step: Step, prefix: str) -> bool:
        name, args, node = step.name, step.args, step.node
        if name in KNEX_READS:
            return True
        if name == "raw":
            self.raw(node, args)
            return True
        if name in ("createTable", "createTableIfNotExists", "alterTable", "table"):
            self.table(node, prefix, args, name)
        elif name in ("createTableLike", "createTableLikeIfNotExists"):
            self.add(OpKind.CREATE_TABLE, node, table=prefix + self.name(args[0]))
            if len(args) > 2:
                raise NotStatic
        elif name in ("dropTable", "dropTableIfExists"):
            self.add(OpKind.DROP_TABLE, node, table=prefix + self.name(args[0]),
                     if_exists=name.endswith("IfExists"))  # fmt: skip
        elif name == "renameTable":
            self.add(OpKind.RENAME_TABLE, node, table=prefix + self.name(args[0]),
                     new_name=self.name(args[1]))  # fmt: skip
        elif found := re.fullmatch(
            r"(create|drop|alter|refresh|rename)(\w+?)(OrReplace|IfNotExists|IfExists)?", name
        ):
            what = KNEX_OBJECTS.get(found[2])
            if what is None:
                return False
            kinds = {"create": OpKind.CREATE_OBJECT, "drop": OpKind.DROP_OBJECT}
            self.add(kinds.get(found[1], OpKind.ALTER_OBJECT), node, object_type=what,
                     name=prefix + self.name(args[0]),
                     if_exists=bool(found[3]) and found[3] != "OrReplace")  # fmt: skip
        else:
            return False
        return True

    def table(self, node: Node, prefix: str, args: list[Node], method: str) -> None:
        name, function = self.name(args[0]), self.resolve(args[-1])
        if function is None or function.type not in FUNCTIONS:
            raise NotStatic
        table = _Table(prefix + name)
        builder = next(iter(parameters(function)), "this")
        create = method.startswith("create")
        outer, self.ops = self.ops, []  # collected first: Knex does not keep the written order
        outside = self.conditional
        for handle, steps, conditional in self.builder_calls(function, builder):
            self.conditional = conditional
            self.builder(handle, steps, table, name, create)
        self.conditional = outside
        unread, self.ops = self.ops, outer
        if create:
            names = [c.name for c in table.columns]
            self.add(OpKind.CREATE_TABLE, node, table=table.name, columns=names,
                     ref_table=next(iter(table.references), None),
                     if_exists=method.endswith("IfNotExists"))  # fmt: skip
        else:
            for c in sorted(table.columns, key=lambda c: c.alter):
                self.column(c, table.name)
        for later in table.later:
            later()
        self.ops.extend(unread)

    def builder_calls(self, function: Node, builder: str) -> list[tuple[Node, list[Step], bool]]:
        """The calls on the table builder. Anything else in the callback is not understood."""
        body = function.child_by_field_name("body")
        nodes = [] if body is None else (
            list(body.named_children) if body.type == "statement_block" else [body])  # fmt: skip
        found: list[tuple[Node, list[Step], bool]] = []
        self.callback(nodes, builder, self.conditional, found)
        return found

    def callback(
        self, nodes: list[Node], builder: str, conditional: bool,
        found: list[tuple[Node, list[Step], bool]],
    ) -> None:  # fmt: skip
        for node in nodes:
            if node.type in ("if_statement", "else_clause", "statement_block"):
                branches = [c for c in node.named_children if c.type.endswith((
                    "_statement", "_clause", "_block"))]  # fmt: skip
                inside = conditional or node.type != "statement_block"
                self.callback(branches, builder, inside, found)
                continue
            inner = node
            if node.type in ("expression_statement", "return_statement") and node.named_children:
                inner = node.named_children[0]
            root, steps = chain(inner)
            if inner.type == "comment" or (inner is node and node.type == "empty_statement"):
                continue
            if steps and text(root) == builder:
                found.append((inner, steps, conditional))
            elif text(root) not in HARMLESS:
                self.opaque(node, "code in a table callback is not understood")

    def builder(
        self, node: Node, steps: list[Step], table: _Table, plain: str, create: bool
    ) -> None:
        first, rest = steps[0], steps[1:]
        try:
            known = self.builder_step(node, first, rest, table, plain, create)
        except (NotStatic, KeyError, IndexError):
            self.opaque(node, f"{first.name}() with names or options built at runtime")
            return
        if not known:
            self.opaque(node, f"{first.name}() is not understood")

    def builder_step(
        self, node: Node, first: Step, rest: list[Step], table: _Table, plain: str, create: bool
    ) -> bool:
        name, args = first.name, first.args
        if name == "timestamps":
            self.timestamps(node, args, table)
        elif name.lower() in KNEX_TYPES:
            self.column_call(node, first, rest, table, plain, create)
        elif name in ("index", "unique", "primary"):
            self.key(node, name, self.names(args[0]), args[1:], table, plain, create)
        elif name == "foreign":
            self.foreign(node, self.names(args[0]), args[1:], rest, table, plain)
        elif name in ("dropColumn", "dropColumns", "dropTimestamps"):
            if name == "dropTimestamps":
                camel = bool(args) and (true(args[0]) or "useCamelCase: true" in text(args[0]))
                columns = ["createdAt", "updatedAt"] if camel else ["created_at", "updated_at"]
            else:
                columns = [c for a in args for c in self.names(a)]
            for c in columns:
                self.later(table, OpKind.DROP_COLUMN, node, column=c)
        elif name == "renameColumn":
            self.later(table, OpKind.RENAME_COLUMN, node, column=self.name(args[0]),
                       new_name=self.name(args[1]))  # fmt: skip
        elif name in ("setNullable", "dropNullable"):
            null = name == "setNullable"
            self.later(table, OpKind.DROP_NOT_NULL if null else OpKind.SET_NOT_NULL, node,
                       column=self.name(args[0]), nullable=null)  # fmt: skip
        elif name in KNEX_DROPS:
            self.drop_key(node, name, args, table, plain)
        elif name == "check":
            self.later(table, OpKind.ADD_CONSTRAINT, node, constraint="check",
                       name=self.text(args[2]) if len(args) > 2 else None)  # fmt: skip
        elif name == "dropChecks":
            for check in (c for a in args for c in self.names(a)):
                self.later(table, OpKind.DROP_CONSTRAINT, node, constraint="check", name=check)
        elif name in KNEX_TABLE_OPTIONS:
            if not create:
                self.later(table, OpKind.METADATA, node)
        else:
            return False
        return True

    def later(self, table: _Table, kind: OpKind, node: Node, **fields: Any) -> None:
        given = {"table": table.name, "conditional": self.conditional, **fields}
        table.later.append(lambda: self.add(kind, node, **given))

    # -- columns -------------------------------------------------------------------------
    def column(self, c: _Column, table: str) -> None:
        base, mysql = c.types
        self.add(
            OpKind.ALTER_COLUMN if c.alter else OpKind.ADD_COLUMN, c.node, table=table,
            column=c.name, type=base, type_mysql=mysql if mysql != base else None,
            nullable=None if c.fixed_null else c.nullable is not False,
            default=c.default, generated=c.generated, conditional=c.conditional,
        )  # fmt: skip

    def timestamps(self, node: Node, args: list[Node], table: _Table) -> None:
        options = self.options(args[0]) if args else {}
        stated = [options.get(k) for k in ("useTimestamps", "defaultToNow", "useCamelCase")]
        given = stated if options else [*args, None, None, None]
        mysql = "timestamp" if true(given[0]) else "datetime"
        now = true(given[1])
        for name in ("createdAt", "updatedAt") if true(given[2]) else ("created_at", "updated_at"):
            table.columns.append(
                _Column(name, ("timestamptz", mysql), node, nullable=not now,
                        default=sql_default(NOW) if now else None)
            )  # fmt: skip

    def types(self, method: str, args: list[Node], rest: list[Step]) -> Types:
        kind = method.lower()
        base, mysql = KNEX_TYPES[kind]
        options = self.options(args[-1]) if args else {}
        size = self.number(args[0]) if args else None
        if kind == "specifictype":
            base = self.name(args[0])
        elif kind in ("string", "varchar", "char"):
            base = sized(base or "", size or 255)
        elif kind == "decimal" and not (args and text(args[0]) == "null"):
            scale = self.number(args[1]) if len(args) > 1 else None
            base = sized("numeric", size or 8, 2 if scale is None else scale)
        elif kind == "text" and args and not options:
            mysql = self.text(args[0])
        elif kind == "binary" and size:
            mysql = sized("varbinary", size)
        elif kind in ("datetime", "timestamp"):
            plain = text(options.get("useTz")) == "false" or (bool(args) and true(args[0]))
            digits = self.number(options.get("precision") or (args[1] if len(args) > 1 else None))
            base = sized("timestamp" if plain else "timestamptz", digits)
            mysql = sized(mysql or "", digits)
        elif kind in ("enu", "enum") and true(options.get("useNative")):
            base = self.text(options.get("enumName")) or base
        elif kind == "uuid" and true(options.get("useBinaryUuid")):
            mysql = "binary(16)"
        mysql = mysql or base
        if any(s.name == "unsigned" for s in rest) and mysql and "unsigned" not in mysql:
            mysql += " unsigned"
        return base, mysql

    def default(self, node: Node | None) -> DefaultKind:
        node = self.resolve(node)
        if node is None or text(node) == "null":
            return "null"
        root, steps = chain(node)
        if not steps or text(root) not in self.handles:
            return "constant"
        last = steps[-1]
        if last.name == "raw":
            return sql_default(self.text(last.args[0]))
        return sql_default({"now": NOW, "uuid": "gen_random_uuid()"}.get(last.name))

    def column_call(
        self, node: Node, first: Step, rest: list[Step], table: _Table, plain: str, create: bool
    ) -> None:
        kind = first.name.lower()
        names = first.args[:1]
        if kind in ("increments", "bigincrements") and (
            not names or self.resolve(names[0]).type == "object"  # type: ignore[union-attr]
        ):
            name = "id"
        else:
            name = self.name(names[0])
        c = _Column(name, self.types(first.name, first.args[1:], rest), node)
        c.conditional = self.conditional
        if kind in ("increments", "bigincrements"):
            c.generated, c.nullable = "serial", False
        for i, step in enumerate(rest):
            if step.name in ("notNullable", "notNull"):
                c.nullable = False
            elif step.name == "nullable":
                c.nullable = not (step.args and text(step.args[0]) == "false")
            elif step.name in ("defaultTo", "default"):
                c.default = self.default(step.args[0])
            elif step.name == "alter":
                options = self.options(step.args[0]) if step.args else {}
                c.alter, c.fixed_null = True, text(options.get("alterNullable")) == "false"
                if text(options.get("alterType")) == "false":
                    c.types = (None, None)
            elif step.name in ("index", "unique", "primary"):
                self.key(node, step.name, [name], step.args, table, plain, create)
            elif step.name == "references":
                self.foreign(node, [name], [], rest[i:], table, plain)
            elif step.name.startswith("check") and not create:
                self.later(table, OpKind.ADD_CONSTRAINT, node, constraint="check")
        table.columns.append(c)

    # -- keys ----------------------------------------------------------------------------
    @staticmethod
    def key_name(table: str, columns: list[str], kind: str) -> str:
        if kind == "pkey":
            return f"{table}_pkey"
        return "_".join([re.sub(r"[.-]", "_", table), *columns, kind]).lower()

    def stated_name(self, args: list[Node], key: str) -> str | None:
        """The name given as a string or in an options object."""
        if not args:
            return None
        node = self.resolve(args[0])
        if node is None or text(node) in ("null", "undefined"):
            return None
        if node.type != "object":
            return self.name(node)
        return self.name(found) if (found := pairs(node).get(key)) is not None else None

    def key(
        self, node: Node, kind: str, columns: list[str], args: list[Node], table: _Table,
        plain: str, create: bool,
    ) -> None:  # fmt: skip
        options = self.options(args[-1]) if args else {}
        if kind == "primary":
            if not create:
                name = self.stated_name(args, "constraintName") or f"{plain}_pkey"
                self.later(table, OpKind.ADD_CONSTRAINT, node, constraint="primary_key",
                           name=name, columns=columns)  # fmt: skip
            return
        name = self.stated_name(args, "indexName") or self.key_name(plain, columns, kind)
        if kind == "index" or text(options.get("useConstraint")) == "false":
            self.later(table, OpKind.CREATE_INDEX, node, name=name, columns=columns,
                       unique=kind == "unique")  # fmt: skip
        else:
            self.later(table, OpKind.ADD_CONSTRAINT, node, constraint="unique", name=name,
                       columns=columns)  # fmt: skip

    def foreign(
        self, node: Node, columns: list[str], args: list[Node], rest: list[Step], table: _Table,
        plain: str,
    ) -> None:  # fmt: skip
        name = self.stated_name(args, "keyName")
        target = None
        for step in rest:
            if step.name in ("inTable", "on"):
                target = self.name(step.args[0])
            elif step.name == "references" and target is None:
                first = self.names(step.args[0])[0]
                target = first.rsplit(".", 1)[0] if "." in first else None
            elif step.name == "withKeyName":
                name = self.name(step.args[0])
        if target is None:
            raise NotStatic
        table.references.append(target)
        self.later(table, OpKind.ADD_CONSTRAINT, node, constraint="foreign_key",
                   name=name or self.key_name(plain, columns, "foreign"), columns=columns,
                   ref_table=target)  # fmt: skip

    def drop_key(
        self, node: Node, method: str, args: list[Node], table: _Table, plain: str
    ) -> None:
        kind = KNEX_DROPS[method]
        if kind == "pkey":
            name = self.name(args[0]) if args else f"{plain}_pkey"
        elif len(args) > 1:
            name = self.name(args[1])
        else:
            name = self.key_name(plain, self.names(args[0]), kind)
        if kind == "index":
            self.later(table, OpKind.DROP_INDEX, node, name=name)
        else:
            kinds = {"unique": "unique", "foreign": "foreign_key", "pkey": "primary_key"}
            self.later(table, OpKind.DROP_CONSTRAINT, node, name=name, constraint=kinds[kind])


# -- Sequelize -------------------------------------------------------------------------------

SEQUELIZE_TYPES: dict[str, Types] = {
    "STRING": ("varchar", None), "CHAR": ("char", None), "TEXT": ("text", None),
    "CITEXT": ("citext", None), "INTEGER": ("integer", None), "BIGINT": ("bigint", None),
    "SMALLINT": ("smallint", None), "TINYINT": ("smallint", "tinyint"),
    "MEDIUMINT": ("integer", "mediumint"), "FLOAT": ("float", None), "REAL": ("real", None),
    "DOUBLE": ("double precision", None), "DECIMAL": ("decimal", None),
    "NUMERIC": ("decimal", None), "BOOLEAN": ("boolean", "tinyint(1)"),
    "DATE": ("timestamptz", "datetime"), "DATEONLY": ("date", None), "TIME": ("time", None),
    "JSON": ("json", None), "JSONB": ("jsonb", "json"), "BLOB": ("bytea", "blob"),
    "UUID": ("uuid", "char(36) binary"), "ENUM": ("enum", None), "HSTORE": ("hstore", None),
    "GEOMETRY": ("geometry", None), "INET": ("inet", None), "CIDR": ("cidr", None),
    "MACADDR": ("macaddr", None), "TSVECTOR": ("tsvector", None),
}  # fmt: skip
SEQUELIZE_READS = {"describeTable", "showAllTables", "showAllSchemas", "showIndex", "tableExists",
                   "getForeignKeyReferencesForTable", "select", "rawSelect",
                   "showConstraint"}  # fmt: skip
# The application makes these values, the column gets no default.
CLIENT_DEFAULTS = {"UUIDV1", "UUIDV4", "NOW"}


def _underscore(name: str) -> str:
    name = re.sub(r"([A-Z\d]+)([A-Z][a-z])", r"\1_\2", name)
    return re.sub(r"([a-z\d])([A-Z])", r"\1_\2", name).replace("-", "_").lower()


class _Sequelize(_Reader):
    def add(self, kind: OpKind, node: Node, **fields: Any) -> Any:
        """Only calls that get a transaction run in one."""
        given = any(
            a.type == "object" and any(
                p.type in ("pair", "shorthand_property_identifier")
                and text(p).split(":")[0].strip() == "transaction" for p in a.named_children
            ) for a in (arguments(node) if node.type == "call_expression" else [])
        )  # fmt: skip
        return super().add(kind, node, **{"in_transaction": given, **fields})

    def qualified(self, node: Node | None) -> str:
        node = self.resolve(node)
        if node is None or node.type != "object":
            return self.name(node)
        given = pairs(node)
        name = self.name(given.get("tableName") or given["name"])
        return f"{self.name(given['schema'])}.{name}" if "schema" in given else name

    def database(self, node: Node, steps: list[Step]) -> None:
        first, last = steps[0], steps[-1]
        if first.name == "sequelize":
            if last.name == "query":
                before = len(self.ops)
                self.sql(node, self.sql_text(last.args[0]))
                mark = any(
                    "transaction" in self.options(a) for a in last.args[1:]
                ) if len(last.args) > 1 else False  # fmt: skip
                for op in self.ops[before:]:
                    op.in_transaction = mark or op.in_transaction
            elif last.name == "transaction":
                for arg in last.args:
                    self.function(arg)
            elif last.called and last.name not in ("getDialect", "authenticate", "escape"):
                self.opaque(node, f"{last.name}() is not understood")
        elif len(steps) == 1 and first.called:
            if first.name not in SEQUELIZE_READS and not self.operation(node, first):
                self.opaque(node, f"{first.name}() is not understood")
        elif any(s.called for s in steps):
            self.opaque(node, f"{last.name}() is not understood")

    def sql_text(self, node: Node) -> Node:
        """The statement, also when written as ``{ query: "..." }``."""
        found = self.resolve(node)
        return pairs(found)["query"] if found is not None and found.type == "object" else node

    def operation(self, node: Node, step: Step) -> bool:
        name, args = step.name, step.args
        if name == "createTable":
            self.create_table(node, args)
        elif name == "dropTable":
            self.add(OpKind.DROP_TABLE, node, table=self.qualified(args[0]), if_exists=True)
        elif name == "renameTable":
            self.add(OpKind.RENAME_TABLE, node, table=self.qualified(args[0]),
                     new_name=self.qualified(args[1]))  # fmt: skip
        elif name == "addColumn":
            self.add(OpKind.ADD_COLUMN, node, table=self.qualified(args[0]),
                     **self.column(self.name(args[1]), args[2]))  # fmt: skip
        elif name == "changeColumn":
            self.change_column(node, args)
        elif name == "removeColumn":
            self.add(OpKind.DROP_COLUMN, node, table=self.qualified(args[0]),
                     column=self.name(args[1]))  # fmt: skip
        elif name == "renameColumn":
            self.add(OpKind.RENAME_COLUMN, node, table=self.qualified(args[0]),
                     column=self.name(args[1]), new_name=self.name(args[2]))  # fmt: skip
        elif name in ("addIndex", "removeIndex"):
            self.index(node, name, args)
        elif name == "addConstraint":
            self.constraint(node, args)
        elif name == "removeConstraint":
            self.add(OpKind.DROP_CONSTRAINT, node, table=self.qualified(args[0]),
                     name=self.name(args[1]))  # fmt: skip
        elif name in ("bulkInsert", "insert", "upsert"):
            self.add(OpKind.DATA_INSERT, node, table=self.qualified(args[name == "insert"]))
        elif name in ("bulkUpdate", "bulkDelete"):
            update = name == "bulkUpdate"
            where = self.resolve(args[1 + update]) if len(args) > 1 + update else None
            self.add(OpKind.DATA_UPDATE if update else OpKind.DATA_DELETE, node,
                     table=self.qualified(args[0]),
                     has_where=text(where) not in ("", "null", "undefined", "{}"))  # fmt: skip
        elif found := re.fullmatch(r"(create|drop)(Schema|Function|Trigger)", name):
            self.add(OpKind.CREATE_OBJECT if found[1] == "create" else OpKind.DROP_OBJECT, node,
                     object_type=found[2].lower(),
                     name=self.name(args[found[2] == "Trigger"]))  # fmt: skip
        else:
            return False
        return True

    def create_table(self, node: Node, args: list[Node]) -> None:
        columns, reference = [], None
        for key, value in pairs(self.resolve(args[1])).items():
            given = self.options(value)
            columns.append(self.name(given["field"]) if "field" in given else key)
            reference = reference or self.reference(given)
        self.add(OpKind.CREATE_TABLE, node, table=self.qualified(args[0]), columns=columns,
                 ref_table=reference, if_exists=True)  # fmt: skip

    def reference(self, given: dict[str, Node]) -> str | None:
        target = self.resolve(given.get("references"))
        if target is None:
            return None
        if target.type == "object":
            inner = pairs(target)
            return self.qualified(inner.get("model") or inner["table"])
        return self.name(target)

    def type(self, node: Node | None) -> tuple[Types, bool]:
        """The types, and whether the column counts up by itself is decided by the caller."""
        node = self.resolve(node)
        if node is None:
            return (None, None), False
        if node.type in ("string", "template_string"):
            return (self.text(node), None), True
        root, steps = chain(node)
        names = [text(root), *(s.name for s in steps)]
        kind = next((n for n in names if n in SEQUELIZE_TYPES or n in ("ARRAY", "VIRTUAL")), None)
        if kind is None:
            return (None, None), False
        args = [a for s in steps for a in s.args]
        if kind == "ARRAY":
            inner = self.type(args[0])[0][0] if args else None
            return (f"{inner}[]" if inner else None, None), True
        if kind == "VIRTUAL":
            return (None, None), False
        base, mysql = SEQUELIZE_TYPES[kind]
        sizes = [self.number(a) for a in args]
        if kind in ("STRING", "CHAR"):
            base = sized(base or "", sizes[0] if sizes and sizes[0] else 255)
        elif kind in ("DECIMAL", "NUMERIC", "FLOAT", "DOUBLE"):
            base = sized(base or "", *sizes)
        elif kind == "DATE" and sizes:
            mysql = sized("datetime", *sizes)
        elif kind in ("TEXT", "BLOB") and args:
            mysql = f"{self.text(args[0]) or ''}{kind.lower()}"
        mysql = mysql or base
        if "UNSIGNED" in names:
            mysql = f"{mysql} unsigned"
        return (base, mysql), True

    def column(self, name: str, node: Node) -> dict[str, Any]:
        found = self.resolve(node)
        given = pairs(found) if found is not None and found.type == "object" else {"type": node}
        (base, mysql), _ = self.type(given.get("type"))
        primary = true(given.get("primaryKey"))
        return {
            "column": name, "type": base, "type_mysql": mysql if mysql != base else None,
            "nullable": not primary and text(given.get("allowNull")) != "false",
            "default": self.default(given.get("defaultValue")),
            "generated": "serial" if true(given.get("autoIncrement")) else None,
            "unique": "unique" in given and text(given["unique"]) != "false",
            "ref_table": self.reference(given),
        }  # fmt: skip

    def default(self, node: Node | None) -> DefaultKind | None:
        node = self.resolve(node)
        if node is None or text(node) == "undefined":
            return None
        if text(node) == "null":
            return "null"
        root, steps = chain(node)
        last = steps[-1] if steps else None
        name = last.name if last else text(root)
        if name in CLIENT_DEFAULTS:
            return None
        if last is not None and last.name == "literal":
            return sql_default(self.text(last.args[0]))
        if last is not None and last.name in ("fn", "col"):
            return sql_default(f"{self.name(last.args[0])}()")
        return "constant"

    def change_column(self, node: Node, args: list[Node]) -> None:
        table, column = self.qualified(args[0]), self.name(args[1])
        fields = self.column(column, args[2])
        target, unique = fields.pop("ref_table"), fields.pop("unique")
        self.add(OpKind.ALTER_COLUMN, node, table=table, **fields)
        if unique:
            self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint="unique",
                     columns=[column])  # fmt: skip
        if target:
            self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint="foreign_key",
                     columns=[column], ref_table=target)  # fmt: skip

    def fields(self, node: Node | None) -> list[str]:
        """Index fields: names, ``{ name: "x" }``, or expressions, which have no name."""
        out = []
        node = self.resolve(node)
        for item in node.named_children if node is not None and node.type == "array" else []:
            if item.type == "object":
                given = pairs(item)
                out.append(self.name(given.get("name") or given.get("attribute")))
            elif item.type != "comment":
                out.append(self.name(item))
        if not out:
            raise NotStatic
        return out

    def index(self, node: Node, method: str, args: list[Node]) -> None:
        table, second = self.qualified(args[0]), self.resolve(args[1])
        options = self.options(args[-1])
        listed = second if second is not None and second.type == "array" else None
        if listed is None and method == "addIndex":
            listed = options["fields"]
        columns = self.fields(listed) if listed is not None else []
        plain = table.rsplit(".", 1)[-1]
        if method == "removeIndex" and not columns:
            name = self.name(second)
        elif (stated := options.get("name") or options.get("indexName")) is not None:
            name = self.name(stated)
        else:
            name = _underscore("_".join([plain, *columns]))
        online = true(options.get("concurrently"))
        if method == "removeIndex":
            self.add(OpKind.DROP_INDEX, node, table=table, name=name, concurrently=online,
                     if_exists=True)  # fmt: skip
            return
        unique = true(options.get("unique")) or (self.text(options.get("type")) or "") in (
            "UNIQUE", "unique")  # fmt: skip
        self.add(OpKind.CREATE_INDEX, node, table=table, name=name, columns=columns,
                 unique=unique, concurrently=online)  # fmt: skip

    def constraint(self, node: Node, args: list[Node]) -> None:
        table, options = self.qualified(args[0]), self.options(args[-1])
        second = self.resolve(args[1])
        listed = second if second is not None and second.type == "array" else options.get("fields")
        columns = self.fields(listed)
        kind = self.name(options["type"]).lower()
        endings = {"unique": "uk", "check": "ck", "primary key": "pk", "foreign key": "fk"}
        if kind not in endings:
            raise NotStatic
        target = self.reference(options) if kind == "foreign key" else None
        parts = [table, *columns, *([target] if target else []), endings[kind]]
        self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint=kind.replace(" ", "_"),
                 name=self.name(options["name"]) if "name" in options else "_".join(parts),
                 columns=[] if kind == "check" else columns, ref_table=target)  # fmt: skip


# -- TypeORM ---------------------------------------------------------------------------------

TYPEORM_READS = {"getTable", "getTables", "hasTable", "hasColumn", "hasSchema", "hasDatabase",
                 "getView", "getViews", "getCurrentSchema", "getCurrentDatabase", "release",
                 "connect", "isTransactionActive"}  # fmt: skip
CHANGED = ("TypeORM drops the column and adds it again when its type or length changes; "
           "otherwise it changes it in place.")  # fmt: skip
TYPEORM_DROPS = {"dropForeignKey": "foreign_key", "dropUniqueConstraint": "unique",
                 "dropCheckConstraint": "check", "dropExclusionConstraint": "exclusion",
}  # fmt: skip


class _TypeOrm(_Reader):
    def spec(self, node: Node | None) -> dict[str, Node]:
        """What is inside ``new TableColumn({...})`` or a plain object."""
        node = self.resolve(node)
        if node is not None and node.type == "new_expression":
            node = self.resolve(next(iter(arguments(node)), None))
        return pairs(node)

    def items(self, node: Node | None) -> list[Node]:
        node = self.resolve(node)
        if node is None:
            return []
        if node.type != "array":
            raise NotStatic
        return [n for n in node.named_children if n.type != "comment"]

    def table_name(self, node: Node | None) -> str:
        found = self.resolve(node)
        if found is not None and found.type == "new_expression":
            return self.name(self.spec(found)["name"])
        return self.name(found)

    def declared(self, name: str, value: Node | None) -> None:
        super().declared(name, value)
        _, steps = chain(value)
        if steps and steps[-1].name == "getTable" and steps[-1].args:
            self.constants[name] = steps[-1].args[0]  # used as the table from here on

    def key_name(self, prefix: str, table: str, parts: list[str]) -> str:
        key = f"{table.rsplit('.', 1)[-1]}_{'_'.join(sorted(parts))}"
        size = 27 if prefix in ("PK", "UQ", "FK") else 26
        digest = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()
        return f"{prefix}_{digest[:size]}"

    def database(self, node: Node, steps: list[Step]) -> None:
        last = steps[-1]
        if last.name == "query":
            self.sql(node, last.args[0])
        elif last.name in ("startTransaction", "commitTransaction"):
            self.in_transaction = last.name == "startTransaction"
        elif len(steps) == 1 and last.called:
            if last.name not in TYPEORM_READS and not self.operation(node, last):
                self.opaque(node, f"{last.name}() is not understood")
        elif any(s.called for s in steps):
            self.opaque(node, f"{last.name}() on {steps[0].name} is not analysed")

    def operation(self, node: Node, step: Step) -> bool:
        name, args = step.name, step.args
        if name == "createTable":
            self.create_table(node, args)
            return True
        if name in ("createSchema", "dropSchema"):
            self.add(OpKind.CREATE_OBJECT if name[0] == "c" else OpKind.DROP_OBJECT, node,
                     object_type="schema", name=self.name(args[0]))  # fmt: skip
            return True
        if not args or name in ("createView", "dropView", "createDatabase", "dropDatabase"):
            return False
        table = self.table_name(args[0])
        if name == "dropTable":
            self.add(OpKind.DROP_TABLE, node, table=table,
                     if_exists=len(args) > 1 and true(args[1]))  # fmt: skip
        elif name == "clearTable":
            self.add(OpKind.TRUNCATE_TABLE, node, table=table)
        elif name == "renameTable":
            self.add(OpKind.RENAME_TABLE, node, table=table, new_name=self.name(args[1]))
        elif name in ("addColumn", "addColumns"):
            for item in self.items(args[1]) if name == "addColumns" else [args[1]]:
                self.add_column(node if name == "addColumn" else item, table, self.spec(item))
        elif name in ("dropColumn", "dropColumns"):
            names = self.names(args[1]) if name == "dropColumns" else [self.column_name(args[1])]
            for column in names:
                self.add(OpKind.DROP_COLUMN, node, table=table, column=column)
        elif name == "renameColumn":
            self.add(OpKind.RENAME_COLUMN, node, table=table, column=self.column_name(args[1]),
                     new_name=self.column_name(args[2]))  # fmt: skip
        elif name == "changeColumn":
            self.change_column(node, table, self.column_name(args[1]), self.spec(args[2]))
        elif name in ("createIndex", "createIndices"):
            for item in self.items(args[1]) if name == "createIndices" else [args[1]]:
                self.index(node, table, self.spec(item))
        elif name == "dropIndex":
            self.add(OpKind.DROP_INDEX, node, table=table, name=self.given_name(args[1]))
        elif name in TYPEORM_DROPS:
            self.add(OpKind.DROP_CONSTRAINT, node, table=table, constraint=TYPEORM_DROPS[name],
                     name=self.given_name(args[1]))  # fmt: skip
        elif name in ("createForeignKey", "createForeignKeys"):
            for item in self.items(args[1]) if name.endswith("s") else [args[1]]:
                self.foreign_key(node, table, self.spec(item))
        elif name in ("createUniqueConstraint", "createCheckConstraint"):
            self.constraint(node, table, name, self.spec(args[1]))
        elif name == "createPrimaryKey":
            columns = self.names(args[1])
            self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint="primary_key",
                     name=self.key_name("PK", table, columns), columns=columns)  # fmt: skip
        else:
            return False
        return True

    def given_name(self, node: Node) -> str:
        found = self.resolve(node)
        if found is not None and found.type in ("new_expression", "object"):
            return self.name(self.spec(found)["name"])
        return self.name(found)

    column_name = given_name

    def add_column(self, node: Node, table: str, spec: dict[str, Node]) -> None:
        fields = self.column(spec)
        self.add(OpKind.ADD_COLUMN, node, table=table, **fields)
        if true(spec.get("isUnique")):
            columns = [fields["column"]]
            self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint="unique",
                     name=self.key_name("UQ", table, columns), columns=columns)  # fmt: skip

    def column(self, spec: dict[str, Node]) -> dict[str, Any]:
        kind = self.text(spec.get("type"))
        sizes = [self.number(spec.get(k)) for k in ("precision", "scale")]
        length = self.text(spec.get("length")) or text(spec.get("length"))
        if kind and length.isdigit():
            kind = sized(kind, int(length))
        elif kind:
            kind = sized(kind, *sizes)
        if kind and true(spec.get("isArray")):
            kind += "[]"
        generated = None
        if true(spec.get("isGenerated")):
            how = self.text(spec.get("generationStrategy")) or "increment"
            generated = {"increment": "serial", "identity": "identity"}.get(how)
        default: DefaultKind | None = None
        if (given := self.resolve(spec.get("default"))) is not None and text(given) != "undefined":
            if given.type in ("string", "template_string"):
                default = sql_default(self.text(given))  # TypeORM wants SQL here
            else:
                default = "null" if text(given) == "null" else "constant"
        return {
            "column": self.name(spec["name"]), "type": kind, "default": default,
            "nullable": true(spec.get("isNullable")) and not true(spec.get("isPrimary")),
            "generated": generated,
        }  # fmt: skip

    def change_column(self, node: Node, table: str, old: str, spec: dict[str, Node]) -> None:
        """Whether the type differs cannot be seen here, and then the data is lost."""
        fields = self.column(spec)
        new = fields["column"]
        with self.maybe():
            self.add(OpKind.DROP_COLUMN, node, table=table, column=old, note=CHANGED)
            self.add(OpKind.ADD_COLUMN, node, table=table, note=CHANGED, **fields)
            if new != old:
                self.add(OpKind.RENAME_COLUMN, node, table=table, column=old, new_name=new,
                         note=CHANGED)  # fmt: skip

    def create_table(self, node: Node, args: list[Node]) -> None:
        spec = self.spec(args[0])
        table = self.name(spec["name"])
        columns = [self.name(self.spec(c)["name"]) for c in self.items(spec.get("columns"))]
        keys = [self.spec(k) for k in self.items(spec.get("foreignKeys"))]
        reference = next((self.name(k["referencedTableName"]) for k in keys), None)
        self.add(OpKind.CREATE_TABLE, node, table=table, columns=columns, ref_table=reference,
                 if_exists=len(args) > 1 and true(args[1]))  # fmt: skip
        if len(args) < 4 or text(args[3]) != "false":
            for item in self.items(spec.get("indices")):
                self.index(item, table, self.spec(item))

    def index(self, node: Node, table: str, spec: dict[str, Node]) -> None:
        columns = self.names(spec["columnNames"])
        where = [self.name(spec["where"])] if "where" in spec else []
        if "name" in spec:
            name = self.name(spec["name"])
        else:
            key = f"{table.rsplit('.', 1)[-1]}_{'_'.join([*sorted(columns), *where])}"
            digest = hashlib.sha1(key.encode(), usedforsecurity=False).hexdigest()
            name = f"IDX_{digest[:26]}"
        self.add(OpKind.CREATE_INDEX, node, table=table, name=name, columns=columns,
                 unique=true(spec.get("isUnique")),
                 concurrently=true(spec.get("isConcurrent")))  # fmt: skip

    def foreign_key(self, node: Node, table: str, spec: dict[str, Node]) -> None:
        columns = self.names(spec["columnNames"])
        name = self.name(spec["name"]) if "name" in spec else self.key_name("FK", table, columns)
        self.add(OpKind.ADD_CONSTRAINT, node, table=table, constraint="foreign_key", name=name,
                 columns=columns, ref_table=self.name(spec["referencedTableName"]))  # fmt: skip

    def constraint(self, node: Node, table: str, method: str, spec: dict[str, Node]) -> None:
        unique = method == "createUniqueConstraint"
        columns = self.names(spec["columnNames"]) if unique else []
        parts = columns if unique else [self.name(spec["expression"])]
        name = self.name(spec["name"]) if "name" in spec else (
            self.key_name("UQ" if unique else "CHK", table, parts))  # fmt: skip
        self.add(OpKind.ADD_CONSTRAINT, node, table=table, name=name, columns=columns,
                 constraint="unique" if unique else "check")  # fmt: skip


# -- finding ``up`` --------------------------------------------------------------------------


def _class_up(root: Node) -> tuple[Node | None, bool]:
    """``up`` of the migration class, and whether it asks for no transaction."""
    for body in (n for n in walk(root) if n.type == "class_body"):
        up, outside = None, False
        for member in body.named_children:
            if member.type == "method_definition" and text(member.child_by_field_name("name")) == (
                "up"
            ):
                up = member
            elif member.type in ("public_field_definition", "field_definition"):
                compact = re.sub(r"\s", "", text(member))
                outside = outside or bool(re.search(r"transaction(:\w+)?=false", compact))
        if up is not None:
            return up, outside
    return None, False


def _exported_up(root: Node) -> tuple[Node | None, dict[str, Node], dict[str, Node]]:
    """``up`` of a CommonJS or ES module, its functions and its constants."""
    functions: dict[str, Node] = {}
    constants: dict[str, Node] = {}
    up: Node | None = None
    objects: list[Node] = []
    for top in root.named_children:
        node = top
        default = top.type == "export_statement" and any(c.type == "default" for c in top.children)
        if top.type == "export_statement":
            node = top.child_by_field_name("declaration") or (
                top.child_by_field_name("value") or top
            )
        if default and node.type == "object":
            objects.append(node)
        elif node.type == "function_declaration":
            functions[text(node.child_by_field_name("name"))] = node
        elif node.type in ("lexical_declaration", "variable_declaration"):
            for item in (n for n in node.named_children if n.type == "variable_declarator"):
                name, value = (
                    text(item.child_by_field_name("name")),
                    unwrap(item.child_by_field_name("value")),
                )
                if value is not None:
                    (functions if value.type in FUNCTIONS else constants)[name] = value
        elif node.type == "expression_statement" and node.named_children:
            inner = node.named_children[0]
            if inner.type != "assignment_expression":
                continue
            left = text(inner.child_by_field_name("left"))
            right = unwrap(inner.child_by_field_name("right"))
            if right is not None and right.type == "assignment_expression":  # a = exports.up = ...
                right = unwrap(right.child_by_field_name("right"))
            if left in ("exports.up", "module.exports.up"):
                up = right
            elif left in ("module.exports", "exports", "exports.default") and right is not None:
                objects.append(right)
    for given in objects:
        found: Node | None = constants.get(text(given), given)
        if found is not None and found.type == "object":
            try:
                up = pairs(found).get("up", up)
            except NotStatic:
                continue
    if up is None:
        up = functions.get("up")
    if up is None:
        up = next(filter(None, map(_wrapped_up, objects)), None)
    elif text(up) in functions:
        up = functions[text(up)]
    return up, functions, constants


def _wrapped_up(node: Node) -> Node | None:
    """``up`` in ``module.exports = someWrapper(async function up(knex) {...}, down)``."""
    if node.type != "call_expression":
        return None
    given = arguments(node)
    first = unwrap(given[0]) if given else None
    return first if first is not None and first.type in FUNCTIONS else None


def parse_javascript_migration(
    root: Node, strings: Strings, tool: str, path: str = "", load: Loader | None = None
) -> Script:
    up, outside = _class_up(root) if tool == "typeorm" else (None, False)
    exported, functions, constants = _exported_up(root)
    up = up or exported
    literal = {k: v for k, v in constants.items() if v.type in (*LITERALS, "binary_expression")}
    if tool == "knex":
        config = re.sub(r"\s", "", text(root))
        outside = bool(re.search(r"config(:\w+)?=\{transaction:false", config))
    readers: dict[str, type[_Reader]] = {
        "knex": _Knex, "sequelize": _Sequelize, "typeorm": _TypeOrm}  # fmt: skip
    reader = readers[tool](strings, not outside and tool != "sequelize", literal)
    if up is None or up.type not in FUNCTIONS:
        reader.opaque(root, NO_UP)
        return Script(operations=reader.ops)
    reader.helpers = {k: v for k, v in functions.items() if k not in ("up", "down")}
    for body in (n for n in walk(root) if n.type == "class_body"):
        for member in body.named_children:
            if member.type == "method_definition":
                method = text(member.child_by_field_name("name"))
                if method not in ("up", "down"):
                    reader.helpers[f"this.{method}"] = member
    if load is not None:
        reader.modules = Modules(load)
        reader.module = read_module(path, root)
        reader.constants = reader.literals(reader.module) | reader.constants
    reader.function(up, *parameters(up)[:1])
    return Script(operations=reader.ops)
