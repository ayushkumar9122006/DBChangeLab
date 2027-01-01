"""Ruby: Active Record, Mongoid, Sequel, raw SQL, redis-rb and the Mongo driver, Rails routes and
migrations, Sinatra routes, Sidekiq and Active Job.

Ruby has no declared types. A constant counts as a model only when a scanned class of that name
is one; a variable is followed only from an assignment such as ``order = Order.find(id)``."""

from __future__ import annotations

import re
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
from dbchangelab_analysis.detectors.java import REDIS_OPERATIONS
from dbchangelab_analysis.libraries import RUBYGEMS
from dbchangelab_analysis.migrations.rails import parse_rails_migration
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
from dbchangelab_analysis.naming import plural, snake
from dbchangelab_analysis.parsing import DYNAMIC, Span, StringValue, text, walk

DETECTOR = "ruby"
VERSION = "2"

SCOPES = {"class", "module"}
METHODS = {"method", "singleton_method"}
QUERY_OPERATIONS: dict[str, Operation] = {
    **dict.fromkeys(
        ("all", "where", "find", "find_by", "find_each", "find_in_batches", "in_batches", "first",
         "last", "take", "count", "sum", "average", "minimum", "maximum", "pluck", "pick", "ids",
         "exists?", "any?", "none?", "select", "joins", "includes", "left_joins", "preload",
         "eager_load", "order", "limit", "distinct", "group", "not", "find_sole_by", "sole",
         "reload", "lock", "with_pk", "to_a", "each_entry", "aggregate"), R),
    **dict.fromkeys(
        ("create", "create_with", "find_or_create_by", "create_or_find_by", "insert", "insert_all",
         "upsert", "upsert_all", "update", "update_all", "update_counters", "touch_all", "save",
         "update_attribute", "update_attributes", "update_column", "update_columns", "touch",
         "increment", "decrement", "toggle", "multi_insert", "import"), W),
    **dict.fromkeys(
        ("delete", "delete_all", "delete_by", "destroy", "destroy_all", "destroy_by", "truncate"), D),
}  # fmt: skip
# After one of these the value is a single record; a later unknown method leaves the model.
INSTANCE = {"find", "find_by", "first", "last", "take", "sole", "create", "new", "with_pk",
            "find_or_create_by", "create_or_find_by", "find_or_initialize_by"}  # fmt: skip
SQL_METHODS = {
    "execute", "exec_query", "exec_update", "exec_delete", "exec_insert", "select_all",
    "select_rows", "select_value", "select_values", "select_one", "find_by_sql", "count_by_sql",
    "exec", "exec_params", "async_exec", "query", "prepare", "run", "fetch", "get_first_row",
    "get_first_value", "execute_batch",
}  # fmt: skip
MONGO_OPERATIONS = {
    "find": R, "aggregate": R, "count_documents": R, "distinct": R, "insert_one": W,
    "insert_many": W, "update_one": W, "update_many": W, "replace_one": W, "bulk_write": W,
    "find_one_and_update": W, "find_one_and_replace": W, "delete_one": D, "delete_many": D,
    "find_one_and_delete": D,
}  # fmt: skip
MIGRATION_TABLE = {
    "create_table", "drop_table", "change_table", "rename_table", "create_join_table",
    "drop_join_table", "change_table_comment",
}  # fmt: skip
MIGRATION_COLUMN = {
    "add_column", "remove_column", "remove_columns", "rename_column", "change_column",
    "change_column_default", "change_column_null", "add_index", "remove_index", "add_reference",
    "remove_reference", "add_belongs_to", "add_foreign_key", "remove_foreign_key",
    "add_timestamps", "remove_timestamps", "add_check_constraint", "remove_check_constraint",
}  # fmt: skip
HTTP = {"get", "post", "put", "patch", "delete", "head", "options"}
RESOURCE_ACTIONS = [
    ("index", "GET", ""), ("create", "POST", ""), ("new", "GET", "/new"),
    ("edit", "GET", "/:id/edit"), ("show", "GET", "/:id"), ("update", "PATCH", "/:id"),
    ("destroy", "DELETE", "/:id"),
]  # fmt: skip
JOB_MODULES = {
    "Sidekiq.Job": "sidekiq", "Sidekiq.Worker": "sidekiq", "Sidekiq.IterableJob": "sidekiq",
}  # fmt: skip
JOB_PARENTS = {"ApplicationJob": "activejob", "ActiveJob.Base": "activejob"}
ENQUEUE = {"perform_async", "perform_later", "perform_in", "perform_at"}


def _args(call: Node) -> list[Node]:
    listed = call.child_by_field_name("arguments")
    return list(listed.named_children) if listed else []


def _name(call: Node) -> str:
    return text(call.child_by_field_name("method"))


def _constant(node: Node | None) -> str:
    """``Api::Order`` as ``Api.Order``; empty for anything that is not a constant."""
    if node is None or node.type not in ("constant", "scope_resolution"):
        return ""
    return text(node).lstrip(":").replace("::", ".")


def _split(node: Node, step: int) -> Span:
    """One byte of a node: gives each endpoint made from one route its own place."""
    at = min(node.start_byte + step, node.end_byte - 1)
    return Span(at, at + 1, node.start_point, node.start_point)


class _Routes:
    """Where a route is declared: path prefix, module, and the resource around it."""

    def __init__(self, path: str = "", module: str = "", controller: str = "") -> None:
        self.path = path
        self.module = module
        self.controller = controller
        self.member = ""  # path of one record, for "member do" and on: :member
        self.collection = ""
        self.nested = ""  # path nested resources are under

    def child(self, path: str, module: str, controller: str = "") -> _Routes:
        out = _Routes(path, module, controller or self.controller)
        return out


class RubyDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.heredocs: dict[int, Node] = {}
        self.constants: dict[str, StringValue | None] = {}
        self.redis_names: set[str] = set()

    def run(self) -> None:
        starts: list[Node] = []
        self.methods: set[str] = set()
        for node in walk(self.root):
            if node.type == "heredoc_beginning":
                starts.append(node)
            elif node.type == "heredoc_body" and starts:
                self.heredocs[starts.pop(0).id] = node
            elif node.type in METHODS:
                self.methods.add(text(node.child_by_field_name("name")))
            elif node.type == "call" and _name(node) == "require":
                self._require(node)
        self.ctx.seed_packages()
        self.routes_file = "routes" in PurePosixPath(self.ctx.path).stem or (
            "/routes/" in self.ctx.path
        )
        self._collect(self.root, [])
        if "/config/routes/" in f"/{self.ctx.path}":  # part of the routes: draw(:api)
            self._route_block(self.root, _Routes())
        else:
            self._scope(self.root, [], {}, None)

    def _require(self, node: Node) -> None:
        value = self.string(next(iter(_args(node)), None), {})
        gem = value.value.split("/")[0] if value else ""
        gem = {"active_record": "activerecord"}.get(gem, gem)
        if (lib := RUBYGEMS.get(gem)) is None or gem in self.ctx.imports:
            return
        self.ctx.imports[gem] = (gem, lib)
        self.ctx.packages.add(gem)
        self.ctx.dependencies.append(
            Dependency(
                name=gem, ecosystem="rubygems", category=lib.category, engine=lib.engine,
                family=lib.family, source="import", location=self.ctx.location(node, None),
            )
        )  # fmt: skip

    # -- values --------------------------------------------------------------------------
    def string(self, node: Node | None, names: dict[str, StringValue | None]) -> StringValue | None:
        if node is None:
            return None
        kind = node.type
        if kind == "heredoc_beginning":
            body = self.heredocs.get(node.id)
            return self._parts(body, names) if body is not None else None
        if kind == "string":
            return self._parts(node, names)
        if kind in ("simple_symbol", "hash_key_symbol"):
            return StringValue(text(node).lstrip(":"))
        if kind == "chained_string":
            parts = [
                self.string(c, names) or StringValue(DYNAMIC, True) for c in node.named_children
            ]
            return StringValue("".join(p.value for p in parts), any(p.dynamic for p in parts))
        if kind == "binary" and text(node.child_by_field_name("operator")) == "+":
            left = self.string(node.child_by_field_name("left"), names)
            right = self.string(node.child_by_field_name("right"), names)
            if left is None and right is None:
                return None
            left, right = left or StringValue(DYNAMIC, True), right or StringValue(DYNAMIC, True)
            return StringValue(left.value + right.value, left.dynamic or right.dynamic)
        if kind == "constant":
            return self.constants.get(text(node))
        if kind == "identifier":
            return names.get(text(node))
        if kind == "array" and node.named_children:  # ["a = ?", value] with bound values
            return self.string(node.named_children[0], names)
        if kind == "call" and _name(node) in (
            "squish",
            "strip",
            "freeze",
            "strip_heredoc",
            "chomp",
        ):
            return self.string(node.child_by_field_name("receiver"), names)
        return None

    def _parts(self, node: Node, names: dict[str, StringValue | None]) -> StringValue:
        out, dynamic = "", False
        for part in node.named_children:
            if part.type == "interpolation":
                known = self.string(next(iter(part.named_children), None), names)
                out += known.value if known and not known.dynamic else DYNAMIC
                dynamic = dynamic or known is None or known.dynamic
            elif part.type == "escape_sequence":
                out += text(part).encode().decode("unicode_escape", errors="replace")
            elif part.type != "heredoc_end":
                out += text(part)
        return StringValue(out, dynamic)

    def _option(self, call: Node, name: str) -> Node | None:
        for arg in _args(call):
            if arg.type == "pair" and text(arg.child_by_field_name("key")).strip(":'\"") == name:
                return arg.child_by_field_name("value")
        return None

    def _option_text(self, call: Node, name: str) -> str | None:
        value = self.string(self._option(call, name), {})
        return value.value if value and not value.dynamic else None

    def _list(self, node: Node | None) -> list[str] | None:
        if node is None:
            return None
        items = [node] if node.type not in ("array", "symbol_array") else node.named_children
        return [text(i).lstrip(":").strip("\"'") for i in items]

    # -- classes -------------------------------------------------------------------------
    def _collect(self, node: Node, outer: list[str]) -> None:
        """First pass: constants and the classes of this file, in source order."""
        for child in node.named_children:
            if child.type in SCOPES:
                names = [*outer, _constant(child.child_by_field_name("name"))]
                if child.type == "class":
                    self._class(child, ".".join(names))
                else:
                    self.ctx.classes.add(".".join(names))
                body = child.child_by_field_name("body")
                if body is not None:
                    self._collect(body, names)
            elif child.type == "assignment":
                left = child.child_by_field_name("left")
                if left is not None and left.type == "constant":
                    name = text(left)
                    value = self.string(child.child_by_field_name("right"), {})
                    self.constants[name] = None if name in self.constants else value
            elif child.type in ("body_statement", "begin", "if", "unless"):
                self._collect(child, outer)

    def _class(self, node: Node, symbol: str) -> None:
        self.ctx.classes.add(symbol)
        holder = node.child_by_field_name("superclass")
        parent = holder.named_children[0] if holder and holder.named_children else None
        base = _constant(parent)
        parents = [base] if base else []
        body = node.child_by_field_name("body")
        statements = list(body.named_children) if body else []
        table: str | None = None
        abstract = False
        framework = ""
        columns: list[str] = []
        for item in statements:
            if item.type == "assignment":
                left, right = (
                    text(item.child_by_field_name("left")),
                    item.child_by_field_name("right"),
                )
                if left == "self.table_name" and (value := self.string(right, {})):
                    table = None if value.dynamic else value.value
                elif left == "self.abstract_class" and text(right) == "true":
                    abstract = True
            elif item.type == "call" and _name(item) in ("include", "extend", "prepend"):
                for arg in _args(item):
                    mixed = _constant(arg)
                    parents += [mixed] if mixed else []
                    framework = "mongoid" if mixed == "Mongoid.Document" else framework
            elif item.type == "call" and _name(item) == "store_in":
                table = self._option_text(item, "collection") or table
            elif item.type == "call" and _name(item) == "field" and (args := _args(item)):
                columns.append(text(args[0]).lstrip(":"))
        self.ctx.supertypes[symbol] = parents
        for name in parents:
            self._known(name)
        inherited = self._export(base) if base else None
        if parent is not None and text(parent).startswith("Sequel::Model"):
            framework = "sequel"
            if parent.type == "call" and table is None:
                stated = self.string(next(iter(_args(parent)), None), {})
                table = stated.value if stated and not stated.dynamic else None
        elif base in ("ApplicationRecord", "ActiveRecord.Base"):
            framework = "activerecord"
        elif inherited is not None and inherited.role in ("model", "abstract_model"):
            framework = inherited.package or "activerecord"
            if inherited.role == "model" and table is None and framework == "activerecord":
                self._define(node, symbol, framework, inherited.value or "", [], Certainty.INFERRED,
                             f"shares the table of {base}")  # fmt: skip
                return
        job = next((f for p, f in {**JOB_MODULES, **JOB_PARENTS}.items() if p in parents), "")
        if not job and inherited is not None and inherited.role == "job":
            job = inherited.package
        if job:
            self.ctx.exports[symbol] = Export("job", job)
            return
        if not framework:
            return
        if abstract or symbol == "ApplicationRecord":
            self.ctx.exports[symbol] = Export("abstract_model", framework)
            return
        default = plural(snake(symbol.rsplit(".", 1)[-1]))
        reason = f"the default name in {framework}" if table is None else "the class names it"
        certainty = Certainty.INFERRED if table is None else Certainty.EXACT
        self._define(node, symbol, framework, table or default, columns, certainty, reason)

    def _define(
        self, node: Node, symbol: str, framework: str, table: str, columns: list[str],
        certainty: Certainty, reason: str,
    ) -> None:  # fmt: skip
        document = framework == "mongoid"
        family = Family.DOCUMENT if document else Family.RELATIONAL
        self.ctx.exports[symbol] = Export("model", framework, None, table, symbol)
        model_definition(
            self.ctx, DETECTOR, node, framework, symbol,
            Target(kind=TargetKind.COLLECTION if document else TargetKind.TABLE, name=table,
                   family=family, engine="mongodb" if document else self.ctx.engine_for(family),
                   fields=columns),
            certainty, reason,
        )  # fmt: skip

    def _known(self, name: str) -> None:
        self.ctx.local_imports.setdefault(name, (f".{name}", name))

    def _export(self, name: str) -> Export | None:
        """What the scanned class of that name is, in this file or another."""
        self._known(name)
        own = [e for s, e in self.ctx.exports.items() if s == name or s.endswith("." + name)]
        return own[0] if len(own) == 1 else self.ctx.seeds.get(name)

    # -- traversal -----------------------------------------------------------------------
    def _scope(
        self, node: Node, outer: list[str], fields: dict[str, str], method: str | None
    ) -> None:
        """Statements of a class, module or file; methods get their own variables."""
        owner = ".".join(outer)
        for child in node.named_children:
            if child.type in SCOPES:
                names = [*outer, _constant(child.child_by_field_name("name"))]
                body = child.child_by_field_name("body")
                known: dict[str, str] = {}
                for item in walk(child):  # @order = Order.find(...) anywhere in the class
                    if item.type == "assignment":
                        self._assign(item, known, fields_only=True)
                if child.type == "class":
                    self._class_component(child, ".".join(names))
                if body is not None:
                    self._scope(body, names, known, None)
            elif child.type in METHODS:
                name = text(child.child_by_field_name("name"))
                symbol = f"{owner}.{name}" if owner else name
                self.ctx.define(symbol, child)
                self._body(child, owner, symbol, dict(fields))
            elif child.type in ("body_statement", "begin"):
                self._scope(child, outer, fields, method)
            elif child.type == "call" and self._routes_call(child):
                continue
            else:
                self._body(child, owner, owner or None, dict(fields))

    def _class_component(self, node: Node, symbol: str) -> None:
        parents = self.ctx.supertypes.get(symbol, [])
        export = self.ctx.exports.get(symbol)
        framework = export.package if export is not None and export.role == "job" else ""
        body = node.child_by_field_name("body")
        members = list(body.named_children) if body else []
        perform = next((m for m in members if m.type == "method"
                        and text(m.child_by_field_name("name")) == "perform"), None)  # fmt: skip
        if framework and perform is not None:
            self.ctx.component(ComponentKind.JOB, symbol, perform, framework, f"{symbol}.perform")
        elif "Sidekiq.IterableJob" in parents:  # Sidekiq itself provides perform
            self.ctx.define(f"{symbol}.perform", node)
            self.ctx.component(ComponentKind.JOB, symbol, node, framework, f"{symbol}.perform")
        parent = text(node.child_by_field_name("superclass"))
        if "ActiveRecord::Migration" in parent:
            stem = PurePosixPath(self.ctx.path).name
            version = re.match(r"\d+", stem)
            self.ctx.component(
                ComponentKind.MIGRATION, stem, node, "rails", symbol,
                version=version[0] if version else None,
            )  # fmt: skip
            script = parse_rails_migration(node, lambda n: self.string(n, {}))
            self.ctx.migrations.append(
                MigrationFile(
                    path=self.ctx.path, tool="rails", version=version[0] if version else None,
                    language="ruby", operations=script.operations,
                )
            )  # fmt: skip

    def _assign(self, node: Node, types: dict[str, str], fields_only: bool = False) -> None:
        left, right = node.child_by_field_name("left"), node.child_by_field_name("right")
        if left is None or right is None:
            return
        name = text(left)
        if left.type not in ("identifier", "instance_variable", "global_variable"):
            return
        if fields_only and left.type == "identifier":
            return
        root, chain = self._chain(right)
        constant = _constant(root)
        if (
            constant in ("Redis", "ConnectionPool", "RedisClient")
            and "redis" in text(right).lower()
        ):
            self.redis_names.add(name)
        if constant and chain and chain[-1].rstrip("!") in INSTANCE | {"new"}:
            kind = constant if len(chain) == 1 or self._is_model(constant) else ""
            types[name] = kind if types.get(name, kind) == kind else ""
        elif name in types:
            types[name] = ""  # assigned from something else: not known

    def _is_model(self, name: str) -> bool:
        export = self._export(name) if name else None
        return export is not None and export.role == "model"

    @staticmethod
    def _chain(node: Node | None) -> tuple[Node | None, list[str]]:
        """``Order.where(x).first`` as (Order, [where, first])."""
        names: list[str] = []
        while node is not None and node.type == "call":
            receiver = node.child_by_field_name("receiver")
            if receiver is None:
                break
            names.insert(0, _name(node))
            node = receiver
        return node, names

    def _body(self, node: Node, owner: str, symbol: str | None, types: dict[str, str]) -> None:
        strings: dict[str, StringValue | None] = {}
        for child in walk(node):
            if child.type == "assignment":
                self._assign(child, types)
                name = text(child.child_by_field_name("left"))
                value = self.string(child.child_by_field_name("right"), strings)
                strings[name] = None if name in strings else value
            elif child.type == "operator_assignment":  # sql << "...", sql += "..."
                strings[text(child.child_by_field_name("left"))] = None
            elif child.type == "call":
                self._call(child, owner, symbol, types, strings)
            elif child.type == "identifier" and owner and text(child) in self.methods:
                parent = child.parent
                if parent is None or parent.type in (
                    "body_statement",
                    "then",
                    "else",
                    "assignment",
                ):
                    self.ctx.call_site("calls", ("member", owner, text(child)), symbol, child)

    # -- calls ---------------------------------------------------------------------------
    def _call(
        self, call: Node, owner: str, symbol: str | None, types: dict[str, str],
        strings: dict[str, StringValue | None],
    ) -> None:  # fmt: skip
        name = _name(call)
        receiver = call.child_by_field_name("receiver")
        args = _args(call)
        if name in SQL_METHODS and args:
            query = self.string(args[0], strings)
            if query is not None and sqlmod.looks_like_sql(query.value):
                self.ctx.sql_facts(DETECTOR, call, symbol, query, f"{name}()")
                return
        if self._migration(call, name, args, symbol):
            return
        if receiver is None and self._sinatra(call, name, args, symbol):
            return
        if receiver is not None and self._stores(call, name, receiver, args, symbol, strings):
            return
        parent = call.parent
        if parent is not None and parent.type == "call":
            outer = parent.child_by_field_name("receiver")
            if outer is not None and outer.id == call.id:
                return  # judged once, at the end of the chain
        self._chain_use(call, owner, symbol, types)

    def _chain_use(self, call: Node, owner: str, symbol: str | None, types: dict[str, str]) -> None:
        root, chain = self._chain(call)
        if root is None:
            return
        constant = _constant(root)
        instance = False
        if root.type == "call":  # a bare method call begins the chain
            chain = [_name(root), *chain]
            constant, instance = owner, True
            self.ctx.call_site("calls", ("member", owner, _name(root)), symbol, call)
        elif root.type == "self":
            constant, instance = owner, True
            if chain:
                self.ctx.call_site("calls", ("member", owner, chain[0]), symbol, call)
        elif root.type in ("identifier", "instance_variable", "global_variable"):
            constant, instance = types.get(text(root), ""), True
        elif root.type == "element_reference":
            self._dataset(call, root, chain, symbol)
        if not constant or not chain:
            return
        if self._is_model(constant):
            self._model_use(call, constant, chain, symbol, instance)
        if root.type in ("call", "self"):
            return
        self._known(constant)
        if set(chain) & ENQUEUE:
            self.ctx.call_site("enqueues", ("module", constant, "perform"), symbol, call)
        elif chain[0] == "new" and len(chain) > 1:  # Service.new(x).call
            self.ctx.call_site("calls", ("module", constant, chain[1]), symbol, call)
        else:
            self.ctx.call_site("calls", ("module", constant, chain[0]), symbol, call)

    def _operation(self, chain: list[str], instance: bool) -> tuple[Operation, str] | None:
        """The last thing a chain does to its model. ``Order.find(1).lines.destroy_all``
        only reads orders: once it holds a record, an unknown method leads elsewhere."""
        found: tuple[Operation, str] | None = None
        single = instance
        for method in chain:
            base = method.rstrip("!")
            if base in QUERY_OPERATIONS:
                found = (QUERY_OPERATIONS[base], method)
                single = single or base in INSTANCE
            elif base in INSTANCE:
                single = True
            elif single:
                break
        return found

    def _model_use(
        self, node: Node, constant: str, chain: list[str], symbol: str | None, instance: bool
    ) -> None:
        export = self._export(constant)
        found = self._operation(chain, instance)
        if export is None or found is None:
            return
        family = Family.DOCUMENT if export.package == "mongoid" else Family.RELATIONAL
        model_fact(self.ctx, DETECTOR, node, symbol, export.package or "activerecord",
                   export.symbol, found[0], f"{constant}.{found[1]}", family)  # fmt: skip

    def _dataset(self, call: Node, root: Node, chain: list[str], symbol: str | None) -> None:
        """Sequel: ``DB[:orders].where(...).update(...)``"""
        source = root.child_by_field_name("object") or root.named_children[0]
        table = self.string(root.named_children[-1], {}) if len(root.named_children) == 2 else None
        if text(source) not in ("DB", "@db", "db") or table is None or table.dynamic:
            return
        if text(source) != "DB" and not self.ctx.uses("sequel"):
            return
        found = self._operation(chain, False) or (R, "[]")
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL),
            found[0], Certainty.INFERRED, f"Sequel dataset {found[1]}",
        )  # fmt: skip

    def _stores(
        self, call: Node, name: str, receiver: Node, args: list[Node], symbol: str | None,
        strings: dict[str, StringValue | None],
    ) -> bool:  # fmt: skip
        source = text(receiver).rsplit(".", 1)[-1].lstrip("@$")
        block = call.child_by_field_name("block")
        redis = text(receiver) in self.redis_names or re.search(r"(^|_)redis$", source.lower())
        if name in ("with", "redis", "then") and (redis or name == "redis") and block is not None:
            for child in walk(block):  # redis.with { |conn| conn.get("x") }
                if child.type == "block_parameters" and child.named_children:
                    self.redis_names.add(text(child.named_children[0]))
                    break
            return False
        base = name.rstrip("?!")
        if redis and args and base in REDIS_OPERATIONS:
            key = self.string(args[0], strings)
            key_fact(self.ctx, DETECTOR, call, symbol, key, REDIS_OPERATIONS[base], f"redis {name}")
            return True
        if receiver.type == "element_reference" and name in MONGO_OPERATIONS:
            if ("_" in name or self.ctx.uses("mongo")) and len(receiver.named_children) == 2:
                collection = self.string(receiver.named_children[-1], strings)
                collection_fact(self.ctx, DETECTOR, call, symbol,
                                collection or StringValue(DYNAMIC, True),
                                MONGO_OPERATIONS[name], f"Mongo collection {name}()")  # fmt: skip
                return True
        return False

    def _migration(self, call: Node, name: str, args: list[Node], symbol: str | None) -> bool:
        if name not in MIGRATION_TABLE and name not in MIGRATION_COLUMN:
            return False
        if call.child_by_field_name("receiver") is not None or not args:
            return False
        if PurePosixPath(self.ctx.path).name in ("schema.rb", "structure.rb"):
            return True  # the current state of the schema, not a change to it
        table = self.string(args[0], {})
        if table is None or table.dynamic:
            return True
        fields: list[str] = []
        if name in MIGRATION_COLUMN and len(args) > 1 and args[1].type == "simple_symbol":
            fields.append(text(args[1]).lstrip(":"))
        block = call.child_by_field_name("block")
        for item in walk(block) if block is not None else []:
            if item.type == "call" and (inner := _args(item)) and inner[0].type == "simple_symbol":
                if text(item.child_by_field_name("receiver")) and _name(item) != "index":
                    fields.append(text(inner[0]).lstrip(":"))
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL,
                   fields=list(dict.fromkeys(fields))),
            DDL, Certainty.EXACT, f"Rails migration {name}",
        )  # fmt: skip
        return True

    # -- routes --------------------------------------------------------------------------
    def _sinatra(self, call: Node, name: str, args: list[Node], symbol: str | None) -> bool:
        block = call.child_by_field_name("block")
        if name not in HTTP or block is None or not args or self.routes_file:
            return False
        parents = self.ctx.supertypes.get(symbol or "", [])
        if not self.ctx.uses("sinatra") and not {"Sinatra.Base", "Sinatra.Application"} & {
            *parents
        }:
            return False
        path = self.string(args[0], {})
        if path is not None and path.value.startswith("/"):
            self.ctx.component(
                ComponentKind.ENDPOINT, f"{name.upper()} {path.value}", call, "sinatra", symbol,
                methods=[name.upper()], path=path.value,
            )  # fmt: skip
        return False

    def _routes_call(self, call: Node) -> bool:
        block = call.child_by_field_name("block")
        drawn = _name(call) == "draw" and text(call.child_by_field_name("receiver")).endswith(
            "routes"
        )
        if block is None or not drawn:
            return False
        self._route_block(block, _Routes())
        return True

    def _route_block(self, block: Node, at: _Routes) -> None:
        for child in block.named_children:
            if child.type == "call":
                self._route(child, at)
            elif child.type in ("body_statement", "block_body", "if", "unless", "then", "else"):
                self._route_block(child, at)

    def _route(self, call: Node, at: _Routes) -> None:
        name, args = _name(call), _args(call)
        block = call.child_by_field_name("block")
        plain = [v for a in args if a.type != "pair" and (v := self.string(a, {})) is not None]
        first = plain[0].value if plain else ""
        if name == "namespace" and first:
            path = self._option_text(call, "path")
            module = self._option_text(call, "module") or first
            inner = _Routes(f"{at.nested or at.path}/{(first if path is None else path).strip('/')}",
                            f"{at.module}/{module}".strip("/"))  # fmt: skip
            self._nested(block, inner)
        elif name in ("scope", "controller", "constraints", "defaults", "concern"):
            path = (self._option_text(call, "path") or (first if name == "scope" else "")).strip(
                "/"
            )
            module = self._option_text(call, "module") or ""
            controller = (
                first if name == "controller" else self._option_text(call, "controller") or ""
            )
            inner = at.child(f"{at.nested or at.path}/{path}".rstrip("/"),
                             f"{at.module}/{module}".strip("/"), controller)  # fmt: skip
            inner.member, inner.collection = at.member, at.collection
            if name != "concern":
                self._nested(block, inner)
        elif name in ("resources", "resource"):
            for value in plain:
                self._resource(call, name == "resource", value.value, at, block)
        elif name in ("member", "collection") and block is not None:
            inner = at.child(at.member if name == "member" else at.collection, at.module)
            self._route_block(block, inner)
        elif name == "root":
            target = self._option_text(call, "to") or first
            self._endpoint(call, "GET", (at.nested or at.path) or "/", target, at, 0)
        elif name in HTTP or name == "match":
            self._verb(call, name, args, plain, at)
        elif block is not None:
            self._nested(block, at)

    def _nested(self, block: Node | None, at: _Routes) -> None:
        if block is not None:
            self._route_block(block, at)

    def _verb(
        self, call: Node, name: str, args: list[Node], plain: list[StringValue], at: _Routes
    ) -> None:
        target = self._option_text(call, "to")
        paths = [p.value for p in plain]
        for arg in args:  # get "/a" => "b#c"
            key = arg.child_by_field_name("key") if arg.type == "pair" else None
            if key is not None and key.type == "string":
                paths, target = [text(key).strip("\"'")], text(arg.child_by_field_name("value"))
                target = target.strip("\"'")
        on = self._option_text(call, "on")
        base = at.member if on == "member" else at.collection if on == "collection" else ""
        base = base or at.nested or at.path
        methods = [name] if name != "match" else self._list(self._option(call, "via")) or ["all"]
        step = 0
        for path in paths:
            goal = target
            if goal is None or "#" not in goal:
                action = self._option_text(call, "action") or goal or path.strip("/")
                controller = self._option_text(call, "controller") or at.controller
                if not controller and "/" in path.strip("/"):  # get "health/show"
                    controller, _, action = path.strip("/").rpartition("/")
                goal = f"{controller}#{action.replace('-', '_')}" if controller else ""
            for method in methods:
                full = f"{base}/{path.strip('/')}".replace("(.:format)", "")
                self._endpoint(call, method.upper(), full, goal, at, step)
                step += 1

    def _resource(
        self, call: Node, single: bool, name: str, at: _Routes, block: Node | None
    ) -> None:
        only, omitted = (
            self._list(self._option(call, "only")),
            self._list(self._option(call, "except")),
        )
        path = self._option_text(call, "path")
        controller = self._option_text(call, "controller") or (plural(name) if single else name)
        module = self._option_text(call, "module")
        inner = at.child("", f"{at.module}/{module or ''}".strip("/"), controller)
        base = f"{at.nested or at.path}/{(name if path is None else path).strip('/')}".rstrip("/")
        param = self._option_text(call, "param") or "id"
        inner.path = inner.collection = base
        inner.member = base if single else f"{base}/:{param}"
        owner = name[:-3] + "y" if name.endswith("ies") else name.removesuffix("s")
        inner.nested = base if single else f"{base}/:{owner}_{param}"
        step = 0
        for action, method, tail in RESOURCE_ACTIONS:
            if (only is not None and action not in only) or action in (omitted or []):
                continue
            if single:
                if action == "index":
                    continue
            suffix = tail.replace("/:id", "") if single else tail.replace(":id", f":{param}")
            self._endpoint(call, method, base + suffix,
                           f"{controller}#{action}", inner, step)  # fmt: skip
            step += 1
        if block is not None:
            self._route_block(block, inner)

    def _endpoint(
        self, call: Node, method: str, path: str, target: str, at: _Routes, step: int
    ) -> None:
        controller, _, action = target.partition("#")
        handler = None
        place = _split(call, step)
        if controller and action:
            full = f"{at.module}/{controller}".strip("/")
            names = [
                "".join(w[:1].upper() + w[1:] for w in part.split("_")) for part in full.split("/")
            ]
            owner = ".".join(names) + "Controller"
            handler = f"{owner}.{action}"
            self._known(owner)
            self.ctx.call_site("calls", ("module", owner, action), None, place)
        route = "/" + path.strip("/")
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{method} {route}", call, "rails", None, body=place,
            methods=[method], path=route, handler=handler,
        )  # fmt: skip


def detect(ctx: FileContext, root: Node) -> None:
    RubyDetector(ctx, root).run()
