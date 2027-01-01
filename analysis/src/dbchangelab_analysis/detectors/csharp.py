"""C#: ADO.NET, Dapper, Entity Framework Core, the MongoDB driver, StackExchange.Redis, ASP.NET
Core controllers and minimal APIs, and hosted, Quartz, Hangfire and MassTransit jobs.

Receivers are recognised by their declared type (fields, properties, parameters, locals)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from pathlib import PurePosixPath

from tree_sitter import Node

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.detectors.base import Export, FileContext
from dbchangelab_analysis.detectors.common import (
    DDL,
    D,
    R,
    W,
    collection_fact,
    key_fact,
    model_definition,
    model_fact,
)
from dbchangelab_analysis.detectors.java import Type, _Scope
from dbchangelab_analysis.libraries import NUGET
from dbchangelab_analysis.migrations.efcore import parse_efcore_migration
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Dependency,
    Family,
    MigrationFile,
    Operation,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import DYNAMIC, StringValue, text, walk

DETECTOR = "csharp"
VERSION = "2"

CLASSES = {"class_declaration", "interface_declaration", "record_declaration", "struct_declaration"}
METHODS = {"method_declaration", "constructor_declaration", "local_function_statement"}
SQL_METHOD = re.compile(
    r"^(Query|Execute|FromSql|SqlQuery|ExecuteSql)\w*$|^(QueryAsync|Sql|CreateCommand)$"
)
PARAMETERISED = {
    "FromSqlInterpolated", "ExecuteSqlInterpolated", "FromSql", "ExecuteSql", "SqlQuery",
}  # fmt: skip
EF_OPERATIONS = {
    "Add": W, "AddRange": W, "Update": W, "UpdateRange": W, "Attach": W, "ExecuteUpdate": W,
    "Remove": D, "RemoveRange": D, "ExecuteDelete": D,
}  # fmt: skip
CONTEXT_METHODS = {**EF_OPERATIONS, "Find": R}
MONGO_OPERATIONS = {
    "Find": R, "Aggregate": R, "CountDocuments": R, "EstimatedDocumentCount": R, "Distinct": R,
    "AsQueryable": R, "Watch": R, "InsertOne": W, "InsertMany": W, "UpdateOne": W,
    "UpdateMany": W, "ReplaceOne": W, "BulkWrite": W, "FindOneAndUpdate": W,
    "FindOneAndReplace": W, "DeleteOne": D, "DeleteMany": D, "FindOneAndDelete": D,
}  # fmt: skip
REDIS_METHOD = re.compile(
    r"^(String|Hash|List|Set|SortedSet|Key|Stream|Geo)"
    r"((?:Get|Length|Exists|Contains|Members|Range|Score|Rank|Keys|Values|TimeToLive|Type|Random|"
    r"Scan|Read|Count|Combine|Set|Add|Append|Increment|Decrement|LeftPush|RightPush|Insert|Move|"
    r"Expire|Persist|Rename|Copy|Update|Delete|Remove|Pop|LeftPop|RightPop|Trim)\w*)$"
)
REDIS_READS = (
    "Get", "Length", "Exists", "Contains", "Members", "Range", "Score", "Rank", "Keys", "Values",
    "TimeToLive", "Type", "Random", "Scan", "Read", "Count", "Combine",
)  # fmt: skip
REDIS_DELETES = ("Delete", "Remove", "Pop", "LeftPop", "RightPop", "Trim")
HTTP_ATTRIBUTE = re.compile(r"^Http(Get|Post|Put|Patch|Delete|Head|Options)$")
MAP_METHOD = re.compile(r"^Map(Get|Post|Put|Patch|Delete)$")
JOB_TYPES = {
    "BackgroundService": ("hosted-service", "ExecuteAsync"),
    "IHostedService": ("hosted-service", "StartAsync"), "IJob": ("quartz", "Execute"),
    "IConsumer": ("masstransit", "Consume"),
}  # fmt: skip
MIGRATION_TABLE = {"CreateTable", "DropTable", "RenameTable"}
MIGRATION_PART = re.compile(r"^(Add|Drop|Alter|Rename|Create)(Column|Index|ForeignKey|PrimaryKey|UniqueConstraint|CheckConstraint)$")  # fmt: skip


def _type(node: Node | None) -> Type:
    while node is not None and node.type in ("nullable_type", "array_type", "ref_type"):
        node = node.child_by_field_name("type") or node.named_children[0]
    if node is None:
        return "", []
    if node.type == "generic_name":
        args = next((c for c in node.named_children if c.type == "type_argument_list"), None)
        return text(node.named_children[0]), [
            _type(c)[0] for c in args.named_children
        ] if args else []
    if node.type == "qualified_name":
        return _type(node.child_by_field_name("name"))
    return ("", []) if node.type == "implicit_type" else (text(node).rsplit(".", 1)[-1], [])


def _args(call: Node | None) -> list[Node]:
    listed = call.child_by_field_name("arguments") if call is not None else None
    if listed is None:
        return []
    return [c.named_children[-1] for c in listed.named_children
            if c.type == "argument" and c.named_children]  # fmt: skip


def _named(call: Node, name: str) -> Node | None:
    listed = call.child_by_field_name("arguments")
    for arg in listed.named_children if listed else []:
        if text(arg.child_by_field_name("name")) == name:
            return arg.named_children[-1]
    return None


def _strip_async(name: str) -> str:
    return name.removesuffix("Async")


class CSharpDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.used: set[str] = set()

    def run(self) -> None:
        self._usings()
        self.ctx.seed_packages()
        for node in self._containers(self.root):
            if node.type in CLASSES and (names := self._enclosing(node)) is not None:
                self._class(node, ".".join(names))
        # Program.cs: statements outside any class.
        scope = _Scope()
        top = [n for n in self.root.named_children if n.type == "global_statement"]
        for statement in top:
            self._declare_all(statement, scope)
        for statement in top:
            self._statements(statement, "", None, scope)

    # -- structure -----------------------------------------------------------------------
    def _containers(self, node: Node) -> Iterator[Node]:
        """Namespaces, usings and classes, without going into any method."""
        for child in node.named_children:
            if child.type in CLASSES or child.type in (
                "namespace_declaration", "file_scoped_namespace_declaration", "using_directive",
                "declaration_list", "ERROR", "preproc_if", "preproc_region",
            ):  # fmt: skip
                yield child
                yield from self._containers(child)

    def _usings(self) -> None:
        for node in self._containers(self.root):
            if node.type in ("namespace_declaration", "file_scoped_namespace_declaration"):
                self.ctx.namespace = self.ctx.namespace or text(node.child_by_field_name("name"))
            if node.type != "using_directive" or not node.named_children:
                continue
            name = text(node.named_children[-1])
            self.used.add(name)
            known = [p for p in NUGET if name == p or name.startswith(p + ".")]
            package = max(known, key=len) if known else None
            if package is None or package in self.ctx.imports:
                continue
            lib = NUGET[package]
            self.ctx.imports[package] = (package, lib)
            self.ctx.packages.add(package)
            self.ctx.dependencies.append(
                Dependency(
                    name=package, ecosystem="nuget", category=lib.category, engine=lib.engine,
                    family=lib.family, source="import", location=self.ctx.location(node, None),
                )
            )  # fmt: skip

    def _enclosing(self, node: Node) -> list[str] | None:
        names: list[str] = []
        current: Node | None = node
        while current is not None:
            if current.type in CLASSES:
                names.insert(0, text(current.child_by_field_name("name")))
            elif current.type in METHODS:
                return None
            current = current.parent
        return names

    def _known(self, name: str) -> None:
        if name[:1].isupper():
            self.ctx.local_imports.setdefault(name, (f".{name}", name))

    def attributes(self, node: Node) -> dict[str, list[tuple[str, Node]]]:
        out: dict[str, list[tuple[str, Node]]] = {}
        for listed in (c for c in node.named_children if c.type == "attribute_list"):
            for item in (c for c in listed.named_children if c.type == "attribute"):
                name = text(item.child_by_field_name("name")).rsplit(".", 1)[-1]
                args = next(
                    (c for c in item.named_children if c.type == "attribute_argument_list"), None
                )
                out[name.removesuffix("Attribute")] = [
                    (text(a.child_by_field_name("name")), a.named_children[-1])
                    for a in (args.named_children if args else []) if a.named_children
                ]  # fmt: skip
        return out

    def _attribute_text(
        self, notes: dict[str, list[tuple[str, Node]]], note: str, scope: _Scope, name: str = ""
    ) -> StringValue | None:
        for key, value in notes.get(note, []):
            if key == name:
                return self.string(value, scope)
        return None

    # -- values --------------------------------------------------------------------------
    def string(self, node: Node | None, scope: _Scope) -> StringValue | None:
        if node is None:
            return None
        kind = node.type
        if kind in ("string_literal", "verbatim_string_literal", "raw_string_literal"):
            if kind == "verbatim_string_literal":
                return StringValue(text(node)[2:-1].replace('""', '"'))
            parts = [
                text(c).encode().decode("unicode_escape", errors="replace")
                if c.type == "escape_sequence" else text(c)
                for c in node.named_children
                if c.type not in ("raw_string_start", "raw_string_end")
            ]  # fmt: skip
            return StringValue("".join(parts))
        if kind == "interpolated_string_expression":
            out, dynamic = "", False
            for part in node.named_children:
                if part.type == "interpolation":
                    inner = [c for c in part.named_children if c.type != "interpolation_brace"]
                    known = self.string(inner[0], scope) if inner else None
                    out += known.value if known and not known.dynamic else DYNAMIC
                    dynamic = dynamic or known is None or known.dynamic
                elif part.type == "escape_sequence":
                    out += text(part).encode().decode("unicode_escape", errors="replace")
                elif part.type == "string_content":
                    out += text(part)
            return StringValue(out, dynamic)
        if kind == "binary_expression" and text(node.child_by_field_name("operator")) == "+":
            left = self.string(node.child_by_field_name("left"), scope)
            right = self.string(node.child_by_field_name("right"), scope)
            if left is None and right is None:
                return None
            left, right = left or StringValue(DYNAMIC, True), right or StringValue(DYNAMIC, True)
            return StringValue(left.value + right.value, left.dynamic or right.dynamic)
        if kind == "parenthesized_expression" and node.named_children:
            return self.string(node.named_children[0], scope)
        if kind == "identifier":
            return scope.string(text(node))
        if (
            kind == "invocation_expression"
            and text(node.child_by_field_name("function")) == "nameof"
        ):
            args = _args(node)
            return StringValue(text(args[0]).rsplit(".", 1)[-1]) if args else None
        if (
            kind == "invocation_expression"
            and text(node.child_by_field_name("function")).lower() == "string.format"
        ):
            base = self.string(next(iter(_args(node)), None), scope)
            return StringValue(re.sub(r"\{\d+[^}]*\}", DYNAMIC, base.value), True) if base else None
        return None

    @staticmethod
    def _leaf(node: Node | None) -> str:
        if node is None:
            return ""
        if node.type == "member_access_expression":
            inner = node.child_by_field_name("expression")
            this = inner is None or text(inner) == "this"
            return text(node.child_by_field_name("name")) if this else ""
        return text(node) if node.type == "identifier" else ""

    def _collection(self, node: Node | None, scope: _Scope) -> StringValue | None:
        if node is None:
            return None
        if node.type == "invocation_expression":
            name, _, receiver = self._callee(node)
            if name == "GetCollection" and (args := _args(node)):
                return self.string(args[0], scope) or StringValue(DYNAMIC, True)
            if name in ("WithReadPreference", "WithWriteConcern", "WithReadConcern"):
                return self._collection(receiver, scope)
            return None
        return scope.collection(self._leaf(node))

    def _callee(self, call: Node) -> tuple[str, list[str], Node | None]:
        """(method, type arguments, receiver) of a call."""
        fn = call.child_by_field_name("function")
        receiver = None
        if fn is not None and fn.type == "member_access_expression":
            receiver = fn.child_by_field_name("expression")
            if receiver is None:
                return (*_type(fn.child_by_field_name("name")), None)
            fn = fn.child_by_field_name("name")
        elif fn is not None and fn.type == "member_binding_expression":  # value?.Method()
            holder = call.parent
            while holder is not None and holder.type != "conditional_access_expression":
                holder = holder.parent
            receiver = holder.child_by_field_name("condition") if holder else None
            fn = fn.child_by_field_name("name")
        if fn is None or fn.type not in ("identifier", "generic_name"):
            return "", [], receiver
        return (*_type(fn), receiver)

    # -- declarations --------------------------------------------------------------------
    def _bind(self, name: str, kind: Type, value: Node | None, scope: _Scope) -> None:
        if not name:
            return
        if not kind[0] and value is not None:
            if value.type == "await_expression" and value.named_children:
                value = value.named_children[-1]
            if value.type == "object_creation_expression":
                kind = _type(value.child_by_field_name("type"))
            elif (entity := self._entity(value, scope)) is not None:
                kind = (entity, [])
        scope.types[name] = kind
        self._known(kind[0])
        for inner in kind[1]:
            self._known(inner)
        string = self.string(value, scope)
        if string is not None:
            scope.strings[name] = string
        elif name in scope.strings:
            scope.strings[name] = None
        if (collection := self._collection(value, scope)) is not None:
            scope.collections[name] = collection

    def _declare_all(self, node: Node, scope: _Scope) -> None:
        for child in walk(node):
            if child.type == "variable_declaration":
                kind = _type(child.child_by_field_name("type"))
                for item in (c for c in child.named_children if c.type == "variable_declarator"):
                    name = item.child_by_field_name("name")
                    values = [c for c in item.named_children if name is None or c.id != name.id]
                    self._bind(text(name), kind, values[-1] if values else None, scope)
            elif child.type == "parameter":
                kind = _type(child.child_by_field_name("type"))
                self._bind(text(child.child_by_field_name("name")), kind, None, scope)
            elif child.type == "foreach_statement":
                kind = _type(child.child_by_field_name("type"))
                self._bind(text(child.child_by_field_name("left")), kind, None, scope)
            elif child.type == "assignment_expression":
                target = self._leaf(child.child_by_field_name("left"))
                value = child.child_by_field_name("right")
                if (collection := self._collection(value, scope)) is not None:
                    scope.collections[target] = collection
                if target and scope.string(target) is not None:
                    scope.strings[target] = None  # reassigned: its value is not known
            elif child.type == "invocation_expression":
                self._lambda_types(child, scope)

    def _lambda_types(self, call: Node, scope: _Scope) -> None:
        """``Enqueue<Mailer>(m => m.Send())``: m is a Mailer."""
        kinds = self._callee(call)[1]
        for arg in _args(call) if len(kinds) == 1 else []:
            if arg.type == "lambda_expression":
                parameter = arg.child_by_field_name("parameters")
                if parameter is not None and parameter.type == "implicit_parameter":
                    self._bind(text(parameter), (kinds[0], []), None, scope)

    def _class(self, node: Node, symbol: str) -> None:
        body = node.child_by_field_name("body")
        members = list(body.named_children) if body else []
        bases = next((c for c in node.named_children if c.type == "base_list"), None)
        parents = [
            _type(c.named_children[0] if c.type == "primary_constructor_base_type" else c)
            for c in (bases.named_children if bases else [])
        ]
        self.ctx.classes.add(symbol)
        self.ctx.supertypes[symbol] = [name for name, _ in parents]
        if node.type == "interface_declaration":
            self.ctx.interfaces.add(symbol)
        scope = _Scope()
        self.sets: dict[str, str] = {}
        for child in node.named_children:
            if child.type == "parameter_list":  # a primary constructor
                self._declare_all(child, scope)
        for member in members:
            if member.type == "field_declaration":
                self._declare_all(member, scope)
            elif member.type == "property_declaration":
                kind = _type(member.child_by_field_name("type"))
                name = text(member.child_by_field_name("name"))
                self._bind(name, kind, member.child_by_field_name("value"), scope)
                if kind[0] == "DbSet" and kind[1]:
                    self.sets[name] = kind[1][0]
        for member in members:  # collections and values assigned in a constructor
            if member.type == "constructor_declaration":
                inner = _Scope(scope)
                self._declare_all(member, inner)
                scope.collections.update(inner.collections)
        notes = self.attributes(node)
        self._entity_class(node, symbol, members, notes, scope)
        self._db_context(node, symbol, parents)
        if ("Migration", []) in parents:
            # "dotnet ef" starts the file name with the time; the id itself is in the
            # generated Designer file.
            stamp = re.match(r"\d{8,}", PurePosixPath(self.ctx.path).name)
            version = stamp[0] if stamp else None
            self.ctx.component(
                ComponentKind.MIGRATION, symbol, node, "efcore", symbol, body=node, version=version
            )  # fmt: skip
            script = parse_efcore_migration(node, lambda n: self.string(n, scope))
            self.ctx.migrations.append(
                MigrationFile(
                    path=self.ctx.path, tool="efcore", version=version, language="csharp",
                    operations=script.operations,
                )
            )  # fmt: skip
        prefix = self._attribute_text(notes, "Route", scope)
        controller = symbol.rsplit(".", 1)[-1].removesuffix("Controller")
        for member in members:
            if member.type not in METHODS:
                self._statements(member, symbol, None, scope)
                continue
            name = text(member.child_by_field_name("name"))
            method = f"{symbol}.{name}"
            self.ctx.define(method, member)
            inner = _Scope(scope)
            self._declare_all(member, inner)
            self._endpoint(member, method, name, prefix, controller, inner)
            for parent, _ in parents:
                framework, entry = JOB_TYPES.get(parent, ("", ""))
                if entry == name:
                    self.ctx.component(ComponentKind.JOB, symbol, member, framework, method)
            self._statements(member, symbol, method, inner)

    def _entity_class(
        self, node: Node, symbol: str, members: list[Node],
        notes: dict[str, list[tuple[str, Node]]], scope: _Scope,
    ) -> None:  # fmt: skip
        simple = symbol.rsplit(".", 1)[-1]
        columns: list[str] = []
        keyed = False
        for member in members:
            if member.type != "property_declaration":
                continue
            marks = self.attributes(member)
            kind, inner = _type(member.child_by_field_name("type"))
            name = text(member.child_by_field_name("name"))
            accessors = member.child_by_field_name("accessors")
            writable = re.search(r"\b(set|init)\b", text(accessors))
            if "NotMapped" in marks or inner or writable is None:
                continue
            nullable = kind.rstrip("?")
            builtin = nullable[:1].islower() or nullable in (
                "Guid", "DateTime", "DateTimeOffset", "DateOnly", "TimeOnly", "TimeSpan", "String",
            )  # fmt: skip
            stated = self._attribute_text(marks, "Column", scope)
            keyed = keyed or "Key" in marks or name in ("Id", simple + "Id")
            if builtin or stated:  # anything else is a navigation property or an enum
                columns.append(stated.value if stated else name)
        table = self._attribute_text(notes, "Table", scope)
        if table is None:
            if keyed:
                self.ctx.exports[symbol] = Export("entity", "efcore", None, ",".join(columns))
            return
        schema = self._attribute_text(notes, "Table", scope, "Schema")
        self._model(node, simple, table.value, schema.value if schema else "", columns,
                    Certainty.EXACT, "[Table] names the table")  # fmt: skip

    def _model(
        self, node: Node, name: str, table: str, schema: str, columns: list[str],
        certainty: Certainty, reason: str,
    ) -> None:  # fmt: skip
        model_definition(
            self.ctx, DETECTOR, node, "efcore", name,
            Target(kind=TargetKind.TABLE, name=f"{schema}.{table}" if schema else table,
                   family=Family.RELATIONAL, engine=self.ctx.engine_for(Family.RELATIONAL), fields=columns),
            certainty, reason,
        )  # fmt: skip

    def _columns(self, entity: str) -> list[str]:
        export = self.ctx.seeds.get(entity) or self.ctx.exports.get(entity)
        known = export.value if export and export.role == "entity" else None
        return known.split(",") if known else []

    def _db_context(self, node: Node, symbol: str, parents: list[Type]) -> None:
        """Table names from ToTable() and, without it, from the DbSet property."""
        configured = next((a[0] for n, a in parents if n == "IEntityTypeConfiguration" and a), "")
        stated: set[str] = set()
        for call in walk(node) if self.sets or configured or symbol.endswith("Context") else []:
            if call.type != "invocation_expression" or self._callee(call)[0] != "ToTable":
                continue
            scope = _Scope()
            names = [self.string(a, scope) for a in _args(call)]
            entity = self._configured_entity(call) or configured
            if entity and names and names[0] is not None:
                stated.add(entity)
                schema = names[1].value if len(names) > 1 and names[1] else ""
                self._model(call, entity, names[0].value, schema, self._columns(entity),
                            Certainty.EXACT, "ToTable() names the table")  # fmt: skip
        if not self.sets:
            return
        body = node.child_by_field_name("body")
        for member in body.named_children if body else []:
            name = text(member.child_by_field_name("name"))
            if member.type == "property_declaration" and name in self.sets:
                entity = self.sets[name]
                if entity not in stated:
                    self._model(member, entity, name, "", self._columns(entity), Certainty.INFERRED,
                                "Entity Framework's default: the DbSet's name")  # fmt: skip
        listed = ";".join(f"{k}={v}" for k, v in sorted(self.sets.items()))
        self.ctx.exports[symbol] = Export("dbcontext", "efcore", None, listed)

    def _configured_entity(self, node: Node) -> str:
        """Entity<T>() around or before a ToTable() call."""
        current: Node | None = node
        while current is not None and current.type not in METHODS:
            if current.type == "invocation_expression":
                inner: Node | None = current
                while inner is not None and inner.type == "invocation_expression":
                    name, kinds, receiver = self._callee(inner)
                    if name == "Entity" and kinds:
                        return kinds[0]
                    inner = receiver
            current = current.parent
        return ""

    # -- endpoints -----------------------------------------------------------------------
    def _endpoint(
        self, node: Node, symbol: str, name: str, prefix: StringValue | None, controller: str,
        scope: _Scope,
    ) -> None:  # fmt: skip
        notes = self.attributes(node)
        own = self._attribute_text(notes, "Route", scope)
        for note in notes:
            if not (found := HTTP_ATTRIBUTE.match(note)):
                continue
            path = self._attribute_text(notes, note, scope) or own
            parts = [p.value for p in (prefix, path) if p is not None]
            if path is not None and path.value.startswith(("/", "~/")):
                parts = [path.value.lstrip("~")]
            route = "/" + "/".join(p.strip("/") for p in parts if p.strip("/"))
            route = route.replace("[controller]", controller).replace("[action]", name)
            self._add_endpoint(node, found[1].upper(), route, symbol)

    def _add_endpoint(self, node: Node, method: str, route: str, symbol: str | None) -> None:
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{method} {route}", node, "aspnetcore", symbol,
            methods=[method], path=route, handler=symbol,
        )  # fmt: skip

    def _group(self, node: Node | None, scope: _Scope) -> str:
        """The prefix of MapGroup("/x"), directly or through a variable."""
        while node is not None and node.type == "invocation_expression":
            name, _, receiver = self._callee(node)
            if name == "MapGroup":
                prefix = self.string(next(iter(_args(node)), None), scope)
                return (
                    self._group(receiver, scope) + "/" + (prefix.value.strip("/") if prefix else "")
                )
            node = receiver
        known = scope.collection("group:" + self._leaf(node)) if node is not None else None
        return known.value if known else ""

    # -- statements ----------------------------------------------------------------------
    def _statements(self, node: Node, owner: str, symbol: str | None, scope: _Scope) -> None:
        where = symbol or owner or None
        for child in walk(node):
            if child.type == "variable_declarator":
                value = child.named_children[-1]
                if value.type == "invocation_expression" and (prefix := self._group(value, scope)):
                    name = "group:" + text(child.child_by_field_name("name"))
                    scope.collections[name] = StringValue(prefix)
            elif child.type == "invocation_expression":
                self._call(child, owner, where, scope)
            elif child.type == "object_creation_expression":
                kind = _type(child.child_by_field_name("type"))[0]
                if kind.endswith("Command") or kind == "CommandDefinition":
                    self._sql(child, where, next(iter(_args(child)), None), scope, f"new {kind}()")
            elif child.type == "assignment_expression":
                if text(child.child_by_field_name("left")).rsplit(".", 1)[-1] == "CommandText":
                    self._sql(
                        child, where, child.child_by_field_name("right"), scope, "CommandText"
                    )
            elif child.type == "member_access_expression":
                self._set_access(child, where, scope)

    def _sql(
        self, node: Node, symbol: str | None, value: Node | None, scope: _Scope, how: str,
        parameterised: bool = False,
    ) -> bool:  # fmt: skip
        query = self.string(value, scope)
        if query is None or not sqlmod.looks_like_sql(query.value):
            return False
        if parameterised:
            query = StringValue(query.value.replace(DYNAMIC, "@p"), query.dynamic, True)
        self.ctx.sql_facts(DETECTOR, node, symbol, query, how)
        return True

    def _sets_of(self, name: str) -> dict[str, str]:
        export = self.ctx.seeds.get(name) or self.ctx.exports.get(name)
        if export is None or export.role != "dbcontext" or not export.value:
            return {}
        return dict(item.split("=", 1) for item in export.value.split(";"))

    def _entity(self, node: Node, scope: _Scope) -> str | None:
        """The entity behind ``db.Orders.Where(...).First()`` or ``db.Set<Order>()``."""
        current: Node | None = node
        while current is not None:
            if current.type == "invocation_expression":
                name, kinds, receiver = self._callee(current)
                if name == "Set" and kinds and receiver is not None:
                    known = self._sets_of(scope.type_of(self._leaf(receiver))[0])
                    return kinds[0] if known else None
                if name in ("Select", "SelectMany", "GroupBy", "Count", "Any", "Sum", "ToList"):
                    return None  # no longer that entity
                current = receiver
            elif current.type == "member_access_expression":
                receiver = current.child_by_field_name("expression")
                kind = scope.type_of(self._leaf(receiver))[0] if receiver is not None else ""
                return self._sets_of(kind).get(text(current.child_by_field_name("name")))
            else:
                return None
        return None

    def _set_access(self, node: Node, symbol: str | None, scope: _Scope) -> None:
        entity = self._entity(node, scope)
        if entity is None:
            return
        self._ef_fact(node, symbol, entity, text(node.child_by_field_name("name")))

    def _ef_fact(self, node: Node, symbol: str | None, entity: str, how: str) -> None:
        operation = R
        current = node.parent
        while current is not None and current.type in (
            "member_access_expression", "invocation_expression", "conditional_access_expression",
        ):  # fmt: skip
            if current.type == "member_access_expression":
                name = _strip_async(_type(current.child_by_field_name("name"))[0])
                operation = EF_OPERATIONS.get(name, operation)
            current = current.parent
        self._entity_use(node, symbol, entity, operation, f"Entity Framework set {how}")

    def _entity_use(
        self, node: Node, symbol: str | None, entity: str, operation: Operation, how: str
    ) -> None:
        model_fact(self.ctx, DETECTOR, node, symbol, "efcore", entity, operation, how)

    def _call(self, call: Node, owner: str, symbol: str | None, scope: _Scope) -> None:
        name, kinds, receiver = self._callee(call)
        args = _args(call)
        if receiver is None:
            fn = call.child_by_field_name("function")
            if name and fn is not None and owner:
                self.ctx.call_site("calls", ("member", owner, name), symbol, call)
            return
        leaf = self._leaf(receiver)
        kind = scope.type_of(leaf)[0] if leaf else ""
        first = self.string(args[0], scope) if args else None
        if (found := MAP_METHOD.match(name)) and first is not None:
            route = "/" + "/".join(
                p.strip("/") for p in (self._group(receiver, scope), first.value) if p.strip("/")
            )
            self._add_endpoint(call, found[1].upper(), route, symbol)
            self._handler(call, args, symbol, scope)
            return
        if self._migration(call, name, receiver, scope, symbol):
            return
        base = _strip_async(name)
        if base in MONGO_OPERATIONS and (collection := self._collection(receiver, scope)):
            how = f"IMongoCollection.{name}()"
            collection_fact(
                self.ctx, DETECTOR, call, symbol, collection, MONGO_OPERATIONS[base], how
            )
            return
        if kind == "IDatabase" or "StackExchange.Redis" in self.used:
            if (redis := REDIS_METHOD.match(base)) and args:
                operation = (
                    R if redis[2].startswith(REDIS_READS)
                    else D if redis[2].startswith(REDIS_DELETES) else W
                )  # fmt: skip
                key_fact(self.ctx, DETECTOR, call, symbol, first, operation, f"IDatabase.{name}()")
                return
        if SQL_METHOD.match(name):
            text_arg = next((a for a in args if self.string(a, scope) is not None), None)
            safe = base in PARAMETERISED or name in PARAMETERISED
            if self._sql(call, symbol, text_arg, scope, f"{name}()", safe):
                return
        if name == "Set" and kinds and self._sets_of(kind):
            self._ef_fact(call, symbol, kinds[0], f"Set<{kinds[0]}>()")
            return
        if self._sets_of(kind) and base in CONTEXT_METHODS:
            entity = kinds[0] if kinds else self._argument_type(args, scope)
            if entity:
                self._entity_use(call, symbol, entity, CONTEXT_METHODS[base], f"DbContext.{name}()")
            return
        if name == "AddOrUpdate" and leaf == "RecurringJob":
            schedule = next((s for a in args[2:] if (s := self.string(a, scope))), None)
            label = first.value if first is not None and not first.dynamic else "recurring job"
            self.ctx.component(
                ComponentKind.JOB, label, call, "hangfire", symbol,
                schedule=schedule.value if schedule else None,
            )  # fmt: skip
        type_name = kind or (leaf if leaf[:1].isupper() else "")
        if type_name:
            self._known(type_name)
            self.ctx.call_site("calls", ("module", type_name, name), symbol, call)

    def _handler(self, call: Node, args: list[Node], symbol: str | None, scope: _Scope) -> None:
        """MapGet("/x", Handlers.Get): the endpoint calls the named method."""
        handler = args[1] if len(args) > 1 else None
        if handler is not None and handler.type == "member_access_expression":
            leaf = self._leaf(handler.child_by_field_name("expression"))
            kind = scope.type_of(leaf)[0] or leaf
            self._known(kind)
            name = text(handler.child_by_field_name("name"))
            self.ctx.call_site("calls", ("module", kind, name), symbol, call)
        elif handler is not None and handler.type == "identifier" and symbol:
            owner = symbol.rsplit(".", 1)[0]
            self.ctx.call_site("calls", ("member", owner, text(handler)), symbol, call)

    def _argument_type(self, args: list[Node], scope: _Scope) -> str | None:
        for arg in args[:1]:
            if arg.type == "object_creation_expression":
                return _type(arg.child_by_field_name("type"))[0]
            kind, inner = scope.type_of(self._leaf(arg))
            if inner and kind in ("List", "IEnumerable", "ICollection", "IList"):
                return inner[0]
            return kind if kind[:1].isupper() else None
        return None

    def _migration(
        self, call: Node, name: str, receiver: Node, scope: _Scope, symbol: str | None
    ) -> bool:
        if text(receiver) != "migrationBuilder":
            return False
        args = _args(call)
        if name == "Sql":
            self._sql(call, symbol, next(iter(args), None), scope, "migrationBuilder.Sql()")
            return True
        if name in MIGRATION_TABLE:
            node = _named(call, "name") or next(iter(args), None)
        elif MIGRATION_PART.match(name):
            node = _named(call, "table")
        else:
            return False
        table, schema = self.string(node, scope), self.string(_named(call, "schema"), scope)
        if table is not None and not table.dynamic:
            full = f"{schema.value}.{table.value}" if schema else table.value
            self.ctx.fact(
                DETECTOR, call, symbol,
                Target(kind=TargetKind.TABLE, name=full, family=Family.RELATIONAL),
                DDL, Certainty.EXACT, f"Entity Framework migration {name}()",
            )  # fmt: skip
        return True


def detect(ctx: FileContext, root: Node) -> None:
    CSharpDetector(ctx, root).run()
