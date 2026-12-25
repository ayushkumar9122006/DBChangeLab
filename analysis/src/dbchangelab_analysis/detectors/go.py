"""Go: database/sql, pgx, sqlx and GORM, the MongoDB driver, go-redis, HTTP endpoints of
net/http, gin, echo, chi, fiber and gorilla/mux, cron and asynq jobs."""

from __future__ import annotations

import ast
import re
from typing import Any

from tree_sitter import Node

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.detectors.base import FileContext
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
from dbchangelab_analysis.detectors.java import REDIS_OPERATIONS, snake
from dbchangelab_analysis.libraries import GO, go_module
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Dependency,
    Family,
    Target,
    TargetKind,
)
from dbchangelab_analysis.parsing import DYNAMIC, StringValue, text, walk

DETECTOR = "go"
VERSION = "1"

SQL_METHODS = {
    "query", "queryrow", "exec", "prepare", "get", "select", "queryx", "queryrowx", "mustexec",
    "namedexec", "namedquery", "preparex", "preparenamed", "raw", "queue",
}  # fmt: skip
GORM_OPERATIONS = {
    "Find": R, "First": R, "Take": R, "Last": R, "Scan": R, "Count": R, "Pluck": R,
    "FindInBatches": R, "Create": W, "CreateInBatches": W, "Save": W, "Update": W, "Updates": W,
    "UpdateColumn": W, "UpdateColumns": W, "FirstOrCreate": W, "Delete": D, "AutoMigrate": DDL,
}  # fmt: skip
MONGO_OPERATIONS = {
    "Find": R, "FindOne": R, "Aggregate": R, "CountDocuments": R, "EstimatedDocumentCount": R,
    "Distinct": R, "Watch": R, "InsertOne": W, "InsertMany": W, "UpdateOne": W, "UpdateMany": W,
    "UpdateByID": W, "ReplaceOne": W, "BulkWrite": W, "FindOneAndUpdate": W,
    "FindOneAndReplace": W, "DeleteOne": D, "DeleteMany": D, "FindOneAndDelete": D, "Drop": DDL,
}  # fmt: skip
REDIS_TYPES = {"Client", "ClusterClient", "UniversalClient", "Cmdable", "Pipeliner", "Ring"}
REDIS_FACTORIES = {"NewClient", "NewClusterClient", "NewUniversalClient", "NewRing"}
ROUTE_METHODS = {
    "GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS",
    "Get", "Post", "Put", "Patch", "Delete", "Head", "Options",
}  # fmt: skip
ROUTERS = {
    "github.com/gin-gonic/gin": "gin", "github.com/labstack/echo": "echo",
    "github.com/go-chi/chi": "chi", "github.com/gofiber/fiber": "fiber",
    "github.com/gorilla/mux": "gorilla", "net/http": "net/http",
}  # fmt: skip
GROUPS = {"Group", "Route", "PathPrefix"}
_VERB = re.compile(r"%[-+# 0]*\d*(?:\.\d+)?[a-zA-Z]")
_REDIS_MODULES = {"github.com/redis/go-redis", "github.com/go-redis/redis"}
_IRREGULAR = {"person": "people", "child": "children", "man": "men", "woman": "women"}

# (package alias or "", type name)
GoType = tuple[str, str]


def plural(name: str) -> str:
    head, _, last = name.rpartition("_")
    if last in _IRREGULAR:
        last = _IRREGULAR[last]
    elif last.endswith("y") and last[-2:-1] not in "aeiou":
        last = last[:-1] + "ies"
    elif last.endswith(("s", "x", "z", "ch", "sh")):
        last += "es"
    else:
        last += "s"
    return f"{head}_{last}" if head else last


def _type(node: Node | None) -> GoType:
    """The named type under pointers and slices."""
    while node is not None and node.type in ("pointer_type", "slice_type", "array_type"):
        node = node.child_by_field_name("element") or node.named_children[-1]
    if node is None:
        return "", ""
    if node.type == "qualified_type":
        return text(node.child_by_field_name("package")), text(node.child_by_field_name("name"))
    if node.type == "generic_type":
        return _type(node.child_by_field_name("type"))
    return ("", text(node)) if node.type == "type_identifier" else ("", "")


def _args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    return [c for c in args.named_children if c.type != "comment"] if args else []


class GoDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.aliases: dict[str, str] = {}  # local package name -> import path
        self.field_types: dict[str, GoType] = {}
        self.results: dict[str, GoType] = {}  # function -> its first result
        self.constants: dict[str, StringValue | None] = {}
        self.functions: dict[str, Node] = {}
        self.router: str | None = None
        self.types: dict[str, GoType] = {}
        self.strings: dict[str, StringValue | None] = {}
        self.collections: dict[str, StringValue] = {}
        self.prefixes: dict[str, str] = {}

    def run(self) -> None:
        self._imports()
        self._declarations()
        self._models()
        for symbol, node in self.functions.items():
            self.ctx.define(symbol, node)
            self._function(node, symbol)

    def _imports(self) -> None:
        seen: set[str] = set()
        for spec in walk(self.root):
            if spec.type != "import_spec":
                continue
            path = text(spec.child_by_field_name("path")).strip('"`')
            name = text(spec.child_by_field_name("name"))
            base = re.sub(r"/v\d+$", "", path)
            leaf = base.rsplit("/", 1)[-1].removeprefix("go-").split(".")[0]
            self.aliases[name or leaf] = path
            for prefix, framework in ROUTERS.items():
                if base.startswith(prefix) and self.router in (None, "net/http"):
                    self.router = framework
            module = go_module(path)
            if module is None or module in seen:
                continue
            seen.add(module)
            lib = GO[module]
            self.ctx.imports[module] = (module, lib)
            self.ctx.packages.add(module)
            self.ctx.dependencies.append(
                Dependency(
                    name=module, ecosystem="go", category=lib.category, engine=lib.engine,
                    family=lib.family, source="import", location=self.ctx.location(spec, None),
                )
            )  # fmt: skip

    def _declarations(self) -> None:
        for node in self.root.named_children:
            if node.type in ("const_declaration", "var_declaration"):
                for spec in walk(node):
                    if spec.type in ("const_spec", "var_spec"):
                        self._declare(spec, self.constants, self.types, self.collections)
            elif node.type == "function_declaration":
                name = text(node.child_by_field_name("name"))
                self.functions[name] = node
                result = node.child_by_field_name("result")
                if result is not None and result.type == "parameter_list" and result.named_children:
                    result = result.named_children[0].child_by_field_name("type")
                self.results[name] = _type(result)
            elif node.type == "method_declaration":
                owner = self._receiver(node)[1]
                self.ctx.classes.add(owner)
                self.functions[f"{owner}.{text(node.child_by_field_name('name'))}"] = node
        for node in walk(self.root):
            if node.type == "field_declaration":
                declared = _type(node.child_by_field_name("type"))
                for name_node in node.children_by_field_name("name"):
                    self.field_types[text(name_node)] = declared

    @staticmethod
    def _receiver(node: Node) -> tuple[str, str]:
        receiver = node.child_by_field_name("receiver")
        if receiver is None or not receiver.named_children:
            return "", ""
        parameter = receiver.named_children[0]
        return (
            text(parameter.child_by_field_name("name")),
            _type(parameter.child_by_field_name("type"))[1],
        )

    # -- values --------------------------------------------------------------------------
    def string(self, node: Node | None) -> StringValue | None:
        if node is None:
            return None
        kind = node.type
        if kind == "raw_string_literal":
            return StringValue(text(node).strip("`"))
        if kind == "interpreted_string_literal":
            try:
                return StringValue(str(ast.literal_eval(text(node))))
            except (ValueError, SyntaxError):
                return StringValue(text(node).strip('"'))
        if kind == "binary_expression" and text(node.child_by_field_name("operator")) == "+":
            left = self.string(node.child_by_field_name("left"))
            right = self.string(node.child_by_field_name("right"))
            if left is None and right is None:
                return None
            left = left or StringValue(DYNAMIC, True)
            right = right or StringValue(DYNAMIC, True)
            return StringValue(left.value + right.value, left.dynamic or right.dynamic)
        if kind == "parenthesized_expression" and node.named_children:
            return self.string(node.named_children[0])
        if kind == "identifier":
            name = text(node)
            return self.strings[name] if name in self.strings else self.constants.get(name)
        if kind == "call_expression" and text(node.child_by_field_name("function")) in (
            "fmt.Sprintf", "fmt.Sprint",
        ):  # fmt: skip
            args = _args(node)
            base = self.string(args[0]) if args else None
            return StringValue(_VERB.sub(DYNAMIC, base.value), True) if base else None
        return None

    def _value_type(self, node: Node | None) -> GoType:
        if node is None:
            return "", ""
        if node.type == "unary_expression":
            return self._value_type(node.child_by_field_name("operand"))
        if node.type == "composite_literal":
            return _type(node.child_by_field_name("type"))
        if node.type == "call_expression":
            fn = node.child_by_field_name("function")
            if text(fn) in ("new", "make") and _args(node):
                return _type(_args(node)[0])
            if fn is not None and fn.type == "selector_expression":
                package = text(fn.child_by_field_name("operand"))
                if text(fn.child_by_field_name("field")) in REDIS_FACTORIES and self._is_redis(
                    package
                ):
                    return package, "Client"
                return "", ""
            return self.results.get(text(fn), ("", ""))
        return self.type_of(node)

    def _is_redis(self, alias: str) -> bool:
        return go_module(self.aliases.get(alias, "")) in _REDIS_MODULES

    @staticmethod
    def _leaf(node: Node | None) -> str:
        if node is None:
            return ""
        if node.type == "selector_expression":
            return text(node.child_by_field_name("field"))
        return text(node) if node.type == "identifier" else ""

    def type_of(self, node: Node | None) -> GoType:
        leaf = self._leaf(node)
        if node is not None and node.type == "selector_expression":
            return self.field_types.get(leaf, ("", ""))
        return self.types.get(leaf, ("", ""))

    def _declare(
        self, spec: Node, strings: dict[str, StringValue | None], types: dict[str, GoType],
        collections: dict[str, StringValue],
    ) -> None:  # fmt: skip
        """``var``/``const`` specs, ``a := b`` and ``a = b``."""
        left = spec.child_by_field_name("left")
        right = spec.child_by_field_name("right") or spec.child_by_field_name("value")
        names = left.named_children if left else spec.children_by_field_name("name")
        values = list(right.named_children) if right else []
        declared = _type(spec.child_by_field_name("type"))
        for i, name_node in enumerate(names):
            name = self._leaf(name_node)
            value = values[i] if i < len(values) else None
            if not name:
                continue
            string = self.string(value)
            if string is not None and name not in strings:
                strings[name] = string
            elif name in strings and spec.type == "assignment_statement":
                strings[name] = None
            kind = declared if declared[1] else self._value_type(value or next(iter(values), None))
            if kind[1]:
                types[name] = kind
            if (collection := self._collection(value)) is not None:
                collections[name] = collection
            if value is not None and (prefix := self._prefix_of(value)) is not None:
                self.prefixes[name] = prefix

    def _collection(self, node: Node | None) -> StringValue | None:
        if node is not None and node.type == "call_expression":
            if self._leaf(node.child_by_field_name("function")) == "Collection" and _args(node):
                return self.string(_args(node)[0]) or StringValue(DYNAMIC, True)
            return None
        return self.collections.get(self._leaf(node))

    # -- models --------------------------------------------------------------------------
    def _models(self) -> None:
        if not self.ctx.uses("gorm.io/gorm"):
            return
        tables: dict[str, StringValue | None] = {}
        for symbol, node in self.functions.items():
            if symbol.endswith(".TableName"):
                returned = next((n for n in walk(node) if n.type == "return_statement"), None)
                values = (
                    returned.named_children[0] if returned and returned.named_children else None
                )
                value = self.string(values.named_children[0]) if values else None
                tables[symbol.removesuffix(".TableName")] = value
        for spec in walk(self.root):
            struct = spec.child_by_field_name("type") if spec.type == "type_spec" else None
            if struct is None or struct.type != "struct_type":
                continue
            name = text(spec.child_by_field_name("name"))
            fields = [f for f in walk(struct) if f.type == "field_declaration"]
            embedded = any(text(f.child_by_field_name("type")) == "gorm.Model" for f in fields)
            tags = [text(f.child_by_field_name("tag")) for f in fields]
            if not embedded and name not in tables and not any('gorm:"' in t for t in tags):
                continue
            columns = ["id", "created_at", "updated_at", "deleted_at"] if embedded else []
            for field, tag in zip(fields, tags, strict=True):
                column = re.search(r'gorm:"[^"]*column:(\w+)', tag)
                kind = field.child_by_field_name("type")
                relation = kind is not None and (
                    kind.type in ("slice_type", "pointer_type", "type_identifier")
                    and _type(kind)[1][:1].isupper()
                )
                if 'gorm:"-' in tag or (relation and not column):
                    continue
                own = [snake(text(n)) for n in field.children_by_field_name("name")]
                columns += [column[1]] if column else own
            stated = tables.get(name)
            model_definition(
                self.ctx, DETECTOR, spec, "gorm", name,
                Target(kind=TargetKind.TABLE, name=stated.value if stated else plural(snake(name)),
                       family=Family.RELATIONAL, engine=self.ctx.engine_for(Family.RELATIONAL),
                       fields=columns),
                Certainty.EXACT if stated else Certainty.INFERRED,
                "TableName() names the table" if stated else "GORM's default table name",
            )  # fmt: skip

    # -- functions -----------------------------------------------------------------------
    def _function(self, node: Node, symbol: str) -> None:
        outer = (self.types, self.collections)
        self.types, self.collections = dict(outer[0]), dict(outer[1])
        self.strings, self.prefixes = {}, {}
        name, owner = self._receiver(node)
        if name:
            self.types[name] = ("", owner)
        for child in walk(node):
            if child.type == "parameter_declaration":
                for name_node in child.children_by_field_name("name"):
                    self.types[text(name_node)] = _type(child.child_by_field_name("type"))
            elif child.type in (
                "short_var_declaration", "var_spec", "const_spec", "assignment_statement",
            ):  # fmt: skip
                self._declare(child, self.strings, self.types, self.collections)
        for call in walk(node):
            if call.type == "call_expression":
                self._call(call, symbol)
        self.types, self.collections = outer

    def _call(self, call: Node, symbol: str) -> None:
        fn = call.child_by_field_name("function")
        args = _args(call)
        if fn is None:
            return
        if fn.type == "identifier":
            self.ctx.call_site("calls", ("gopkg", "", text(fn)), symbol, call)
            return
        if fn.type != "selector_expression":
            return
        name = text(fn.child_by_field_name("field"))
        receiver = fn.child_by_field_name("operand")
        if self._route(call, name, receiver, args, symbol) or self._job(call, name, args, symbol):
            return
        if name in MONGO_OPERATIONS:
            collection = self._collection(receiver)
            if collection is not None:
                collection_fact(
                    self.ctx, DETECTOR, call, symbol, collection, MONGO_OPERATIONS[name],
                    f"mongo Collection.{name}()",
                )  # fmt: skip
                return
        package, kind = self.type_of(receiver)
        if kind in REDIS_TYPES and self._is_redis(package):
            operation = REDIS_OPERATIONS.get(name.lower())
            if operation is not None and len(args) > 1:
                key = self.string(args[1])
                key_fact(self.ctx, DETECTOR, call, symbol, key, operation, f"go-redis {name}()")
            return
        method = name.removesuffix("Context").removesuffix("Ctx").lower()
        if method in SQL_METHODS:
            for arg in args[:3]:
                value = self.string(arg)
                if value is not None and sqlmod.looks_like_sql(value.value):
                    self.ctx.sql_facts(DETECTOR, call, symbol, value, f"{name}()")
                    return
        if name in GORM_OPERATIONS and self.ctx.uses("gorm.io/gorm"):
            self._gorm(call, name, receiver, args, symbol)
        path = (
            self.aliases.get(text(receiver)) if receiver and receiver.type == "identifier" else None
        )
        if path and text(receiver) not in self.types:
            self.ctx.call_site("calls", ("gopkg", path, name), symbol, call)
        elif kind:
            where = self.aliases.get(package, "") if package else ""
            self.ctx.call_site("calls", ("gopkg", where, f"{kind}.{name}"), symbol, call)

    def _gorm(
        self, call: Node, name: str, receiver: Node | None, args: list[Node], symbol: str
    ) -> None:
        """The model is an argument, or was given to Model() or Table() earlier in the chain."""
        operation = GORM_OPERATIONS[name]
        link = receiver
        while link is not None and link.type == "call_expression":
            fn = link.child_by_field_name("function")
            step, given = self._leaf(fn), _args(link)
            if step == "Table" and given and (table := self.string(given[0])) is not None:
                self.ctx.fact(
                    DETECTOR, call, symbol,
                    Target(kind=TargetKind.TABLE, family=Family.RELATIONAL,
                           name="(dynamic table name)" if table.dynamic else table.value),
                    operation, Certainty.UNCERTAIN if table.dynamic else Certainty.EXACT,
                    f"gorm Table().{name}()",
                )  # fmt: skip
                return
            if step == "Model" and given:
                args = given
            link = fn.child_by_field_name("operand") if fn is not None else None
        for arg in args if name == "AutoMigrate" else args[:1]:
            model = self._value_type(arg)[1]
            if model[:1].isupper():
                model_fact(
                    self.ctx, DETECTOR, call, symbol, "gorm", model, operation, f"gorm {name}()"
                )

    # -- endpoints and jobs --------------------------------------------------------------
    def _prefix_of(self, node: Node | None) -> str | None:
        """The path prefix of ``r.Group("/api")``, nested groups included."""
        if node is None or node.type != "call_expression":
            return None
        fn = node.child_by_field_name("function")
        name = self._leaf(fn)
        if fn is None or fn.type != "selector_expression":
            return None
        operand = fn.child_by_field_name("operand")
        if name == "Subrouter":
            return self._prefix_of(operand)
        if name not in GROUPS or self.router is None or not _args(node):
            return None
        path = self.string(_args(node)[0])
        if path is None:
            return None
        outer = self._prefix_of(operand) or self.prefixes.get(self._leaf(operand), "")
        return outer.rstrip("/") + "/" + path.value.strip("/")

    def _handler(self, node: Node) -> tuple[Node, str] | None:
        """The function a route or job runs, when this file defines it."""
        if node.type == "identifier":
            symbol = text(node)
        elif node.type == "selector_expression":
            symbol = f"{self.type_of(node.child_by_field_name('operand'))[1]}.{self._leaf(node)}"
        else:
            return None
        return (self.functions[symbol], symbol) if symbol in self.functions else None

    def _component(
        self, kind: ComponentKind, name: str, call: Node, handler: Node, framework: str,
        symbol: str, **attributes: Any,
    ) -> None:  # fmt: skip
        found = self._handler(handler)
        if found is not None:
            node, own = found
            self.ctx.component(kind, name, node, framework, own, **attributes)
            return
        self.ctx.component(kind, name, call, framework, symbol, **attributes)
        # Defined elsewhere: link the registration to the function it names.
        if handler.type == "identifier":
            self.ctx.call_site("calls", ("gopkg", "", text(handler)), symbol, handler)
        elif handler.type == "selector_expression":
            operand = handler.child_by_field_name("operand")
            package, owner = self.type_of(operand)
            leaf = self._leaf(handler)
            path = self.aliases.get(package or text(operand), "")
            target = f"{owner}.{leaf}" if owner else leaf
            if owner or path:
                self.ctx.call_site("calls", ("gopkg", path, target), symbol, handler)

    def _route(
        self, call: Node, name: str, receiver: Node | None, args: list[Node], symbol: str
    ) -> bool:
        if self.router is None or len(args) < 2:
            return False
        handle = name in ("HandleFunc", "Handle")
        if not handle and name not in ROUTE_METHODS:
            return False
        path = self.string(args[0])
        if path is None:
            return False
        method, _, route = path.value.rpartition(" ") if handle else (name.upper(), "", path.value)
        if route and not route.startswith("/"):
            return False
        if handle and not method:
            method = "ANY"
            outer = call.parent
            if outer is not None and self._leaf(outer) == "Methods" and outer.parent is not None:
                methods = [self.string(a) for a in _args(outer.parent)]
                method = ",".join(m.value for m in methods if m) or "ANY"
        prefix = self.prefixes.get(self._leaf(receiver), "")
        full = (prefix.rstrip("/") + "/" + route.strip("/")) if prefix else route or "/"
        full = full.replace(DYNAMIC, "*")
        self._component(
            ComponentKind.ENDPOINT, f"{method} {full}", call, args[-1], self.router, symbol,
            methods=method.split(","), path=full,
        )  # fmt: skip
        return True

    def _job(self, call: Node, name: str, args: list[Node], symbol: str) -> bool:
        if len(args) < 2 or (value := self.string(args[0])) is None:
            return False
        if name == "AddFunc" and self.ctx.uses("github.com/robfig/cron"):
            own = self._handler(args[1])
            label = own[1] if own else text(args[1])[:60] if len(text(args[1])) < 60 else symbol
            self._component(
                ComponentKind.JOB, label, call, args[1], "cron", symbol, schedule=value.value
            )
            return True
        if name in ("HandleFunc", "Handle") and self.ctx.uses("github.com/hibiken/asynq"):
            self._component(
                ComponentKind.JOB, value.value, call, args[1], "asynq", symbol, queue=value.value
            )
            return True
        return False


def detect(ctx: FileContext, root: Node) -> None:
    GoDetector(ctx, root).run()
