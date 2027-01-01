"""Read Entity Framework Core migrations from their syntax tree (never executed).

Only ``Up()`` is read. ``dotnet ef`` writes the provider's own column types into the code, so
types are taken as written.
"""

from __future__ import annotations

import re
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis.migrations.code import NotStatic, Recorder, Strings, sized, sql_default
from dbchangelab_analysis.migrations.model import DefaultKind, OpKind, Script
from dbchangelab_analysis.parsing import StringValue, text

# What the parameters are called when they are given by position.
POSITIONS = {
    "CreateTable": ("name", "columns", "schema", "constraints"),
    "DropTable": ("name", "schema"), "RenameTable": ("name", "schema", "newName", "newSchema"),
    "AddColumn": ("name", "table", "type", "unicode", "maxLength", "rowVersion", "schema",
                  "nullable", "defaultValue", "defaultValueSql", "computedColumnSql"),
    "AlterColumn": ("name", "table", "type", "unicode", "maxLength", "rowVersion", "schema",
                    "nullable", "defaultValue", "defaultValueSql", "computedColumnSql"),
    "Column": ("type", "unicode", "maxLength", "rowVersion", "name", "nullable"),
    "DropColumn": ("name", "table", "schema"),
    "RenameColumn": ("name", "table", "newName", "schema"),
    "RenameIndex": ("name", "newName", "table", "schema"),
    "CreateIndex": ("name", "table", "column", "schema", "unique", "filter"),
    "DropIndex": ("name", "table", "schema"),
    "AddForeignKey": ("name", "table", "column", "principalTable", "schema", "principalSchema"),
    "AddPrimaryKey": ("name", "table", "column", "schema"),
    "AddUniqueConstraint": ("name", "table", "column", "schema"),
    "AddCheckConstraint": ("name", "table", "sql", "schema"),
    "InsertData": ("table",), "UpdateData": ("table",), "DeleteData": ("table",),
    "Sql": ("sql", "suppressTransaction"),
}  # fmt: skip
DROPS = {"DropForeignKey": "foreign_key", "DropPrimaryKey": "primary_key",
         "DropUniqueConstraint": "unique", "DropCheckConstraint": "check"}  # fmt: skip
OBJECTS = {
    "EnsureSchema": (OpKind.CREATE_OBJECT, "schema"), "DropSchema": (OpKind.DROP_OBJECT, "schema"),
    "CreateSequence": (OpKind.CREATE_OBJECT, "sequence"),
    "DropSequence": (OpKind.DROP_OBJECT, "sequence"),
    "AlterSequence": (OpKind.ALTER_OBJECT, "sequence"),
    "RestartSequence": (OpKind.ALTER_OBJECT, "sequence"),
    "RenameSequence": (OpKind.ALTER_OBJECT, "sequence"),
}  # fmt: skip
CLR_TYPES = {
    "int": "integer", "long": "bigint", "short": "smallint", "bool": "boolean",
    "decimal": "numeric", "double": "double precision", "float": "real", "Guid": "uuid",
    "DateOnly": "date", "TimeOnly": "time",
}  # fmt: skip
CONCURRENTLY = "CreatedConcurrently"

Arguments = dict[str, Node]


def _split(call: Node) -> tuple[Node | None, str, str | None]:
    """Receiver, method name and type argument of a call."""
    function = call.child_by_field_name("function")
    if function is None or function.type != "member_access_expression":
        return None, text(function), None
    name = function.child_by_field_name("name")
    generic = None
    if name is not None and name.type == "generic_name":
        listed = next((c for c in name.named_children if c.type == "type_argument_list"), None)
        generic = text(listed.named_children[0]) if listed and listed.named_children else None
        name = name.named_children[0]
    return function.child_by_field_name("expression"), text(name), generic


def _arguments(call: Node, method: str) -> Arguments:
    listed = call.child_by_field_name("arguments")
    order = POSITIONS.get(method, ("name", "table", "schema"))
    out: Arguments = {}
    for i, arg in enumerate(
        a for a in (listed.named_children if listed else []) if a.type == "argument"
    ):
        stated = text(arg.child_by_field_name("name"))
        name = stated or (order[i] if i < len(order) else f"#{i}")
        if arg.named_children:
            out[name] = arg.named_children[-1]
    return out


def _annotations(call: Node) -> tuple[Node, dict[str, Node], set[str]]:
    """The call under ``.Annotation(...)``: itself, new annotations, names of old ones."""
    new: dict[str, Node] = {}
    old: set[str] = set()
    while True:
        receiver, method, _ = _split(call)
        if method not in ("Annotation", "OldAnnotation") or receiver is None:
            return call, new, old
        listed = call.child_by_field_name("arguments")
        args = [a.named_children[-1] for a in listed.named_children if a.named_children] if (
            listed) else []  # fmt: skip
        if args:
            key = text(args[0]).strip('"')
            if method == "Annotation":
                new[key] = args[-1]
            else:
                old.add(key)
        call = receiver


def _true(node: Node | None) -> bool:
    return node is not None and text(node) == "true"


def _generated(annotations: dict[str, Node]) -> Any:
    for key, value in annotations.items():
        if key.endswith("ValueGenerationStrategy"):
            what = text(value)
            if "Identity" in what:
                return "auto_increment" if key.startswith("MySql") else "identity"
            return "serial" if "Serial" in what else None
        if key == "SqlServer:Identity":
            return "identity"
        if key == "Sqlite:Autoincrement":
            return "auto_increment"
    return None


class _EfCore(Recorder):
    def __init__(self, strings: Strings, builder: str) -> None:
        super().__init__(strings, True)
        self.builder = builder
        self.locals: dict[str, StringValue | None] = {}

    def text(self, node: Node | None) -> str | None:
        if node is not None and node.type == "identifier" and text(node) in self.locals:
            known = self.locals[text(node)]
            return known.value if known and not known.dynamic else None
        return super().text(node)

    def option(self, args: Arguments, key: str) -> str | None:
        node = args.get(key)
        return None if node is None or text(node) == "null" else self.name(node)

    def qualified(self, args: Arguments, key: str = "table", schema: str = "schema") -> str:
        name, prefix = self.name(args[key]), self.option(args, schema)
        return f"{prefix}.{name}" if prefix else name

    def columns(self, args: Arguments) -> list[str]:
        node = args.get("columns") or args["column"]
        inner = [c for c in _walk(node) if c.type.endswith("string_literal") or (
            c.type == "invocation_expression" and text(c).startswith("nameof"))]  # fmt: skip
        if node.type in ("string_literal", "identifier") or not inner:
            return [self.name(node)]
        return [self.name(n) for n in inner]

    # -- statements ----------------------------------------------------------------------
    def body(self, nodes: list[Node]) -> None:
        before = self.conditional
        for node in nodes:
            self.statement(node)
            if node.type == "if_statement" and any(
                n.type == "return_statement" for n in _walk(node)
            ):
                self.conditional = True  # what follows may not run
        self.conditional = before

    def statement(self, node: Node) -> None:
        kind = node.type
        if kind == "expression_statement" and node.named_children:
            inner = node.named_children[0]
            if inner.type == "invocation_expression":
                self.call(inner)
            elif inner.type != "assignment_expression":
                self.opaque(node, "a statement in Up() is not understood")
        elif kind == "block":
            self.body(list(node.named_children))
        elif kind == "local_declaration_statement":
            for item in (n for n in _walk(node) if n.type == "variable_declarator"):
                name = text(item.child_by_field_name("name"))
                self.locals[name] = self.strings(item.named_children[-1])
        elif kind in ("if_statement", "for_statement", "foreach_statement", "while_statement",
                      "try_statement", "switch_statement", "using_statement", "else_clause",
                      "catch_clause", "finally_clause", "switch_body",
                      "switch_section"):  # fmt: skip
            with self.maybe():
                for child in node.named_children:
                    if child.type.endswith(("_statement", "_clause", "_section", "_body")) or (
                        child.type == "block"
                    ):
                        self.statement(child)
        elif kind not in ("comment", "return_statement", "empty_statement", "break_statement",
                          "preproc_region", "preproc_endregion", "throw_statement"):  # fmt: skip
            self.opaque(node, f"{kind.replace('_', ' ')} in Up() is not understood")

    def call(self, whole: Node) -> None:
        call, annotations, old = _annotations(whole)
        receiver, method, generic = _split(call)
        if text(receiver) != self.builder:
            self.opaque(whole, f"calls {method}(), which is not followed")
            return
        args = _arguments(call, method)
        try:
            if not self.operation(whole, method, args, generic, annotations, old):
                self.opaque(whole, f"{method}() is not understood")
        except (NotStatic, KeyError):
            self.opaque(whole, f"{method}() with names built at runtime")

    def operation(
        self, call: Node, method: str, args: Arguments, generic: str | None,
        annotations: dict[str, Node], old: set[str],
    ) -> bool:  # fmt: skip
        if method == "Sql":
            outside = _true(args.get("suppressTransaction"))
            self.sql(call, args["sql"], in_transaction=False if outside else None)
        elif method == "CreateTable":
            self.create_table(call, args)
        elif method == "DropTable":
            self.add(OpKind.DROP_TABLE, call, table=self.qualified(args, "name"))
        elif method == "RenameTable":
            self.rename_table(call, args)
        elif method == "AddColumn":
            self.add(OpKind.ADD_COLUMN, call, table=self.qualified(args),
                     **self.column(args, generic, annotations))  # fmt: skip
        elif method == "AlterColumn":
            self.alter_column(call, args, generic)
        elif method == "DropColumn":
            self.add(OpKind.DROP_COLUMN, call, table=self.qualified(args),
                     column=self.name(args["name"]))  # fmt: skip
        elif method == "RenameColumn":
            self.add(OpKind.RENAME_COLUMN, call, table=self.qualified(args),
                     column=self.name(args["name"]),
                     new_name=self.name(args["newName"]))  # fmt: skip
        elif method in ("CreateIndex", "DropIndex", "RenameIndex"):
            self.index(call, method, args, annotations)
        elif method == "AddForeignKey":
            self.add(OpKind.ADD_CONSTRAINT, call, constraint="foreign_key",
                     name=self.name(args["name"]), table=self.qualified(args),
                     ref_table=self.qualified(args, "principalTable", "principalSchema"),
                     columns=self.columns(args))  # fmt: skip
        elif method in ("AddPrimaryKey", "AddUniqueConstraint", "AddCheckConstraint"):
            kind = {"AddPrimaryKey": "primary_key", "AddUniqueConstraint": "unique"}.get(method)
            self.add(OpKind.ADD_CONSTRAINT, call, constraint=kind or "check",
                     name=self.name(args["name"]), table=self.qualified(args),
                     columns=self.columns(args) if kind else [])  # fmt: skip
        elif method in DROPS:
            self.add(OpKind.DROP_CONSTRAINT, call, constraint=DROPS[method],
                     name=self.name(args["name"]), table=self.qualified(args))  # fmt: skip
        elif method in ("InsertData", "UpdateData", "DeleteData"):
            kinds = {"I": OpKind.DATA_INSERT, "U": OpKind.DATA_UPDATE, "D": OpKind.DATA_DELETE}
            self.add(kinds[method[0]], call, table=self.qualified(args),
                     has_where=None if method == "InsertData" else True)  # fmt: skip
        elif method in OBJECTS:
            kind_of, what = OBJECTS[method]
            self.add(kind_of, call, object_type=what, name=self.qualified(args, "name"))
        elif method == "AlterDatabase":
            self.alter_database(call, annotations, old)
        elif method == "AlterTable":
            self.add(OpKind.METADATA, call, table=self.qualified(args, "name"))
        else:
            return False
        return True

    # -- tables and columns --------------------------------------------------------------
    def create_table(self, call: Node, args: Arguments) -> None:
        columns, reference, keys = [], None, None
        fields = next((n for n in _walk(args["columns"])
                       if n.type == "anonymous_object_creation_expression"), None)  # fmt: skip
        if fields is None:
            raise NotStatic
        member = ""
        for part in fields.named_children:  # Id = table.Column<int>(...)
            if part.type == "identifier":
                member = text(part)
            elif part.type == "invocation_expression":
                inner = _arguments(_annotations(part)[0], "Column")
                columns.append(self.option(inner, "name") or member)
        keys = args.get("constraints")
        for found in _walk(keys) if keys is not None else []:
            if found.type == "invocation_expression" and _split(found)[1] == "ForeignKey":
                given = _arguments(found, "ForeignKey")
                if "principalTable" in given and reference is None:
                    reference = self.qualified(given, "principalTable", "principalSchema")
        self.add(OpKind.CREATE_TABLE, call, table=self.qualified(args, "name"), columns=columns,
                 ref_table=reference)  # fmt: skip

    def rename_table(self, call: Node, args: Arguments) -> None:
        table = self.qualified(args, "name")
        moved, renamed = self.option(args, "newSchema"), self.option(args, "newName")
        if moved is not None and moved != self.option(args, "schema"):
            self.opaque(call, "moves a table to another schema")
        elif renamed is not None:
            self.add(OpKind.RENAME_TABLE, call, table=table, new_name=renamed)

    def type(self, args: Arguments, generic: str | None, prefix: str = "") -> str | None:
        def key(name: str) -> str:
            return f"{prefix}{name[0].upper()}{name[1:]}" if prefix else name

        if (stated := self.option(args, key("type"))) is not None:
            return stated
        size = args.get(key("maxLength"))
        clr = (generic or "").rstrip("?").rsplit(".", 1)[-1]
        if clr.lower() == "string":
            length = text(size)
            return sized("varchar", int(length)) if length.isdigit() else "text"
        return CLR_TYPES.get(clr)

    def default(self, args: Arguments, prefix: str = "") -> DefaultKind | None:
        value, sql = ("oldDefaultValue", "oldDefaultValueSql") if prefix else (
            "defaultValue", "defaultValueSql")  # fmt: skip
        if sql in args and text(args[sql]) != "null":
            return sql_default(self.text(args[sql]))
        if value in args and text(args[value]) != "null":
            return "constant"
        return None

    def column(
        self, args: Arguments, generic: str | None, annotations: dict[str, Node]
    ) -> dict[str, Any]:
        generated = _generated(annotations)
        if "computedColumnSql" in args:
            generated = "stored" if _true(args.get("stored")) else "virtual"
        return {
            "column": self.name(args["name"]), "type": self.type(args, generic),
            "nullable": _true(args.get("nullable")), "default": self.default(args),
            "generated": generated,
        }  # fmt: skip

    def alter_column(self, call: Node, args: Arguments, generic: str | None) -> None:
        """Only what differs from the ``old...`` arguments is a change."""
        where = {"table": self.qualified(args), "column": self.name(args["name"])}
        before = len(self.ops)
        old_clr = re.sub(r"^typeof\((.*)\)$", r"\1", text(args.get("oldClrType"))) or None
        new = self.type(args, generic)
        if new != self.type(args, old_clr or generic, "old"):
            self.add(OpKind.ALTER_COLUMN_TYPE, call, type=new, **where)
        nullable, was = _true(args.get("nullable")), _true(args.get("oldNullable"))
        if nullable != was:
            if not nullable and self.default(args) is not None:  # EF first fills the NULLs
                self.add(OpKind.DATA_UPDATE, call, table=where["table"], has_where=True)
            self.add(OpKind.DROP_NOT_NULL if nullable else OpKind.SET_NOT_NULL, call,
                     nullable=nullable, **where)  # fmt: skip
        pairs = (("defaultValue", "oldDefaultValue"), ("defaultValueSql", "oldDefaultValueSql"))
        if any(text(args.get(a)) != text(args.get(b)) for a, b in pairs):
            kind = self.default(args)
            self.add(OpKind.SET_DEFAULT if kind else OpKind.DROP_DEFAULT, call, default=kind,
                     **where)  # fmt: skip
        if len(self.ops) == before:
            self.add(OpKind.METADATA, call, **where)

    # -- the rest ------------------------------------------------------------------------
    def index(self, call: Node, method: str, args: Arguments, annotations: dict[str, Node]) -> None:
        name = self.name(args["name"])
        table = self.qualified(args) if "table" in args else None
        if method == "RenameIndex":
            self.add(OpKind.ALTER_OBJECT, call, object_type="index", table=table, name=name,
                     new_name=self.name(args["newName"]))  # fmt: skip
        elif method == "DropIndex":
            self.add(OpKind.DROP_INDEX, call, table=table, name=name)
        else:
            online = any(k.endswith(CONCURRENTLY) and _true(v) for k, v in annotations.items())
            op = self.add(OpKind.CREATE_INDEX, call, table=table, name=name,
                          columns=self.columns(args), unique=_true(args.get("unique")),
                          concurrently=online)  # fmt: skip
            if online:
                op.in_transaction = False

    def alter_database(self, call: Node, annotations: dict[str, Node], old: set[str]) -> None:
        found = False
        for key in [*annotations, *(k for k in old if k not in annotations)]:
            match = re.match(r"Npgsql:(PostgresExtension|Enum):([^,\s]+)", key)
            if match is None or (key in annotations and key in old):
                continue
            found = True
            what = "extension" if match[1] == "PostgresExtension" else "type"
            kind = OpKind.CREATE_OBJECT if key in annotations else OpKind.DROP_OBJECT
            self.add(kind, call, object_type=what, name=match[2], if_exists=what == "extension")
        if not found:
            self.add(OpKind.METADATA, call)


def _walk(node: Node) -> list[Node]:
    out, stack = [], [node]
    while stack:
        n = stack.pop()
        out.append(n)
        stack.extend(reversed(n.named_children))
    return out


def parse_efcore_migration(node: Node, strings: Strings) -> Script:
    """``node``: the class that inherits from ``Migration``."""
    body = node.child_by_field_name("body")
    for member in body.named_children if body else []:
        if member.type != "method_declaration" or text(member.child_by_field_name("name")) != "Up":
            continue
        listed = member.child_by_field_name("parameters")
        first = next((c for c in listed.named_children if c.type == "parameter"), None) if (
            listed) else None  # fmt: skip
        reader = _EfCore(strings, text(first.child_by_field_name("name")) if first else "")
        block = member.child_by_field_name("body")
        if block is not None and block.type == "block":
            reader.body(list(block.named_children))
        elif block is not None:  # => migrationBuilder.Sql("...")
            for call in (n for n in block.named_children if n.type == "invocation_expression"):
                reader.call(call)
        return Script(operations=reader.ops)
    return Script()
