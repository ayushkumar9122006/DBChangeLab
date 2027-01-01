"""Java: JDBC, Spring JdbcTemplate / JdbcClient, JPA and Hibernate, Spring Data, MyBatis
annotations, the MongoDB driver and MongoTemplate, Jedis / Lettuce / RedisTemplate, Spring MVC
and JAX-RS endpoints, Spring scheduled jobs and listeners.

Receivers are recognised by their declared type (fields, parameters, local variables)."""

from __future__ import annotations

import re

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
from dbchangelab_analysis.libraries import JAVA_IMPORTS, MAVEN
from dbchangelab_analysis.model import (
    Certainty,
    ComponentKind,
    Dependency,
    Family,
    Operation,
    Target,
    TargetKind,
)
from dbchangelab_analysis.naming import snake
from dbchangelab_analysis.parsing import DYNAMIC, PERCENT, StringValue, text, walk

DETECTOR = "java"
VERSION = "1"

CLASSES = {"class_declaration", "interface_declaration", "record_declaration", "enum_declaration"}
SQL_METHODS = {
    "prepareStatement", "prepareCall", "executeQuery", "executeUpdate", "execute", "addBatch",
    "executeLargeUpdate", "query", "queryForObject", "queryForList", "queryForMap",
    "queryForRowSet", "queryForStream", "update", "batchUpdate", "sql", "createNativeQuery",
    "createNativeMutationQuery", "createUpdate", "createQuery", "createBatch", "prepareBatch",
    "createStatement", "select",
}  # fmt: skip
JPQL_METHODS = {"createQuery", "createSelectionQuery", "createMutationQuery"}
JPQL_ENTITY = re.compile(r"\b(?i:from|join(?:\s+fetch)?|update|into)\s+([A-Z]\w*)\b(?!\.)")
ENTITY_MANAGERS = {"EntityManager", "Session", "StatelessSession"}
EM_OPERATIONS = {
    "find": R, "getReference": R, "get": R, "load": R, "byId": R, "persist": W, "merge": W,
    "save": W, "saveOrUpdate": W, "update": W, "insert": W, "upsert": W, "remove": D, "delete": D,
}  # fmt: skip
RELATIONAL_REPOSITORIES = {
    "JpaRepository", "CrudRepository", "ListCrudRepository", "PagingAndSortingRepository",
    "ListPagingAndSortingRepository", "Repository", "ReactiveCrudRepository", "R2dbcRepository",
}  # fmt: skip
MONGO_REPOSITORIES = {"MongoRepository", "ReactiveMongoRepository"}
_DERIVED = (
    (re.compile(r"^(find|get|read|query|search|stream|count|exists)(?=[A-Z]|$)"), R),
    (re.compile(r"^(delete|remove)(?=[A-Z]|$)"), D),
    (re.compile(r"^(save|insert|update)(?=[A-Z]|$)"), W),
)
MONGO_OPERATIONS = {
    "find": R, "aggregate": R, "countDocuments": R, "estimatedDocumentCount": R, "distinct": R,
    "watch": R, "listIndexes": R, "insertOne": W, "insertMany": W, "updateOne": W,
    "updateMany": W, "replaceOne": W, "bulkWrite": W, "findOneAndUpdate": W,
    "findOneAndReplace": W, "deleteOne": D, "deleteMany": D, "findOneAndDelete": D,
    "createIndex": DDL, "createIndexes": DDL, "dropIndex": DDL, "dropIndexes": DDL, "drop": DDL,
}  # fmt: skip
TEMPLATE_OPERATIONS = {
    "find": R, "findOne": R, "findById": R, "findAll": R, "count": R, "exists": R,
    "aggregate": R, "findDistinct": R, "stream": R, "save": W, "insert": W, "insertAll": W,
    "updateFirst": W, "updateMulti": W, "upsert": W, "findAndModify": W, "findAndReplace": W,
    "remove": D, "findAndRemove": D, "findAllAndRemove": D, "dropCollection": DDL,
}  # fmt: skip
JEDIS = {"Jedis", "JedisPooled", "JedisCluster", "UnifiedJedis"}
LETTUCE = {"RedisCommands", "RedisAsyncCommands", "RedisReactiveCommands"}
REDIS_TEMPLATES = {"RedisTemplate", "StringRedisTemplate", "ReactiveStringRedisTemplate"}
REDIS_OPERATIONS = {
    **dict.fromkeys(
        ("get", "mget", "exists", "hget", "hgetall", "hmget", "hkeys", "hvals", "hexists", "hlen",
         "lrange", "llen", "smembers", "sismember", "scard", "zrange", "zrevrange", "zscore",
         "zrank", "zcard", "ttl", "pttl", "type", "strlen", "xrange", "xread", "xlen", "haskey",
         "multiget", "entries", "keys", "values", "members", "ismember", "range", "size", "score",
         "rank", "getexpire"), R),
    **dict.fromkeys(
        ("set", "setex", "psetex", "setnx", "mset", "hset", "hmset", "hsetnx", "hincrby", "lpush",
         "rpush", "lset", "sadd", "zadd", "zincrby", "incr", "incrby", "decr", "decrby", "expire",
         "pexpire", "persist", "append", "xadd", "setifabsent", "setifpresent", "increment",
         "decrement", "put", "putall", "putifabsent", "leftpush", "rightpush", "leftpushall",
         "rightpushall", "add"), W),
    **dict.fromkeys(
        ("del", "delete", "unlink", "hdel", "srem", "zrem", "lpop", "rpop", "spop", "lrem",
         "ltrim", "leftpop", "rightpop", "pop", "remove", "trim"), D),
}  # fmt: skip
SPRING_MAPPINGS = {
    "GetMapping": "GET", "PostMapping": "POST", "PutMapping": "PUT", "PatchMapping": "PATCH",
    "DeleteMapping": "DELETE",
}  # fmt: skip
JAXRS = {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
LISTENERS = {
    "KafkaListener": ("spring-kafka", "topics"), "RabbitListener": ("spring-rabbit", "queues"),
    "JmsListener": ("spring-jms", "destination"), "SqsListener": ("spring-sqs", "value"),
}  # fmt: skip
MYBATIS = {"Select", "Insert", "Update", "Delete"}
TO_MANY = {"OneToMany", "ManyToMany", "Transient", "ElementCollection"}
JDBC_ENGINES = {
    "postgresql": "postgresql", "mysql": "mysql", "mariadb": "mariadb", "sqlite": "sqlite",
    "sqlserver": "mssql", "oracle": "oracle",
}  # fmt: skip

Type = tuple[str, list[str]]


def _type(node: Node | None) -> Type:
    """('List', ['Order']) for List<Order>; the last segment of a qualified name."""
    if node is None:
        return "", []
    if node.type == "generic_type":
        name = _type(node.named_children[0])[0]
        args = next((c for c in node.named_children if c.type == "type_arguments"), None)
        return name, [_type(c)[0] for c in args.named_children] if args else []
    if node.type == "array_type":
        return _type(node.child_by_field_name("element"))
    return text(node).rsplit(".", 1)[-1], []


def _args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    return [c for c in args.named_children if "comment" not in c.type] if args else []


class _Scope:
    def __init__(self, parent: _Scope | None = None) -> None:
        self.parent = parent
        self.types: dict[str, Type] = {}
        self.strings: dict[str, StringValue | None] = {}
        self.collections: dict[str, StringValue] = {}

    def type_of(self, name: str) -> Type:
        if name in self.types:
            return self.types[name]
        return self.parent.type_of(name) if self.parent else ("", [])

    def string(self, name: str) -> StringValue | None:
        if name in self.strings:
            return self.strings[name]
        return self.parent.string(name) if self.parent else None

    def collection(self, name: str) -> StringValue | None:
        return self.collections.get(name) or (self.parent.collection(name) if self.parent else None)


class JavaDetector:
    """Also the base of the Kotlin detector, which overrides how the syntax tree is read."""

    detector = DETECTOR
    classes = CLASSES
    call_type = "method_invocation"
    field_types: tuple[str, ...] = ("field_declaration", "constant_declaration")
    method_types: tuple[str, ...] = ("method_declaration", "constructor_declaration")
    variable_types: tuple[str, ...] = (
        "formal_parameter", "local_variable_declaration", "resource", "enhanced_for_statement",
    )  # fmt: skip

    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.imported: set[str] = set()  # full names, wildcards included

    def run(self) -> None:
        self._imports()
        self.ctx.seed_packages()
        for node in walk(self.root):
            if node.type in self.classes and (names := self._enclosing(node)) is not None:
                self._class(node, ".".join(names))

    # -- how this language's tree is read ---------------------------------------------------
    def type_of(self, node: Node | None) -> Type:
        return _type(node)

    def args(self, call: Node) -> list[Node]:
        return _args(call)

    def name(self, call: Node) -> str:
        return text(call.child_by_field_name("name"))

    def receiver(self, call: Node) -> Node | None:
        return call.child_by_field_name("object")

    def members(self, node: Node) -> list[Node]:
        body = node.child_by_field_name("body")
        return list(body.named_children) if body else []

    def parameters(self, node: Node) -> list[Node]:
        """What a class declares in its header: the components of a record."""
        header = node.child_by_field_name("parameters")
        return list(header.named_children) if header else []

    def parents(self, node: Node) -> list[Type]:
        return [
            _type(parent)
            for child in node.named_children
            if child.type == "extends_interfaces"
            for parent in child.named_children[0].named_children
        ]

    def field_name(self, node: Node, member: Node) -> str | None:
        """The name of a persistent field, or None for anything else."""
        if member.type != "field_declaration":
            return None
        if any(text(c) == "static" for c in member.named_children[0].children):
            return None
        declarator = member.child_by_field_name("declarator")
        return text(declarator.child_by_field_name("name")) if declarator else None

    def _enclosing(self, node: Node) -> list[str] | None:
        """Names of the class and the classes around it; None for a class inside a method."""
        names: list[str] = []
        current: Node | None = node
        while current is not None:
            if current.type in self.classes:
                names.insert(0, text(current.child_by_field_name("name")))
            elif current.type in self.method_types:
                return None
            current = current.parent
        return names

    def _imports(self) -> None:
        for node in self.root.named_children:
            if node.type == "package_declaration" and node.named_children:
                self.ctx.namespace = text(node.named_children[-1])
            if node.type != "import_declaration" or not node.named_children:
                continue
            name = text(node.named_children[0])
            self.imported.add(name)
            static = any(text(c) == "static" for c in node.children)
            wildcard = any(c.type == "asterisk" for c in node.named_children)
            if not static and not wildcard:
                simple = name.rsplit(".", 1)[-1]
                self.ctx.local_imports[simple] = (name, simple)
            self._library(node, name)

    def _library(self, node: Node, name: str) -> None:
        artifact = next((a for p, a in JAVA_IMPORTS.items() if name.startswith(p)), None)
        if artifact is None or artifact in self.ctx.imports:
            return
        lib = MAVEN[artifact]
        self.ctx.imports[artifact] = (artifact, lib)
        self.ctx.packages.add(artifact)
        self.ctx.dependencies.append(
            Dependency(
                name=artifact, ecosystem="maven", category=lib.category, engine=lib.engine,
                family=lib.family, source="import", location=self.ctx.location(node, None),
            )
        )  # fmt: skip

    def _imports_from(self, prefix: str) -> bool:
        return any(name.startswith(prefix) for name in self.imported)

    # -- values --------------------------------------------------------------------------
    def string(self, node: Node | None, scope: _Scope) -> StringValue | None:
        if node is None:
            return None
        kind = node.type
        if kind == "string_literal":
            parts = [
                text(c).encode().decode("unicode_escape", errors="replace")
                if c.type == "escape_sequence" else text(c)
                for c in node.named_children
            ]  # fmt: skip
            return StringValue("".join(parts))
        if kind == "binary_expression" and text(node.child_by_field_name("operator")) == "+":
            left = self.string(node.child_by_field_name("left"), scope)
            right = self.string(node.child_by_field_name("right"), scope)
            if left is None and right is None:
                return None
            left = left or StringValue(DYNAMIC, True)
            right = right or StringValue(DYNAMIC, True)
            return StringValue(left.value + right.value, left.dynamic or right.dynamic)
        if kind == "parenthesized_expression" and node.named_children:
            return self.string(node.named_children[0], scope)
        if kind == "identifier":
            return scope.string(text(node))
        if kind == "method_invocation":
            name = self.name(node)
            source = self.receiver(node)
            if name == "format" and text(source) == "String":
                source = next(iter(self.args(node)), None)
            elif name != "formatted":
                return None
            base = self.string(source, scope)
            return StringValue(PERCENT.sub(DYNAMIC, base.value), True) if base else None
        if kind in ("element_value_array_initializer", "array_initializer"):
            values = [self.string(c, scope) for c in node.named_children]
            found = [v for v in values if v is not None]
            if not found or len(found) != len(values):
                return None
            return StringValue(" ".join(v.value for v in found), any(v.dynamic for v in found))
        return None

    def annotations(self, node: Node, scope: _Scope) -> dict[str, dict[str, Node]]:
        out: dict[str, dict[str, Node]] = {}
        modifiers = next((c for c in node.named_children if c.type == "modifiers"), None)
        for child in modifiers.named_children if modifiers else []:
            if child.type not in ("annotation", "marker_annotation"):
                continue
            values: dict[str, Node] = {}
            for arg in self.args(child):
                key, value = arg.child_by_field_name("key"), arg.child_by_field_name("value")
                if arg.type == "element_value_pair" and key is not None and value is not None:
                    values[text(key)] = value
                else:
                    values["value"] = arg
            out[text(child.child_by_field_name("name")).rsplit(".", 1)[-1]] = values
        return out

    def _annotation_text(
        self, values: dict[str, Node], scope: _Scope, *names: str
    ) -> StringValue | None:
        for name in names:
            if name in values:
                return self.string(values[name], scope)
        return None

    # -- declarations --------------------------------------------------------------------
    def _declare(self, node: Node, scope: _Scope) -> None:
        """A field, parameter, local variable, resource or loop variable."""
        type_node = node.child_by_field_name("type")
        declared = self.type_of(type_node)
        pairs = [
            (d.child_by_field_name("name"), d.child_by_field_name("value"))
            for d in node.children_by_field_name("declarator")
        ] or [(node.child_by_field_name("name"), node.child_by_field_name("value"))]
        for name_node, value in pairs:
            name = text(name_node)
            if not name:
                continue
            kind = declared
            if declared[0] == "var" and value is not None:
                creation = value.type == "object_creation_expression"
                kind = self.type_of(value.child_by_field_name("type")) if creation else ("", [])
            scope.types[name] = kind
            self._same_package(kind[0])
            string = self.string(value, scope)
            if string is not None:
                scope.strings[name] = string
            elif name in scope.strings:
                scope.strings[name] = None
            if (collection := self._collection(value, scope)) is not None:
                scope.collections[name] = collection

    def _same_package(self, name: str) -> None:
        if name[:1].isupper():
            self.ctx.local_imports.setdefault(name, (f".{name}", name))

    def _collection(self, node: Node | None, scope: _Scope) -> StringValue | None:
        """The collection behind an expression: a variable or a getCollection() call."""
        if node is None:
            return None
        if node.type == self.call_type:
            name = self.name(node)
            if name == "getCollection" and (args := self.args(node)):
                return self.string(args[0], scope) or StringValue(DYNAMIC, True)
            if name in ("withDocumentClass", "withCodecRegistry", "withReadPreference"):
                return self._collection(self.receiver(node), scope)
            return None
        return scope.collection(self._leaf(node))

    def _leaf(self, node: Node | None) -> str:
        if node is None:
            return ""
        if node.type == "field_access":
            inner = node.child_by_field_name("object")
            return text(node.child_by_field_name("field")) if text(inner) == "this" else ""
        return text(node) if node.type == "identifier" else ""

    def _class(self, node: Node, symbol: str) -> None:
        members = self.members(node)
        scope = _Scope()
        self.ctx.classes.add(symbol)
        for member in members:
            if member.type in self.field_types:
                self._declare(member, scope)
        parameters = self.parameters(node)
        for parameter in parameters:
            self._declare(parameter, scope)
        notes = self.annotations(node, scope)
        self._model(node, symbol, [*parameters, *members], notes, scope)
        entity = self._repository(node, symbol)
        prefix = self._annotation_text(notes.get("RequestMapping", {}), scope, "value", "path")
        prefix = prefix or self._annotation_text(notes.get("Path", {}), scope, "value")
        for member in members:
            if member.type in self.field_types:
                self._calls(member, symbol, None, scope)
            elif member.type in self.method_types:
                self._method(member, symbol, scope, prefix, entity)

    def _model(
        self, node: Node, symbol: str, members: list[Node], notes: dict[str, dict[str, Node]],
        scope: _Scope,
    ) -> None:  # fmt: skip
        document = notes.get("Document")
        spring_table = "Table" in notes and self._imports_from("org.springframework.data.relat")
        if document is not None and self._imports_from("org.springframework.data.mongodb"):
            name = self._annotation_text(document, scope, "collection", "value")
            default = symbol[:1].lower() + symbol[1:]
            model_definition(
                self.ctx, self.detector, node, "spring-data-mongodb", symbol,
                Target(kind=TargetKind.COLLECTION, name=name.value if name else default,
                       family=Family.DOCUMENT, engine="mongodb"),
                Certainty.EXACT if name else Certainty.INFERRED,
                "@Document names the collection" if name else "Spring Data's default collection name",
            )  # fmt: skip
            return
        if "Entity" not in notes and not spring_table:
            return
        table = notes.get("Table", {})
        name = self._annotation_text(table, scope, "name", "value")
        schema = self._annotation_text(table, scope, "schema")
        fields = []
        for member in members:
            own = self.field_name(node, member)
            marks = self.annotations(member, scope) if own else {}
            if own is None or TO_MANY & marks.keys():
                continue
            column = self._annotation_text(
                marks.get("JoinColumn") or marks.get("Column") or {}, scope, "name", "value"
            )
            suffix = "_id" if {"ManyToOne", "OneToOne"} & marks.keys() else ""
            fields.append(column.value if column else snake(own) + suffix)
        table_name = name.value if name else snake(symbol.rsplit(".", 1)[-1])
        model_definition(
            self.ctx, self.detector, node, "jpa", symbol.rsplit(".", 1)[-1],
            Target(kind=TargetKind.TABLE, name=f"{schema.value}.{table_name}" if schema else table_name,
                   family=Family.RELATIONAL, fields=fields),
            Certainty.EXACT if name else Certainty.INFERRED,
            "@Table names the table" if name else "default table name (Spring's naming strategy)",
        )  # fmt: skip

    def _repository(self, node: Node, symbol: str) -> tuple[str, str] | None:
        """(framework, entity) when the interface is a Spring Data repository."""
        for name, args in self.parents(node):
            if not args:
                continue
            if name in MONGO_REPOSITORIES:
                framework = "spring-data-mongodb"
            elif name in RELATIONAL_REPOSITORIES:
                framework = "jpa"
            else:
                continue
            self.ctx.exports[symbol] = Export("repository", framework, None, args[0])
            return framework, args[0]
        return None

    def _entity_fact(
        self, node: Node, symbol: str, framework: str, entity: str, operation: Operation, how: str
    ) -> None:
        family = Family.DOCUMENT if framework == "spring-data-mongodb" else Family.RELATIONAL
        model_fact(self.ctx, self.detector, node, symbol, framework, entity, operation, how, family)

    def _jpql(self, node: Node, symbol: str, query: StringValue, how: str) -> None:
        start = query.value.lstrip()[:6].lower()
        main = {"update": W, "delete": D, "insert": W}.get(start, R)
        for i, name in enumerate(dict.fromkeys(JPQL_ENTITY.findall(query.value))):
            if name == DYNAMIC:
                continue
            self._entity_fact(node, symbol, "jpa", name, main if i == 0 else R, how)

    def _method(
        self, node: Node, owner: str, outer: _Scope, prefix: StringValue | None,
        entity: tuple[str, str] | None,
    ) -> None:  # fmt: skip
        name = text(node.child_by_field_name("name"))
        symbol = f"{owner}.{name}" if owner else name
        self.ctx.define(symbol, node)
        scope = _Scope(outer)
        for child in walk(node):
            if child.type in self.variable_types:
                self._declare(child, scope)
            elif child.type == "assignment_expression":
                target = self._leaf(child.child_by_field_name("left"))
                if scope.string(target) is not None:
                    scope.strings[target] = None  # reassigned: its value is not known
        notes = self.annotations(node, scope)
        self._endpoint(node, symbol, notes, prefix, scope)
        self._job(node, symbol, notes, scope)
        self._query_annotations(node, symbol, name, notes, scope, entity)
        self._calls(node, owner, symbol, scope)

    def _query_annotations(
        self, node: Node, symbol: str, name: str, notes: dict[str, dict[str, Node]],
        scope: _Scope, entity: tuple[str, str] | None,
    ) -> None:  # fmt: skip
        if self._imports_from("org.apache.ibatis") or self._imports_from("org.jdbi"):
            for note in ("SqlQuery", "SqlUpdate", *MYBATIS):
                query = self._annotation_text(notes.get(note, {}), scope, "value")
                if query is None or "<script>" in query.value:
                    continue
                sql = re.sub(r"#\{[^}]*\}", "?", query.value)
                dynamic = re.sub(r"\$\{[^}]*\}", DYNAMIC, sql)
                value = StringValue(dynamic, query.dynamic or dynamic != sql)
                self.ctx.sql_facts(self.detector, node, symbol, value, f"@{note}")
        if entity is None:
            return
        framework, model = entity
        query = self._annotation_text(notes.get("Query", {}), scope, "value")
        if query is not None and framework == "jpa":
            native = text(notes["Query"].get("nativeQuery")) == "true" or "NativeQuery" in notes
            if native or self._imports_from("org.springframework.data.jdbc"):
                self.ctx.sql_facts(self.detector, node, symbol, query, "@Query")
            else:
                query.value = query.value.replace("#{#entityName}", model)
                self._jpql(node, symbol, query, "@Query in JPQL")
            return
        operation = next((op for pattern, op in _DERIVED if pattern.match(name)), None)
        if operation is not None:
            how = f"query method {name} of a Spring Data repository"
            self._entity_fact(node, symbol, framework, model, operation, how)

    def _endpoint(
        self, node: Node, symbol: str, notes: dict[str, dict[str, Node]],
        prefix: StringValue | None, scope: _Scope,
    ) -> None:  # fmt: skip
        method, path, framework = "", None, "spring"
        for note, values in notes.items():
            if note in SPRING_MAPPINGS:
                method = SPRING_MAPPINGS[note]
                path = self._annotation_text(values, scope, "value", "path")
            elif note == "RequestMapping":
                method = text(values.get("method")).rsplit(".", 1)[-1].strip("{} ") or "ANY"
                path = self._annotation_text(values, scope, "value", "path")
            elif note in JAXRS and not values:
                method, framework = note, "jax-rs"
                path = self._annotation_text(notes.get("Path", {}), scope, "value")
        if not method:
            return
        parts = [p.value.strip("/") for p in (prefix, path) if p is not None]
        route = "/" + "/".join(p for p in parts if p)
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{method} {route}", node, framework, symbol,
            methods=[method], path=route, handler=symbol,
        )  # fmt: skip

    def _job(
        self, node: Node, symbol: str, notes: dict[str, dict[str, Node]], scope: _Scope
    ) -> None:
        if (scheduled := notes.get("Scheduled")) is not None:
            cron = self._annotation_text(scheduled, scope, "cron")
            self.ctx.component(
                ComponentKind.JOB, symbol, node, "spring-scheduling", symbol,
                schedule=cron.value if cron else None,
            )  # fmt: skip
        for note, (framework, key) in LISTENERS.items():
            if note in notes:
                queue = self._annotation_text(notes[note], scope, key, "value")
                self.ctx.component(
                    ComponentKind.JOB, symbol, node, framework, symbol,
                    queue=queue.value if queue else None,
                )  # fmt: skip

    # -- calls ---------------------------------------------------------------------------
    def _calls(self, node: Node, owner: str, symbol: str | None, scope: _Scope) -> None:
        for call in walk(node):
            if call.type == self.call_type:
                self._call(call, owner, symbol or owner, scope)

    def _call(self, call: Node, owner: str, symbol: str, scope: _Scope) -> None:
        name = self.name(call)
        receiver = self.receiver(call)
        args = self.args(call)
        if receiver is None or receiver.type in ("this", "this_expression"):
            self._own_call(call, owner, name, symbol)
            return
        leaf = self._leaf(receiver)
        kind, _ = scope.type_of(leaf) if leaf else ("", [])
        first = self.string(args[0], scope) if args else None

        if kind in JEDIS | LETTUCE:
            if (operation := REDIS_OPERATIONS.get(name.lower())) and args:
                key_fact(
                    self.ctx, self.detector, call, symbol, first, operation, f"{kind}.{name}()"
                )
            return
        if self._redis_template(call, name, receiver, kind, first, symbol, scope):
            return
        if name == "getConnection" and leaf == "DriverManager" and first is not None:
            engine = JDBC_ENGINES.get([*first.value.split(":"), ""][1])
            self.ctx.component(
                ComponentKind.CONNECTION, engine or "jdbc", call, "jdbc", symbol, engine=engine
            )
            return
        if name in MONGO_OPERATIONS:
            collection = self._collection(receiver, scope)
            if collection is not None:
                operation = MONGO_OPERATIONS[name]
                how = f"MongoCollection.{name}()"
                collection_fact(self.ctx, self.detector, call, symbol, collection, operation, how)
                return
        if kind in ("MongoTemplate", "MongoOperations", "ReactiveMongoTemplate"):
            self._mongo_template(call, name, args, symbol, scope)
            return
        if name in JPQL_METHODS and first is not None and kind in ENTITY_MANAGERS:
            self._jpql(call, symbol, first, f"{kind}.{name}() in JPQL")
            return
        if name in SQL_METHODS and first is not None and sqlmod.looks_like_sql(first.value):
            self.ctx.sql_facts(self.detector, call, symbol, first, f"{name}()")
            return
        if kind in ENTITY_MANAGERS and name in EM_OPERATIONS and args:
            if model := self._model_of(args, scope):
                operation = EM_OPERATIONS[name]
                self._entity_fact(call, symbol, "jpa", model, operation, f"{kind}.{name}()")
            return
        type_name = kind or (leaf if leaf[:1].isupper() else "")
        if not type_name:
            return
        self._same_package(type_name)
        seed = self.ctx.seeds.get(type_name)
        if seed is not None and seed.role == "repository" and seed.value:
            for pattern, operation in _DERIVED:
                if pattern.match(name):
                    how = f"{type_name}.{name}() of a Spring Data repository"
                    self._entity_fact(call, symbol, seed.package, seed.value, operation, how)
        self.ctx.call_site("calls", ("module", type_name, name), symbol, call)

    def _own_call(self, call: Node, owner: str, name: str, symbol: str) -> None:
        self.ctx.call_site("calls", ("member", owner, name), symbol, call)

    def _model_of(self, args: list[Node], scope: _Scope) -> str | None:
        for arg in args:
            if arg.type == "class_literal":
                return self.type_of(arg.named_children[0])[0]
            if arg.type == "object_creation_expression":
                return self.type_of(arg.child_by_field_name("type"))[0]
            if arg.type == "identifier":
                name, inner = scope.type_of(text(arg))
                if inner and name in ("List", "Collection", "Set", "Iterable"):
                    return inner[0]
                if name[:1].isupper() and name not in ("Query", "String", "Long", "Integer"):
                    return name
        return None

    def _mongo_template(
        self, call: Node, name: str, args: list[Node], symbol: str, scope: _Scope
    ) -> None:
        operation = TEMPLATE_OPERATIONS.get(name)
        if operation is None or not args:
            return
        how = f"MongoTemplate.{name}()"
        explicit = self.string(args[-1], scope)
        if explicit is not None and (len(args) > 1 or name == "dropCollection"):
            collection_fact(self.ctx, self.detector, call, symbol, explicit, operation, how)
        elif model := self._model_of(list(reversed(args)), scope):
            self._entity_fact(call, symbol, "spring-data-mongodb", model, operation, how)

    def _redis_template(
        self, call: Node, name: str, receiver: Node, kind: str, key: StringValue | None,
        symbol: str, scope: _Scope,
    ) -> bool:  # fmt: skip
        """``redis.delete(key)`` and ``redis.opsForValue().get(key)``."""
        if receiver.type == self.call_type:
            ops = self.name(receiver)
            if not ops.startswith("opsFor"):
                return False
            inner = self._leaf(self.receiver(receiver))
            kind = scope.type_of(inner)[0]
        elif name.startswith("opsFor"):
            return kind in REDIS_TEMPLATES
        if kind not in REDIS_TEMPLATES:
            return False
        if operation := REDIS_OPERATIONS.get(name.lower()):
            key_fact(
                self.ctx, self.detector, call, symbol, key, operation, f"RedisTemplate {name}()"
            )
        return True


def detect(ctx: FileContext, root: Node) -> None:
    JavaDetector(ctx, root).run()
