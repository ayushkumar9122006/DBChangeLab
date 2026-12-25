"""Kotlin: what the Java detector knows (JDBC, Spring, JPA, MongoDB, Redis), read from Kotlin
syntax, and Kotlin's own libraries: Exposed tables and entities, and Ktor routes."""

from __future__ import annotations

import re
from collections.abc import Iterator

from tree_sitter import Node

from dbchangelab_analysis.detectors.base import Export, FileContext
from dbchangelab_analysis.detectors.common import DDL, D, R, W, model_definition
from dbchangelab_analysis.detectors.java import JavaDetector, Type, _Scope
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Family,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import DYNAMIC, StringValue, text, walk

DETECTOR = "kotlin"
VERSION = "1"

EXPOSED_TABLES = {
    "Table", "IdTable", "IntIdTable", "LongIdTable", "UUIDTable", "UIntIdTable", "ULongIdTable",
    "CompositeIdTable",
}  # fmt: skip
EXPOSED_OPERATIONS = {
    "selectAll": R, "select": R, "slice": R, "exists": R, "insert": W, "insertAndGetId": W,
    "insertIgnore": W, "insertIgnoreAndGetId": W, "insertReturning": W, "batchInsert": W,
    "batchUpsert": W, "upsert": W, "replace": W, "update": W, "updateReturning": W,
    "deleteWhere": D, "deleteAll": D, "deleteIgnoreWhere": D, "deleteReturning": D,
}  # fmt: skip
EXPOSED_DAO = {
    "all": R, "find": R, "findById": R, "get": R, "count": R, "wrapRows": R, "new": W,
    "findByIdAndUpdate": W, "findSingleByAndUpdate": W,
}  # fmt: skip
EXPOSED_SCHEMA = {
    "create", "drop", "createMissingTablesAndColumns", "createStatements", "dropStatements",
}  # fmt: skip
EXPOSED_JOINS = {"innerJoin", "leftJoin", "rightJoin", "fullJoin", "crossJoin", "join"}
HTTP = {"get", "post", "put", "patch", "delete", "head", "options"}
_MODIFIERS = {"modifiers", "property_delegate", "getter", "setter", "type_constraints"}
_CASTS = {"!!"}


class KotlinDetector(JavaDetector):
    detector = DETECTOR
    classes = {"class_declaration", "object_declaration"}
    call_type = "call_expression"
    field_types = ("property_declaration",)
    method_types = ("function_declaration",)
    variable_types = ("parameter", "property_declaration")

    def run(self) -> None:
        self._imports()
        self.ctx.seed_packages()
        top = _Scope()
        self.functions: set[str] = set()
        for node in self.root.named_children:
            if node.type in self.field_types:
                self._declare(node, top)
            elif node.type in self.method_types:
                self.functions.add(text(node.child_by_field_name("name")))
        self.top = top
        for node in walk(self.root):
            if node.type in self.classes and (names := self._enclosing(node)) is not None:
                self._class(node, ".".join(names))
        for node in self.root.named_children:
            if node.type in self.method_types:
                self._method(node, "", top, None, None)
        self._exposed()
        self._ktor()

    def _imports(self) -> None:
        for node in self.root.named_children:
            if node.type == "package_header" and node.named_children:
                self.ctx.namespace = text(node.named_children[-1])
            if node.type != "import" or not node.named_children:
                continue
            name = text(node.named_children[0]).replace("`", "")
            self.imported.add(name)
            if not text(node).rstrip().endswith("*"):
                alias = node.named_children[-1] if len(node.named_children) > 1 else None
                simple = name.rsplit(".", 1)[-1]
                self.ctx.local_imports[text(alias) or simple] = (name, simple)
            self._library(node, name + ".")

    # -- how this language's tree is read ---------------------------------------------------
    def type_of(self, node: Node | None) -> Type:
        while node is not None and node.type in (
            "nullable_type",
            "type_projection",
            "parenthesized_type",
        ):
            node = next((c for c in node.named_children if c.type.endswith("type")), None)
        if node is None or node.type != "user_type":
            return "", []
        names = [c for c in node.named_children if c.type == "identifier"]
        args = next((c for c in node.named_children if c.type == "type_arguments"), None)
        inner = [self.type_of(c)[0] for c in args.named_children] if args else []
        return text(names[-1]) if names else "", inner

    def args(self, call: Node) -> list[Node]:
        values = next((c for c in call.named_children if c.type == "value_arguments"), None)
        out = []
        for argument in values.named_children if values else []:
            if argument.type == "value_argument" and argument.named_children:
                out.append(argument.named_children[-1])
        return out

    def named(self, call: Node) -> dict[str, Node]:
        """Arguments by name; the first unnamed one is ``value``."""
        values = next((c for c in call.named_children if c.type == "value_arguments"), None)
        out: dict[str, Node] = {}
        for argument in values.named_children if values else []:
            children = argument.named_children
            if len(children) == 2 and any(text(c) == "=" for c in argument.children):
                out[text(children[0])] = children[1]
            elif children:
                out.setdefault("value", children[-1])
        return out

    def name(self, call: Node) -> str:
        callee = call.named_children[0] if call.named_children else None
        if callee is None:
            return ""
        if callee.type == "navigation_expression":
            return text(callee.named_children[-1])
        return text(callee) if callee.type == "identifier" else ""

    def receiver(self, call: Node) -> Node | None:
        callee = call.named_children[0] if call.named_children else None
        if callee is None or callee.type != "navigation_expression":
            return None
        node = callee.named_children[0]
        while node.type == "unary_expression" and node.named_children:  # value!!
            node = node.named_children[0]
        return node

    def _leaf(self, node: Node | None) -> str:
        if node is not None and node.type == "navigation_expression":
            first, last = node.named_children[0], node.named_children[-1]
            return text(last) if first.type == "this_expression" else ""
        return text(node) if node is not None and node.type == "identifier" else ""

    def members(self, node: Node) -> list[Node]:
        out: list[Node] = []
        for body in (c for c in node.named_children if c.type == "class_body"):
            for member in body.named_children:
                if member.type == "companion_object":
                    out.extend(self.members(member))
                else:
                    out.append(member)
        return out

    def parameters(self, node: Node) -> list[Node]:
        header = next((c for c in node.named_children if c.type == "primary_constructor"), None)
        listed = header.named_children[-1] if header and header.named_children else None
        return [c for c in listed.named_children if c.type == "class_parameter"] if listed else []

    def supertypes(self, node: Node) -> list[tuple[Type, Node | None]]:
        """(type, constructor call) of everything after the colon."""
        out: list[tuple[Type, Node | None]] = []
        for listed in (c for c in node.named_children if c.type == "delegation_specifiers"):
            for item in listed.named_children:
                inner = item.named_children[0] if item.named_children else None
                if inner is None:
                    continue
                if inner.type == "constructor_invocation":
                    out.append((self.type_of(inner.named_children[0]), inner))
                else:
                    out.append((self.type_of(inner), None))
        return out

    def parents(self, node: Node) -> list[Type]:
        return [kind for kind, _ in self.supertypes(node)]

    def field_name(self, node: Node, member: Node) -> str | None:
        name, kind, value = self._variable(member)
        if member.type == "class_parameter":
            declared = any(text(c) in ("val", "var") for c in member.children)
            return name if declared or node.type == "class_declaration" else None
        computed = kind is None and value is None
        return name if member.type == "property_declaration" and not computed else None

    @staticmethod
    def _variable(node: Node) -> tuple[str, Node | None, Node | None]:
        """(name, type, value) of a property, parameter or local variable."""
        parts = [c for c in node.named_children if c.type not in _MODIFIERS]
        declared = next((c for c in parts if c.type == "variable_declaration"), None)
        rest = [c for c in parts if c is not declared]
        head = declared.named_children if declared is not None else rest
        name = next((c for c in head if c.type == "identifier"), None)
        kind = next((c for c in head if c.type in ("user_type", "nullable_type")), None)
        values = [c for c in rest if c.id not in {n.id for n in (name, kind) if n is not None}]
        return text(name), kind, values[-1] if values else None

    # -- values --------------------------------------------------------------------------
    def string(self, node: Node | None, scope: _Scope) -> StringValue | None:
        if node is None:
            return None
        if node.type in ("string_literal", "multiline_string_literal"):
            out, dynamic, marker = "", False, False
            for part in node.named_children:
                value = text(part)
                if part.type == "interpolation":
                    known = self.string(next(iter(part.named_children), None), scope)
                    out += known.value if known and not known.dynamic else DYNAMIC
                    dynamic = dynamic or known is None or known.dynamic
                elif part.type == "escape_sequence":
                    out += (
                        value.encode().decode("unicode_escape", errors="replace")
                        if value != "\\$"
                        else "$"
                    )
                elif value == "$" and part.type == "string_content":
                    marker = True  # the grammar leaves "$name" of a simple template as text
                    continue
                elif marker and (found := re.match(r"[A-Za-z_]\w*", value)):
                    known = scope.string(found[0])
                    out += (known.value if known and not known.dynamic else DYNAMIC) + value[
                        found.end() :
                    ]
                    dynamic = dynamic or known is None or known.dynamic
                else:
                    out += ("$" if marker else "") + value
                marker = False
            return StringValue(out, dynamic)
        if node.type == "call_expression" and self.name(node) in ("trimIndent", "trimMargin"):
            return self.string(self.receiver(node), scope)
        if node.type == "call_expression" and self.name(node) == "format":
            base = super().string(node, scope)
            if base is None and (inner := self.string(self.receiver(node), scope)) is not None:
                return StringValue(re.sub(r"%[\d$]*[a-z]", DYNAMIC, inner.value), True)
            return base
        if node.type in ("collection_literal", "parenthesized_expression"):
            values = [self.string(c, scope) for c in node.named_children]
            found_values = [v for v in values if v is not None]
            if not found_values or len(found_values) != len(values):
                return None
            joined = " ".join(v.value for v in found_values)
            return StringValue(joined, any(v.dynamic for v in found_values))
        if node.type in ("binary_expression", "additive_expression", "identifier"):
            return super().string(node, scope)
        return None

    def annotations(self, node: Node, scope: _Scope) -> dict[str, dict[str, Node]]:
        out: dict[str, dict[str, Node]] = {}
        modifiers = next((c for c in node.named_children if c.type == "modifiers"), None)
        for note in modifiers.named_children if modifiers else []:
            if note.type != "annotation":
                continue
            for part in note.named_children:
                if part.type == "constructor_invocation":
                    out[self.type_of(part.named_children[0])[0]] = self.named(part)
                elif part.type == "user_type":
                    out[self.type_of(part)[0]] = {}
        return out

    def _annotation_text(
        self, values: dict[str, Node], scope: _Scope, *names: str
    ) -> StringValue | None:
        for name in names:
            if name in values:
                node = values[name]
                if node.type == "collection_literal" and node.named_children:
                    node = node.named_children[0]
                return self.string(node, scope)
        return None

    # -- declarations --------------------------------------------------------------------
    def _declare(self, node: Node, scope: _Scope) -> None:
        name, kind, value = self._variable(node)
        if not name:
            return
        declared = self.type_of(kind)
        if not declared[0] and value is not None and value.type == "call_expression":
            constructor = self.name(value)
            if constructor[:1].isupper():
                declared = (constructor, [])
        scope.types[name] = declared
        self._same_package(declared[0])
        string = self.string(value, scope)
        if string is not None:
            scope.strings[name] = string
        elif name in scope.strings:
            scope.strings[name] = None
        if (collection := self._collection(value, scope)) is not None:
            scope.collections[name] = collection

    def _class(self, node: Node, symbol: str) -> None:
        self.ctx.supertypes[symbol] = [kind[0] for kind in self.parents(node)]
        if any(text(c) == "interface" for c in node.children):
            self.ctx.interfaces.add(symbol)
        self._exposed_table(node, symbol)
        super()._class(node, symbol)

    def _method(self, node, owner, outer, prefix, entity) -> None:  # type: ignore[no-untyped-def]
        if outer is not self.top and outer.parent is None:
            outer.parent = self.top
        for child in walk(node):  # Java writes this as an assignment_expression
            if child.type == "assignment":
                target = self._leaf(child.child_by_field_name("left"))
                if outer.string(target) is not None:
                    outer.strings[target] = None
        super()._method(node, owner, outer, prefix, entity)

    def _own_call(self, call: Node, owner: str, name: str, symbol: str) -> None:
        if not name or name[:1].isupper():
            return
        if name in self.functions:
            self.ctx.call_site("calls", ("name", name), symbol, call)
        elif owner:
            self.ctx.call_site("calls", ("member", owner, name), symbol, call)
        else:
            self.ctx.call_site("calls", ("name", name), symbol, call)

    def _model_of(self, args: list[Node], scope: _Scope) -> str | None:
        for arg in args:
            if arg.type == "navigation_expression":
                if found := re.match(r"(\w+)::class", text(arg)):
                    return found[1]
            elif arg.type == "call_expression" and self.name(arg)[:1].isupper():
                if self.receiver(arg) is None and self.name(arg) not in ("Query", "Criteria"):
                    return self.name(arg)
            elif arg.type == "identifier":
                name, inner = scope.type_of(text(arg))
                if inner and name in ("List", "Collection", "Set", "Iterable"):
                    return inner[0]
                if name[:1].isupper() and name not in ("Query", "String", "Long", "Int", "UUID"):
                    return name
        return None

    # -- Exposed -------------------------------------------------------------------------
    def _exposed_table(self, node: Node, symbol: str) -> None:
        if not self._imports_from("org.jetbrains.exposed"):
            return
        name = symbol.rsplit(".", 1)[-1]
        for (parent, inner), call in self.supertypes(node):
            if parent.endswith("Entity") and node.type == "class_declaration":
                self._exposed_entity(node, symbol)
            if parent not in EXPOSED_TABLES or node.type != "object_declaration":
                continue
            del inner
            stated = None
            if call is not None:
                stated = self._annotation_text(self.named(call), _Scope(), "value", "name")
            fields = []
            for member in self.members(node):
                value = self._variable(member)[2] if member.type == "property_declaration" else None
                while value is not None and value.type == "call_expression":
                    first = self.string(next(iter(self.args(value)), None), _Scope())
                    if self.receiver(value) is None:
                        if first is not None and not first.dynamic:
                            fields.append(first.value)
                        break
                    value = self.receiver(value)
            model_definition(
                self.ctx, DETECTOR, node, "exposed", name,
                Target(kind=TargetKind.TABLE, name=stated.value if stated else name.removesuffix("Table"),
                       family=Family.RELATIONAL, engine=self.ctx.engine_for(Family.RELATIONAL), fields=fields),
                Certainty.EXACT if stated else Certainty.INFERRED,
                "the table object names the table" if stated else "Exposed's default table name",
            )  # fmt: skip

    def _exposed_entity(self, node: Node, symbol: str) -> None:
        """``class User : IntEntity { companion object : IntEntityClass<User>(Users) }``"""
        for body in (c for c in node.named_children if c.type == "class_body"):
            for companion in (c for c in body.named_children if c.type == "companion_object"):
                for (parent, _), call in self.supertypes(companion):
                    args = self.args(call) if call is not None else []
                    if parent.endswith("EntityClass") and args:
                        table = text(args[0])
                        self.ctx.exports[symbol] = Export("exposed_entity", "exposed", None, table)

    def _tables(self, node: Node | None) -> Iterator[str]:
        """Table objects behind ``Users``, ``(Users innerJoin Orders)`` or ``Users.join(...)``."""
        if node is None:
            return
        if node.type == "identifier" and text(node)[:1].isupper():
            yield text(node)
        elif node.type in ("parenthesized_expression", "infix_expression"):
            for child in node.named_children:
                yield from self._tables(child)
        elif node.type == "call_expression" and self.name(node) in EXPOSED_JOINS:
            yield from self._tables(self.receiver(node))
            for arg in self.args(node)[:1]:
                yield from self._tables(arg)

    def _symbol(self, node: Node) -> str | None:
        names: list[str] = []
        current: Node | None = node
        while current is not None:
            if current.type in self.classes or current.type in self.method_types:
                names.insert(0, text(current.child_by_field_name("name")))
            current = current.parent
        return ".".join(names) or None

    def _exposed(self) -> None:
        own = {s.rsplit(".", 1)[-1]: e for s, e in self.ctx.exports.items()}
        entities = {**own, **self.ctx.seeds}
        entities = {k: e for k, e in entities.items() if e.role == "exposed_entity"}
        if not self._imports_from("org.jetbrains.exposed") and not entities:
            return
        for call in walk(self.root):
            if call.type != "call_expression" or not (name := self.name(call)):
                continue
            receiver = self.receiver(call)
            if text(receiver) == "SchemaUtils" and name in EXPOSED_SCHEMA:
                uses = [(table, DDL) for arg in self.args(call) for table in self._tables(arg)]
            elif text(receiver) in entities and name in EXPOSED_DAO:
                uses = [(entities[text(receiver)].value or "", EXPOSED_DAO[name])]
            elif name in EXPOSED_OPERATIONS:
                uses = [(table, EXPOSED_OPERATIONS[name]) for table in self._tables(receiver)]
            else:
                continue
            for i, (table, operation) in enumerate(uses):
                self.ctx.local_imports.setdefault(table, (f".{table}", table))
                self.ctx.model_fact(
                    DETECTOR, call, self._symbol(call), "exposed", table,
                    operation if i == 0 or operation == DDL else R, f"Exposed {name}()",
                    Family.RELATIONAL, strict=False,
                )  # fmt: skip
        for name in {text(n) for n in walk(self.root) if n.type == "identifier"}:
            if name[:1].isupper():  # entities are looked up in other files
                self._same_package(name)

    # -- Ktor ----------------------------------------------------------------------------
    def _ktor(self) -> None:
        if not (self._imports_from("io.ktor.server") or self._imports_from("io.ktor.routing")):
            return
        for call in walk(self.root):
            if call.type != "call_expression" or self.receiver(call) is not None:
                continue
            method = self.name(call)
            outer = call.parent
            lambda_call = outer is not None and outer.type == "call_expression"
            bare = any(c.type == "annotated_lambda" for c in call.named_children)
            if method not in HTTP or not (lambda_call or bare):
                continue
            node = outer if lambda_call and outer is not None else call
            parts = [self.string(a, self.top) for a in self.args(call)[:1]]
            current = node.parent
            while current is not None:
                if current.type == "call_expression" and current.named_children:
                    inner = current.named_children[0]
                    if inner.type == "call_expression" and self.name(inner) == "route":
                        parts.insert(0, self.string(next(iter(self.args(inner)), None), self.top))
                current = current.parent
            route = "/" + "/".join(p.value.strip("/") for p in parts if p and p.value.strip("/"))
            self.ctx.component(
                ComponentKind.ENDPOINT, f"{method.upper()} {route}", node, "ktor", self._symbol(node),
                methods=[method.upper()], path=route,
            )  # fmt: skip


def detect(ctx: FileContext, root: Node) -> None:
    KotlinDetector(ctx, root).run()
