"""JavaScript and TypeScript: drivers (pg, mysql2, better-sqlite3, postgres.js, mongodb,
ioredis, node-redis), Prisma client, TypeORM, Sequelize, Drizzle, Knex, Mongoose, Express /
Fastify / NestJS endpoints, BullMQ / Bull / node-cron / Agenda jobs, Knex / Sequelize /
TypeORM migrations."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from tree_sitter import Node

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.detectors.base import Export, FileContext
from dbchangelab_analysis.detectors.keys import key_pattern
from dbchangelab_analysis.libraries import NPM, drizzle_engine, npm_package
from dbchangelab_analysis.migrations.javascript import NO_UP, parse_javascript_migration
from dbchangelab_analysis.migrations.modules import Loader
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
from dbchangelab_analysis.parsing import DYNAMIC, StringValue, js_string, text, walk

DETECTOR = "javascript"
VERSION = "2"
MAX_DEPTH = 300

SQL_LIBS = (
    "pg", "postgres", "@neondatabase/serverless", "mysql", "mysql2", "better-sqlite3",
    "sqlite3", "knex", "sequelize", "typeorm", "@prisma/client", "drizzle-orm",
)  # fmt: skip
SQL_METHODS = {
    "query", "execute", "raw", "prepare", "exec", "$queryRawUnsafe", "$executeRawUnsafe",
    "unsafe", "run", "all", "get",
}  # fmt: skip
STRONG_SQL_METHODS = {
    "query",
    "execute",
    "raw",
    "prepare",
    "$queryRawUnsafe",
    "$executeRawUnsafe",
    "unsafe",
}
TAGGED_SQL = {"$queryRaw", "$executeRaw", "sql"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "all"}
NEST_METHODS = {"Get", "Post", "Put", "Patch", "Delete", "Head", "Options", "All"}
PRISMA_READ = {
    "findMany", "findUnique", "findFirst", "findUniqueOrThrow", "findFirstOrThrow", "count",
    "aggregate", "groupBy",
}  # fmt: skip
PRISMA_WRITE = {"create", "createMany", "createManyAndReturn", "update", "updateMany", "upsert"}
PRISMA_DELETE = {"delete", "deleteMany"}
MODEL_READ = {
    "find", "findOne", "findById", "findAll", "findByPk", "findAndCountAll", "count",
    "countDocuments", "aggregate", "distinct", "exists", "max", "min", "sum", "findOneBy",
    "findBy", "findAndCount", "findOneOrFail", "findOneByOrFail", "estimatedDocumentCount",
}  # fmt: skip
MODEL_WRITE = {
    "create", "bulkCreate", "update", "updateOne", "updateMany", "insertMany",
    "findOneAndUpdate", "findByIdAndUpdate", "upsert", "increment", "decrement", "replaceOne",
    "save", "insert", "bulkWrite", "findOrCreate",
}  # fmt: skip
MODEL_DELETE = {
    "destroy", "deleteOne", "deleteMany", "findOneAndDelete", "findByIdAndDelete", "remove",
    "truncate", "delete", "softDelete", "softRemove", "clear",
}  # fmt: skip
MONGO_READ = {
    "find", "findOne", "aggregate", "countDocuments", "estimatedDocumentCount", "distinct",
    "watch", "listIndexes",
}  # fmt: skip
MONGO_WRITE = {
    "insertOne", "insertMany", "updateOne", "updateMany", "replaceOne", "bulkWrite",
    "findOneAndUpdate", "findOneAndReplace",
}  # fmt: skip
MONGO_DELETE = {"deleteOne", "deleteMany", "findOneAndDelete"}
MONGO_DDL = {"createIndex", "createIndexes", "dropIndex", "dropIndexes", "drop", "rename"}
REDIS_READ = {
    "get", "mget", "exists", "hget", "hgetall", "hmget", "hkeys", "hvals", "hexists", "hlen",
    "lrange", "llen", "lindex", "smembers", "sismember", "scard", "zrange", "zrevrange",
    "zrangebyscore", "zscore", "zrank", "zcard", "ttl", "pttl", "type", "strlen", "xrange",
    "xread", "xlen", "pfcount", "getbit", "getrange",
}  # fmt: skip
REDIS_WRITE = {
    "set", "setex", "psetex", "setnx", "mset", "hset", "hmset", "hsetnx", "hincrby", "lpush",
    "rpush", "lset", "sadd", "zadd", "zincrby", "incr", "incrby", "decr", "decrby", "expire",
    "pexpire", "expireat", "persist", "getset", "append", "xadd", "pfadd", "setbit",
}  # fmt: skip
REDIS_DELETE = {
    "del", "unlink", "hdel", "srem", "zrem", "lpop", "rpop", "spop", "lrem", "ltrim", "getdel",
    "xdel", "xtrim", "zremrangebyscore",
}  # fmt: skip
KNEX_WRITE = {"insert", "update", "upsert", "increment", "decrement", "merge"}
KNEX_DELETE = {"del", "delete", "truncate"}
KNEX_DDL = {"createTable", "createTableIfNotExists", "alterTable", "table", "dropTable",
            "dropTableIfExists", "renameTable", "createView", "dropView"}  # fmt: skip
QUERY_INTERFACE_DDL = {
    "createTable", "dropTable", "addColumn", "removeColumn", "changeColumn", "renameColumn",
    "addIndex", "removeIndex", "addConstraint", "removeConstraint", "renameTable",
    "bulkInsert", "bulkDelete", "bulkUpdate",
}  # fmt: skip
CONSTRUCTORS = {
    # (package, exported name) -> (role, engine)
    ("pg", "Pool"): ("sql", "postgresql"), ("pg", "Client"): ("sql", "postgresql"),
    ("pg", "default.Pool"): ("sql", "postgresql"), ("pg", "default.Client"): ("sql", "postgresql"),
    ("@neondatabase/serverless", "Pool"): ("sql", "postgresql"),
    ("mysql2", "createPool"): ("sql", "mysql"), ("mysql2", "createConnection"): ("sql", "mysql"),
    ("mysql", "createPool"): ("sql", "mysql"), ("mysql", "createConnection"): ("sql", "mysql"),
    ("better-sqlite3", ""): ("sql", "sqlite"), ("sqlite3", "Database"): ("sql", "sqlite"),
    ("postgres", ""): ("sqltag", "postgresql"),
    ("knex", ""): ("knex", None), ("knex", "knex"): ("knex", None), ("knex", "Knex"): ("knex", None),
    ("sequelize", "Sequelize"): ("sequelize", None), ("typeorm", "DataSource"): ("typeorm", None),
    ("@prisma/client", "PrismaClient"): ("prisma", None),
    ("mongodb", "MongoClient"): ("mongo", "mongodb"),
    ("ioredis", ""): ("redis", "redis"), ("ioredis", "Redis"): ("redis", "redis"),
    ("ioredis", "default"): ("redis", "redis"), ("redis", "createClient"): ("redis", "redis"),
    ("express", ""): ("express", None), ("express", "Router"): ("express", None),
    ("express", "default"): ("express", None), ("fastify", ""): ("fastify", None),
    ("fastify", "default"): ("fastify", None), ("fastify", "fastify"): ("fastify", None),
    ("bullmq", "Queue"): ("queue", None), ("bull", ""): ("queue", None),
    ("drizzle-orm/node-postgres", "drizzle"): ("drizzle", "postgresql"),
    ("drizzle-orm/postgres-js", "drizzle"): ("drizzle", "postgresql"),
    ("drizzle-orm/mysql2", "drizzle"): ("drizzle", "mysql"),
    ("drizzle-orm/better-sqlite3", "drizzle"): ("drizzle", "sqlite"),
}  # fmt: skip
CONNECTION_ROLES = {"sql", "sqltag", "knex", "sequelize", "typeorm", "prisma", "mongo", "redis"}
DRIZZLE_TABLES = {"pgTable": "postgresql", "mysqlTable": "mysql", "sqliteTable": "sqlite"}
_MODEL_NAME = re.compile(r"^[A-Z][A-Za-z0-9_]*$")
_ENV = re.compile(r"process\.env\.([A-Z0-9_]+)|process\.env\[['\"]([A-Z0-9_]+)['\"]\]")


def _args(call: Node) -> list[Node]:
    args = call.child_by_field_name("arguments")
    if args is None or args.type != "arguments":
        return []
    return [a for a in args.named_children if a.type != "comment"]


def _object_pairs(node: Node | None) -> dict[str, Node]:
    out: dict[str, Node] = {}
    if node is None or node.type != "object":
        return out
    for child in node.named_children:
        if child.type == "pair":
            key = child.child_by_field_name("key")
            value = child.child_by_field_name("value")
            if key is None or value is None:
                continue
            name = js_string(key)
            out[name.value if name else text(key)] = value
        elif child.type == "shorthand_property_identifier":
            out[text(child)] = child
        elif child.type == "method_definition":
            out[text(child.child_by_field_name("name"))] = child
    return out


def _pluralise(name: str) -> str:
    lower = name.lower()
    if lower.endswith("y") and lower[-2:-1] not in "aeiou":
        return lower[:-1] + "ies"
    if lower.endswith(("s", "x", "z", "ch", "sh")):
        return lower + "es"
    return lower + "s"


def _is_function(node: Node | None) -> bool:
    return node is not None and node.type in (
        "arrow_function", "function_expression", "function", "generator_function",
    )  # fmt: skip


def _unwrap(node: Node | None) -> Node | None:
    while node is not None and node.type in (
        "await_expression", "parenthesized_expression", "as_expression", "non_null_expression",
        "satisfies_expression",
    ):  # fmt: skip
        node = node.named_children[0] if node.named_children else None
    return node


class JavaScriptDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.bindings: dict[str, tuple[str, str]] = {}  # local -> (package, export or "")
        self.constants: dict[str, StringValue] = {}
        self.roles: dict[str, tuple[str, str | None]] = {}  # var -> (role, engine)
        self.role_packages: dict[str, str] = {}  # var -> npm package that created it
        self.mongo_dbs: set[str] = set()
        self.collections: dict[str, str] = {}
        self.repo_vars: dict[str, str] = {}  # TypeORM repository var -> entity
        self.schemas: dict[str, list[str]] = {}  # mongoose schema var -> fields
        self.migration_tool: str | None = None
        self.queue_names: dict[str, tuple[str, str]] = {}  # queue var -> (queue name, package)

    # -- bindings ------------------------------------------------------------------------
    def binding(self, node: Node | None) -> tuple[str, str] | None:
        """(package, export path) of an identifier or member expression, if imported."""
        if node is None:
            return None
        node = _unwrap(node)
        if node is None:
            return None
        if node.type == "identifier":
            return self.bindings.get(text(node))
        if node.type == "member_expression":
            base = self.binding(node.child_by_field_name("object"))
            if base is None:
                return None
            prop = text(node.child_by_field_name("property"))
            return base[0], f"{base[1]}.{prop}" if base[1] else prop
        return None

    def role_of(self, node: Node | None) -> tuple[str, str | None] | None:
        node = _unwrap(node)
        if node is None:
            return None
        if node.type in ("identifier", "property_identifier"):
            return self.roles.get(text(node))
        if node.type == "member_expression":
            # this.pool / deps.redis
            return self.roles.get(text(node.child_by_field_name("property")))
        return None

    @staticmethod
    def leaf(node: Node | None) -> str:
        node = _unwrap(node)
        if node is None:
            return ""
        if node.type == "member_expression":
            return text(node.child_by_field_name("property"))
        return text(node) if node.type in ("identifier", "this") else ""

    # -- passes --------------------------------------------------------------------------
    def run(self) -> None:
        self._imports()
        self._apply_seeds()
        self._prepass()
        self._record_exports()
        self._detect_migration()
        self._visit(self.root, [], 0)

    def _apply_seeds(self) -> None:
        self.ctx.seed_packages()
        for local, export in self.ctx.seeds.items():
            if export.role == "mongo_client":
                self.roles[local] = ("mongo", "mongodb")
            elif export.role == "mongo_db":
                self.mongo_dbs.add(local)
            elif export.role == "mongo_collection" and export.value:
                self.collections[local] = export.value
            elif export.role == "job_queue" and export.value:
                self.queue_names[local] = (export.value, export.package)
            elif export.role in CONNECTION_ROLES or export.role == "drizzle":
                self.roles[local] = (export.role, export.engine)
                self.role_packages[local] = export.package

    def _record_exports(self) -> None:
        exports = self.ctx.exports
        for name, (role, engine) in self.roles.items():
            package = self.role_packages.get(name)
            if package is None:
                continue
            if role == "mongo":
                exports[name] = Export("mongo_client", package, "mongodb")
            elif role in CONNECTION_ROLES or role == "drizzle":
                exports[name] = Export(role, package, engine)
        for name in self.mongo_dbs:
            exports[name] = Export("mongo_db", "mongodb", "mongodb")
        for name, (queue, package) in self.queue_names.items():
            exports[name] = Export("job_queue", package, None, queue)
        for name, collection in self.collections.items():
            exports[name] = Export("mongo_collection", "mongodb", "mongodb", collection)

    def _bind(self, local: str, module: str, export: str, node: Node, seen: set[str]) -> None:
        self.bindings[local] = (module, export)
        if module.startswith(".") and local:
            self.ctx.local_imports[local] = (module, export or "default")
        package = npm_package(module)
        lib = NPM.get(package)
        if lib is None:
            return
        self.ctx.imports[local] = (package, lib)
        self.ctx.packages.add(package)
        if package not in seen:
            seen.add(package)
            self.ctx.dependencies.append(
                Dependency(
                    name=package, ecosystem="npm", category=lib.category, engine=lib.engine,
                    family=lib.family, source="import", location=self.ctx.location(node, None),
                )
            )  # fmt: skip

    def _imports(self) -> None:
        seen: set[str] = set()
        for node in walk(self.root):
            if node.type == "import_statement":
                source = node.child_by_field_name("source")
                module = js_string(source) if source is not None else None
                if module is None:
                    continue
                clause = next((c for c in node.named_children if c.type == "import_clause"), None)
                if clause is None:
                    self._bind("", module.value, "", node, seen)
                    continue
                for child in clause.named_children:
                    if child.type == "identifier":
                        self._bind(text(child), module.value, "", node, seen)
                    elif child.type == "namespace_import":
                        ident = next(
                            (c for c in child.named_children if c.type == "identifier"), None
                        )
                        if ident is not None:
                            self._bind(text(ident), module.value, "", node, seen)
                    elif child.type == "named_imports":
                        for spec in child.named_children:
                            if spec.type != "import_specifier":
                                continue
                            name = text(spec.child_by_field_name("name"))
                            alias = spec.child_by_field_name("alias")
                            self._bind(
                                text(alias) if alias else name, module.value, name, node, seen
                            )
            elif (
                node.type == "call_expression"
                and text(node.child_by_field_name("function")) == "require"
            ):
                args = _args(node)
                module = js_string(args[0]) if args else None
                if module is None:
                    continue
                parent = node.parent
                if parent is not None and parent.type == "member_expression":
                    # require('express').Router
                    holder = parent.parent
                    export = text(parent.child_by_field_name("property"))
                else:
                    holder = parent
                    export = ""
                if holder is not None and holder.type == "variable_declarator":
                    declared = holder.child_by_field_name("name")
                    if declared is not None and declared.type == "identifier":
                        self._bind(text(declared), module.value, export, node, seen)
                    elif declared is not None and declared.type == "object_pattern":
                        for prop in declared.named_children:
                            if prop.type == "shorthand_property_identifier_pattern":
                                self._bind(text(prop), module.value, text(prop), node, seen)
                            elif prop.type == "pair_pattern":
                                key = text(prop.child_by_field_name("key"))
                                value = prop.child_by_field_name("value")
                                self._bind(text(value), module.value, key, node, seen)
                else:
                    self._bind("", module.value, export, node, seen)

    def _prepass(self) -> None:
        reassigned: set[str] = set()
        for node in walk(self.root):
            if node.type == "variable_declarator":
                name_node = node.child_by_field_name("name")
                value = _unwrap(node.child_by_field_name("value"))
            elif node.type == "assignment_expression":
                name_node = node.child_by_field_name("left")
                value = _unwrap(node.child_by_field_name("right"))
            elif node.type in (
                "required_parameter",
                "optional_parameter",
                "public_field_definition",
            ):
                self._typeorm_injection(node)
                continue
            else:
                continue
            if name_node is None or value is None:
                continue
            name = self.leaf(name_node) if name_node.type != "identifier" else text(name_node)
            if not name:
                continue
            string = js_string(value)
            if string is not None:
                if name in self.constants and self.constants[name].value != string.value:
                    reassigned.add(name)
                self.constants[name] = string
                continue
            self._classify(name, value)
        for name in reassigned:
            self.constants.pop(name, None)

    def _constructor_role(self, value: Node) -> tuple[str, str | None] | None:
        if value.type not in ("new_expression", "call_expression"):
            return None
        callee = value.child_by_field_name(
            "constructor" if value.type == "new_expression" else "function"
        )
        bound = self.binding(callee)
        if bound is None:
            return None
        package, export = bound
        key = (package, export)
        if key in CONSTRUCTORS:
            return CONSTRUCTORS[key]
        key = (npm_package(package), export)
        if key in CONSTRUCTORS:
            return CONSTRUCTORS[key]
        if npm_package(package) == "drizzle-orm" and export == "drizzle":
            return "drizzle", drizzle_engine(package)
        return None

    def _classify(self, name: str, value: Node) -> None:
        role = self._constructor_role(value)
        if role is not None:
            self.roles[name] = role
            callee = value.child_by_field_name(
                "constructor" if value.type == "new_expression" else "function"
            )
            bound = self.binding(callee)
            if bound is not None:
                self.role_packages[name] = npm_package(bound[0])
            if role[0] == "queue" and bound is not None:
                args = _args(value)
                queue = js_string(args[0]) if args else None
                if queue is not None and not queue.dynamic:
                    self.queue_names[name] = (queue.value, npm_package(bound[0]))
            return
        if value.type == "call_expression":
            fn = value.child_by_field_name("function")
            if fn is not None and fn.type == "member_expression":
                obj = fn.child_by_field_name("object")
                prop = text(fn.child_by_field_name("property"))
                obj_role = self.role_of(obj)
                args = _args(value)
                if prop == "db" and obj_role and obj_role[0] == "mongo":
                    self.mongo_dbs.add(name)
                elif prop == "collection" and (
                    self.leaf(obj) in self.mongo_dbs
                    or self._mongoose_conn(obj)
                    or self._is_mongo_db_call(obj)
                ):
                    coll = js_string(args[0]) if args else None
                    if coll is not None and not coll.dynamic:
                        self.collections[name] = coll.value
                elif prop == "getRepository" and args and _MODEL_NAME.match(text(args[0])):
                    self.repo_vars[name] = text(args[0])
                elif prop == "Router" and (self.binding(obj) or ("", ""))[0] == "express":
                    self.roles[name] = ("express", None)
                elif prop in ("multi", "pipeline") and obj_role and obj_role[0] == "redis":
                    self.roles[name] = ("redis", "redis")
            elif fn is not None and text(fn) == "getRepository":
                args = _args(value)
                if args and _MODEL_NAME.match(text(args[0])):
                    self.repo_vars[name] = text(args[0])
        if value.type == "new_expression":
            ctor = value.child_by_field_name("constructor")
            bound = self.binding(ctor)
            if (
                bound
                and npm_package(bound[0]) == "mongoose"
                and bound[1] in ("Schema", "default.Schema", ".Schema", "Schema")
            ) or (text(ctor).endswith("Schema") and self.ctx.uses("mongoose")):
                args = _args(value)
                self.schemas[name] = list(_object_pairs(args[0] if args else None))

    def _is_mongo_db_call(self, node: Node | None) -> bool:
        """``client.db('name')`` on a MongoClient."""
        node = _unwrap(node)
        if node is None or node.type != "call_expression":
            return False
        fn = node.child_by_field_name("function")
        if fn is None or fn.type != "member_expression":
            return False
        role = self.role_of(fn.child_by_field_name("object"))
        return (
            text(fn.child_by_field_name("property")) == "db"
            and role is not None
            and role[0] == "mongo"
        )

    def _mongoose_conn(self, node: Node | None) -> bool:
        return self.ctx.uses("mongoose") and text(node).endswith(("connection", "connection.db"))

    def _typeorm_injection(self, node: Node) -> None:
        if not self.ctx.uses("typeorm", "@nestjs/common", "@nestjs/core"):
            return
        name_node = node.child_by_field_name("pattern") or node.child_by_field_name("name")
        annotation = text(node.child_by_field_name("type"))
        match = re.search(r"Repository<\s*([A-Z]\w*)\s*>", annotation)
        if name_node is not None and match:
            self.repo_vars[text(name_node)] = match.group(1)

    def _detect_migration(self) -> None:
        path = PurePosixPath(self.ctx.path)
        if not any(p in ("migrations", "migration") for p in path.parts[:-1]):
            return
        if path.name.endswith(".d.ts"):  # types only
            return
        source = self.ctx.source
        if b"MigrationInterface" in source or b"queryRunner" in source:
            tool = "typeorm"
        elif b"queryInterface" in source and (b"up" in source):
            tool = "sequelize"
        elif (
            re.search(rb"exports\.up|export\s+(async\s+)?function\s+up|\bup\s*[:=(]", source)
            and b"knex" in source
        ):
            tool = "knex"
        else:
            return
        self.migration_tool = tool
        version = re.match(r"^(\d+)", path.name)
        script = parse_javascript_migration(self.root, js_string, tool)
        self.ctx.migrations.append(
            MigrationFile(path=self.ctx.path, tool=tool, version=version.group(1) if version else None,
                          language=self.ctx.language, direction="up", operations=script.operations)
        )  # fmt: skip
        self.ctx.component(
            ComponentKind.MIGRATION, path.name, self.root, tool, None,
            version=version.group(1) if version else None,
        )  # fmt: skip

    # -- traversal -----------------------------------------------------------------------
    def _visit(self, node: Node, scope: list[str], depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        kind = node.type
        inner = scope
        if kind in ("function_declaration", "generator_function_declaration", "class_declaration",
                    "abstract_class_declaration", "method_definition"):  # fmt: skip
            name = text(node.child_by_field_name("name"))
            inner = [*scope, name] if name else scope
            if kind in ("class_declaration", "abstract_class_declaration"):
                if name:
                    self.ctx.classes.add(".".join(inner))
                self._class(node, inner)
            elif name:
                self.ctx.define(".".join(inner), node)
        elif kind == "variable_declarator" and _is_function(node.child_by_field_name("value")):
            inner = [*scope, text(node.child_by_field_name("name"))]
            self.ctx.define(".".join(inner), node)
        elif kind == "pair" and _is_function(node.child_by_field_name("value")):
            key = node.child_by_field_name("key")
            inner = [*scope, text(key)]
            self.ctx.define(".".join(inner), node)
        elif kind in ("call_expression", "new_expression"):
            self._call(node, ".".join(scope) or None)
        for child in node.children:
            self._visit(child, inner, depth + 1)

    # -- classes: TypeORM entities, NestJS controllers -----------------------------------
    @staticmethod
    def _decorators(node: Node) -> list[Node]:
        found = [c for c in node.children if c.type == "decorator"]
        sibling = node.prev_named_sibling
        while sibling is not None and sibling.type == "decorator":
            found.append(sibling)
            sibling = sibling.prev_named_sibling
        parent = node.parent
        if parent is not None and parent.type == "export_statement":
            found.extend(c for c in parent.children if c.type == "decorator")
        return found

    @staticmethod
    def _decorator_call(decorator: Node) -> tuple[str, list[Node]]:
        expr = decorator.named_children[0] if decorator.named_children else None
        if expr is None:
            return "", []
        if expr.type == "call_expression":
            return text(expr.child_by_field_name("function")).split(".")[-1], _args(expr)
        return text(expr).split(".")[-1], []

    def _class(self, node: Node, scope: list[str]) -> None:
        name = scope[-1]
        symbol = ".".join(scope)
        decorators = {
            n: args for n, args in (self._decorator_call(d) for d in self._decorators(node))
        }
        body = node.child_by_field_name("body")
        if "Entity" in decorators and self.ctx.uses("typeorm"):
            args = decorators["Entity"]
            table = None
            if args:
                value = js_string(args[0])
                if value is not None:
                    table = value.value
                else:
                    named = _object_pairs(args[0]).get("name")
                    named_value = js_string(named) if named is not None else None
                    table = named_value.value if named_value else None
            fields = self._typeorm_fields(body)
            if table:
                self._model(node, name, symbol, "typeorm", table, Certainty.EXACT,
                            "@Entity declares the table", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            else:
                table = re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()
                self._model(node, name, symbol, "typeorm", table, Certainty.INFERRED,
                            "TypeORM default naming strategy (class name in snake case)", fields,
                            Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
        if (
            "Controller" in decorators
            and self.ctx.uses("@nestjs/common", "@nestjs/core")
            and body is not None
        ):
            args = decorators["Controller"]
            prefix_value = js_string(args[0]) if args else None
            prefix = prefix_value.value if prefix_value else ""
            for member in body.named_children:
                if member.type != "method_definition":
                    continue
                for dec in self._decorators(member):
                    method, dargs = self._decorator_call(dec)
                    if method not in NEST_METHODS:
                        continue
                    sub = js_string(dargs[0]) if dargs else None
                    path = "/" + "/".join(
                        p.strip("/") for p in (prefix, sub.value if sub else "") if p.strip("/")
                    )
                    method_name = text(member.child_by_field_name("name"))
                    self.ctx.component(
                        ComponentKind.ENDPOINT, f"{method.upper()} {path}", member, "nestjs",
                        f"{symbol}.{method_name}", body=member.child_by_field_name("body"),
                        methods=[method.upper()], path=path, handler=f"{name}.{method_name}",
                    )  # fmt: skip

    def _typeorm_fields(self, body: Node | None) -> list[str]:
        fields: list[str] = []
        if body is None:
            return fields
        for member in body.named_children:
            if member.type not in ("public_field_definition", "property_signature"):
                continue
            for dec in self._decorators(member):
                name, args = self._decorator_call(dec)
                if not name.endswith("Column"):
                    continue
                column = text(member.child_by_field_name("name"))
                options = args[-1] if args else None
                explicit = _object_pairs(options).get("name") if options is not None else None
                explicit_value = js_string(explicit) if explicit is not None else None
                fields.append(explicit_value.value if explicit_value else column)
        return fields

    def _model(
        self, node: Node, name: str, symbol: str, framework: str, target_name: str,
        certainty: Certainty, reason: str, fields: list[str], family: Family, kind: TargetKind,
        engine: str | None = None,
    ) -> None:  # fmt: skip
        engine = engine or self.ctx.engine_for(family)
        comp = self.ctx.component(
            ComponentKind.ORM_MODEL, name, node, framework, symbol, certainty=certainty,
            target=target_name, target_kind=kind.value, fields=fields, family=family.value,
        )  # fmt: skip
        fact = self.ctx.fact(
            DETECTOR, node, symbol,
            Target(kind=kind, name=target_name, family=family, engine=engine, fields=fields),
            Operation.MAPS, certainty, f"{framework} model {name}: {reason}",
        )  # fmt: skip
        fact.component_id = comp.id

    # -- calls ---------------------------------------------------------------------------
    def _call(self, call: Node, symbol: str | None) -> None:
        if call.type == "new_expression":
            self._new(call, symbol)
            return
        fn = call.child_by_field_name("function")
        if fn is None:
            return
        self._call_site(call, fn, symbol)
        args_node = call.child_by_field_name("arguments")
        if args_node is not None and args_node.type == "template_string":
            self._tagged(call, fn, args_node, symbol)
            return
        args = _args(call)
        role = self._constructor_role(call)
        if role is not None and role[0] in CONNECTION_ROLES:
            self._connection(call, symbol, role, args)
        if fn.type == "identifier":
            self._identifier_call(call, text(fn), args, symbol)
            return
        if fn.type != "member_expression":
            return
        obj = _unwrap(fn.child_by_field_name("object"))
        method = text(fn.child_by_field_name("property"))
        obj_role = self.role_of(obj)
        if self._endpoint(call, obj, method, args, symbol, obj_role):
            return
        if self._job_call(call, obj, method, args, symbol, obj_role):
            return
        if self.migration_tool and self._migration_ddl(call, obj, method, args, symbol):
            return
        strong = method in STRONG_SQL_METHODS or (obj_role is not None and obj_role[0] == "sql")
        if method in SQL_METHODS and args and strong and self.ctx.uses(*SQL_LIBS):
            engine = obj_role[1] if obj_role else None
            if self._sql(call, args[0], symbol, f"string passed to {text(fn)[:60]}()", engine):
                return
        if self._prisma(call, obj, method, symbol):
            return
        if self._mongo(call, obj, method, args, symbol):
            return
        if self._redis(call, obj, method, args, symbol, obj_role):
            return
        if self._knex(call, obj, method, args, symbol, obj_role):
            return
        if self._drizzle(call, obj, method, args, symbol):
            return
        if method == "model" and self.ctx.uses("mongoose") and args:
            self._mongoose_model(call, args, symbol)
            return
        if method == "define" and obj_role and obj_role[0] == "sequelize" and args:
            self._sequelize_define(call, args, symbol)
            return
        if (
            method == "init"
            and self.ctx.uses("sequelize")
            and obj is not None
            and _MODEL_NAME.match(text(obj))
        ):
            self._sequelize_init(call, text(obj), args, symbol)
            return
        self._model_call(call, obj, method, symbol)

    def _call_site(self, call: Node, fn: Node, symbol: str | None) -> None:
        fn = _unwrap(fn) or fn
        if fn.type == "identifier":
            self.ctx.call_site("calls", ("name", text(fn)), symbol, call)
            return
        if fn.type != "member_expression":
            return
        obj = _unwrap(fn.child_by_field_name("object"))
        prop = text(fn.child_by_field_name("property"))
        if obj is None:
            return
        if obj.type == "this":
            if symbol and "." in symbol:
                self.ctx.call_site(
                    "calls", ("member", symbol.rsplit(".", 1)[0], prop), symbol, call
                )
            return
        if obj.type != "identifier":
            return
        owner = text(obj)
        if owner in self.queue_names and prop in ("add", "addBulk"):
            queue, package = self.queue_names[owner]
            self.ctx.call_site("enqueues", ("queue", queue, package), symbol, call)
        elif owner in self.ctx.local_imports:
            self.ctx.call_site("calls", ("module", owner, prop), symbol, call)

    def _identifier_call(self, call: Node, name: str, args: list[Node], symbol: str | None) -> None:
        bound = self.bindings.get(name)
        if bound and npm_package(bound[0]) == "mongoose" and bound[1] == "model" and args:
            self._mongoose_model(call, args, symbol)
            return
        if name in DRIZZLE_TABLES and bound and npm_package(bound[0]) == "drizzle-orm" and args:
            self._drizzle_table(call, name, args, symbol)
            return
        role = self.roles.get(name)
        if role is not None and role[0] == "knex" and args:
            self._knex(call, None, "", args, symbol, role, table_call=call)

    def _new(self, call: Node, symbol: str | None) -> None:
        ctor = call.child_by_field_name("constructor")
        bound = self.binding(ctor)
        args = _args(call)
        role = self._constructor_role(call)
        if role is not None and role[0] in CONNECTION_ROLES:
            self._connection(call, symbol, role, args)
        if bound is None:
            return
        package = npm_package(bound[0])
        if package == "bullmq" and bound[1] == "Worker" and args:
            queue = js_string(args[0])
            handler = args[1] if len(args) > 1 else None
            self.ctx.component(
                ComponentKind.JOB, queue.value if queue else text(args[0]), call, "bullmq", symbol,
                body=handler if _is_function(handler) else None,
                certainty=Certainty.EXACT if queue else Certainty.INFERRED,
                queue=queue.value if queue else None,
                handler=text(handler)[:80] if handler is not None and not _is_function(handler) else None,
            )  # fmt: skip

    def _tagged(self, call: Node, fn: Node, template: Node, symbol: str | None) -> None:
        tag = text(fn).split(".")[-1]
        role = self.role_of(fn)
        bound = self.binding(fn)
        is_sql_tag = (
            (fn.type == "member_expression" and tag in ("$queryRaw", "$executeRaw"))
            or (role is not None and role[0] == "sqltag")
            or (bound is not None and npm_package(bound[0]) in ("drizzle-orm", "postgres", "@vercel/postgres")
                and tag == "sql")
        )  # fmt: skip
        if not is_sql_tag:
            return
        value = js_string(template)
        if value is None:
            return
        value = StringValue(
            value.value.replace(DYNAMIC, "NULL"), False, parameterised=value.dynamic
        )
        engine = role[1] if role else None
        if sqlmod.looks_like_sql(value.value):
            self.ctx.sql_facts(
                DETECTOR, call, symbol, value, f"tagged SQL template {tag}``", engine
            )

    def _sql(self, call: Node, arg: Node, symbol: str | None, how: str, engine: str | None) -> bool:
        value = js_string(arg, self.constants)
        if value is None or not sqlmod.looks_like_sql(value.value.replace(DYNAMIC, "x")):
            return False
        if arg.type == "identifier":
            how += f" (via constant {text(arg)})"
        self.ctx.sql_facts(DETECTOR, call, symbol, value, how, engine)
        return True

    def _connection(
        self, call: Node, symbol: str | None, role: tuple[str, str | None], args: list[Node]
    ) -> None:
        engine = role[1]
        source = "expression"
        first = args[0] if args else None
        if first is not None:
            value = js_string(first, self.constants)
            if value is not None and not value.dynamic:
                if "://" in value.value:
                    scheme = value.value.split("://", 1)[0]
                    engine = engine or {"postgres": "postgresql", "postgresql": "postgresql",
                                        "mysql": "mysql", "mongodb": "mongodb", "redis": "redis"}.get(scheme)  # fmt: skip
                source = "literal (value not stored)"
            else:
                match = _ENV.search(text(first))
                if match:
                    source = f"env:{match.group(1) or match.group(2)}"
        if role[0] == "prisma":
            engine = engine or None
        self.ctx.component(
            ComponentKind.CONNECTION, f"{engine or role[0]} client", call, role[0], symbol,
            certainty=Certainty.EXACT if engine else Certainty.INFERRED, engine=engine,
            config_source=source,
        )  # fmt: skip

    # -- endpoints and jobs --------------------------------------------------------------
    def _endpoint(self, call: Node, obj: Node | None, method: str, args: list[Node],
                  symbol: str | None, obj_role: tuple[str, str | None] | None) -> bool:  # fmt: skip
        if method not in HTTP_METHODS and method != "route":
            return False
        framework = obj_role[0] if obj_role and obj_role[0] in ("express", "fastify") else None
        certainty = Certainty.EXACT
        path_value: StringValue | None = None
        if obj is not None and obj.type == "call_expression" and method in HTTP_METHODS:
            # app.route('/x').get(handler).delete(other): descend to the route() call
            inner_fn = obj.child_by_field_name("function")
            while (
                inner_fn is not None
                and inner_fn.type == "member_expression"
                and text(inner_fn.child_by_field_name("property")) in HTTP_METHODS
            ):
                inner_obj = _unwrap(inner_fn.child_by_field_name("object"))
                if inner_obj is None or inner_obj.type != "call_expression":
                    break
                obj = inner_obj
                inner_fn = obj.child_by_field_name("function")
            if (
                inner_fn is not None
                and inner_fn.type == "member_expression"
                and text(inner_fn.child_by_field_name("property")) == "route"
            ):
                inner_role = self.role_of(inner_fn.child_by_field_name("object"))
                framework = (
                    inner_role[0]
                    if inner_role
                    else ("express" if self.ctx.uses("express") else None)
                )
                inner_args = _args(obj)
                path_value = js_string(inner_args[0], self.constants) if inner_args else None
        if framework is None:
            leaf = self.leaf(obj)
            if self.ctx.uses("express") and leaf in ("app", "router", "api", "server"):
                framework, certainty = "express", Certainty.INFERRED
            elif self.ctx.uses("fastify") and leaf in ("fastify", "app", "server", "instance"):
                framework, certainty = "fastify", Certainty.INFERRED
            else:
                return False
        if method == "route" and framework == "fastify" and args and args[0].type == "object":
            pairs = _object_pairs(args[0])
            url = js_string(pairs["url"]) if "url" in pairs else None
            if url is None:
                return False
            methods_node = pairs.get("method")
            methods = []
            if methods_node is not None:
                if methods_node.type == "array":
                    methods = [
                        v.value.upper()
                        for v in (js_string(c) for c in methods_node.named_children)
                        if v
                    ]
                else:
                    single = js_string(methods_node)
                    methods = [single.value.upper()] if single else []
            handler = pairs.get("handler")
            self._endpoint_component(
                call, framework, methods or ["ANY"], url.value, handler, symbol, certainty
            )
            return True
        if method == "route":
            return False
        if path_value is None:
            if not args:
                return False
            path_value = js_string(args[0], self.constants)
            if path_value is None or (
                not path_value.value.startswith("/") and path_value.value != "*"
            ):
                return False
        handler = args[-1] if args else None
        self._endpoint_component(call, framework, ["ANY" if method == "all" else method.upper()],
                                 path_value.value, handler, symbol, certainty)  # fmt: skip
        return True

    def _endpoint_component(self, call: Node, framework: str, methods: list[str], path: str,
                            handler: Node | None, symbol: str | None, certainty: Certainty) -> None:  # fmt: skip
        is_fn = _is_function(handler)
        if DYNAMIC in path:
            path = path.replace(DYNAMIC, "{?}")
            certainty = Certainty.INFERRED
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{' '.join(methods)} {path}", call, framework, symbol,
            body=handler if is_fn else None, certainty=certainty, methods=methods, path=path,
            handler=None if is_fn or handler is None else text(handler)[:80],
        )  # fmt: skip

    def _job_call(self, call: Node, obj: Node | None, method: str, args: list[Node],
                  symbol: str | None, obj_role: tuple[str, str | None] | None) -> bool:  # fmt: skip
        bound = self.binding(obj)
        if method == "schedule" and bound and npm_package(bound[0]) == "node-cron" and args:
            expr = js_string(args[0])
            handler = args[1] if len(args) > 1 else None
            self.ctx.component(
                ComponentKind.JOB, f"cron {expr.value if expr else text(args[0])}", call, "node-cron",
                symbol, body=handler if _is_function(handler) else None,
                schedule=expr.value if expr else None,
            )  # fmt: skip
            return True
        if method == "process" and obj_role and obj_role[0] == "queue":
            handler = args[-1] if args else None
            name = js_string(args[0]) if len(args) > 1 else None
            self.ctx.component(
                ComponentKind.JOB, name.value if name else self.leaf(obj), call, "bull", symbol,
                body=handler if _is_function(handler) else None,
                queue=self.queue_names.get(self.leaf(obj), (self.leaf(obj), ""))[0],
            )  # fmt: skip
            return True
        if (
            method == "define"
            and self.ctx.uses("agenda")
            and "agenda" in self.leaf(obj).lower()
            and args
        ):
            name = js_string(args[0])
            handler = args[-1]
            self.ctx.component(
                ComponentKind.JOB, name.value if name else text(args[0]), call, "agenda", symbol,
                body=handler if _is_function(handler) else None,
            )  # fmt: skip
            return True
        return False

    # -- data access ---------------------------------------------------------------------
    def _prisma(self, call: Node, obj: Node | None, method: str, symbol: str | None) -> bool:
        if (
            obj is None
            or obj.type != "member_expression"
            or not self.ctx.uses("@prisma/client", "prisma")
        ):
            return False
        client = obj.child_by_field_name("object")
        model = text(obj.child_by_field_name("property"))
        role = self.role_of(client)
        if not ((role and role[0] == "prisma") or self.leaf(client) in ("prisma", "db", "tx")):
            return False
        if method in PRISMA_READ:
            op = Operation.READ
        elif method in PRISMA_WRITE:
            op = Operation.WRITE
        elif method in PRISMA_DELETE:
            op = Operation.DELETE
        else:
            return False
        fields, relations = self._prisma_fields(call)
        self.ctx.model_fact(
            DETECTOR, call, symbol, "prisma", model, op, f"Prisma client {model}.{method}()",
            Family.UNKNOWN, True, fields, relations,
        )  # fmt: skip
        return True

    @staticmethod
    def _prisma_fields(call: Node) -> tuple[list[str], list[str]]:
        """Field names used in where/data/select, and names that may be relations (nested
        objects or ``include``); both are checked against the schema after the scan."""
        args = _args(call)
        pairs = _object_pairs(args[0] if args else None)
        fields: list[str] = []
        relations: list[str] = []
        for key in ("where", "data", "select", "include"):
            for name, value in _object_pairs(pairs.get(key)).items():
                if name in ("AND", "OR", "NOT"):
                    continue
                fields.append(name)
                inner = _unwrap(value)
                if key == "include" or (inner is not None and inner.type == "object"):
                    relations.append(name)
        return list(dict.fromkeys(fields)), list(dict.fromkeys(relations))

    def _mongo(
        self, call: Node, obj: Node | None, method: str, args: list[Node], symbol: str | None
    ) -> bool:
        if not self.ctx.uses("mongodb", "mongoose"):
            return False
        if method in MONGO_READ:
            op = Operation.READ
        elif method in MONGO_WRITE:
            op = Operation.WRITE
        elif method in MONGO_DELETE:
            op = Operation.DELETE
        elif method in MONGO_DDL:
            op = Operation.DDL
        else:
            return False
        collection = None
        if obj is not None and obj.type == "call_expression":
            inner = obj.child_by_field_name("function")
            if (
                inner is not None
                and inner.type == "member_expression"
                and text(inner.child_by_field_name("property")) == "collection"
            ):
                base = inner.child_by_field_name("object")
                if (
                    self.leaf(base) in self.mongo_dbs
                    or self._mongoose_conn(base)
                    or (
                        base is not None
                        and base.type == "call_expression"
                        and text(base.child_by_field_name("function")).endswith(".db")
                    )
                ):
                    value = js_string(_args(obj)[0]) if _args(obj) else None
                    collection = value.value if value and not value.dynamic else None
        elif obj is not None:
            collection = self.collections.get(self.leaf(obj))
        if collection is None:
            return False
        fields = [k for k in _object_pairs(args[0] if args else None) if not k.startswith("$")]
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.COLLECTION, name=collection, family=Family.DOCUMENT, engine="mongodb", fields=fields),
            op, Certainty.EXACT, f"MongoDB driver {method}() on collection '{collection}'",
        )  # fmt: skip
        return True

    def _redis(self, call: Node, obj: Node | None, method: str, args: list[Node],
               symbol: str | None, obj_role: tuple[str, str | None] | None) -> bool:  # fmt: skip
        if not self.ctx.uses("ioredis", "redis") or not args:
            return False
        name = method.lower()
        if name in REDIS_READ:
            op = Operation.READ
        elif name in REDIS_WRITE:
            op = Operation.WRITE
        elif name in REDIS_DELETE:
            op = Operation.DELETE
        else:
            return False
        receiver = self.leaf(obj)
        if obj_role and obj_role[0] == "redis":
            client_certainty = Certainty.EXACT
        elif "redis" in receiver.lower() or receiver == "cache":
            client_certainty = Certainty.INFERRED
        else:
            return False
        value = js_string(args[0], self.constants)
        if value is None:
            self.ctx.fact(
                DETECTOR, call, symbol,
                Target(kind=TargetKind.KEY_PATTERN, name="(dynamic key)", family=Family.KEY_VALUE, engine="redis"),
                op, Certainty.UNCERTAIN, f"redis {method}() with a key computed at runtime",
            )  # fmt: skip
            return True
        pattern, generalised = key_pattern(value.value)
        certainty = client_certainty
        reason = f"redis {method}() on key '{value.value.replace(DYNAMIC, '${…}')}'"
        if value.dynamic or generalised:
            certainty = Certainty.INFERRED
            reason += f", generalised to the pattern '{pattern}'"
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.KEY_PATTERN, name=pattern, family=Family.KEY_VALUE, engine="redis"),
            op, certainty, reason,
        )  # fmt: skip
        return True

    def _knex(self, call: Node, obj: Node | None, method: str, args: list[Node], symbol: str | None,
              obj_role: tuple[str, str | None] | None, table_call: Node | None = None) -> bool:  # fmt: skip
        """``knex('orders').where(...).update(...)`` and ``knex.from('orders')``."""
        if table_call is None and not (
            obj_role and obj_role[0] == "knex" and method in ("from", "into", "table") and args
        ):
            return False
        # Use only the outermost call of the chain.
        top = call
        methods: list[str] = []
        while (
            top.parent is not None
            and top.parent.type == "member_expression"
            and top.parent.parent is not None
            and top.parent.parent.type == "call_expression"
        ):
            methods.append(text(top.parent.child_by_field_name("property")))
            top = top.parent.parent
        table = js_string(args[0]) if args else None
        if table is None or table.dynamic:
            return False
        op = Operation.READ
        if any(m in KNEX_DELETE for m in methods):
            op = Operation.DELETE
        elif any(m in KNEX_WRITE for m in methods) or method == "into":
            op = Operation.WRITE
        self.ctx.fact(
            DETECTOR, top, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL,
                   engine=obj_role[1] if obj_role else None),
            op, Certainty.EXACT, f"Knex query builder on '{table.value}'"
            + (f" ({', '.join(reversed(methods))})" if methods else ""),
        )  # fmt: skip
        return True

    def _drizzle(
        self, call: Node, obj: Node | None, method: str, args: list[Node], symbol: str | None
    ) -> bool:
        if not self.ctx.uses("drizzle-orm") or not args:
            return False
        ops = {"from": Operation.READ, "innerJoin": Operation.READ, "leftJoin": Operation.READ,
               "rightJoin": Operation.READ, "fullJoin": Operation.READ, "insert": Operation.WRITE,
               "update": Operation.WRITE, "delete": Operation.DELETE}  # fmt: skip
        if method not in ops or args[0].type != "identifier":
            return False
        self.ctx.model_fact(
            DETECTOR, call, symbol, "drizzle", text(args[0]), ops[method],
            f"Drizzle {method}({text(args[0])})", Family.RELATIONAL, False,
        )  # fmt: skip
        return True

    def _model_call(self, call: Node, obj: Node | None, method: str, symbol: str | None) -> None:
        """``Order.findAll()`` (Sequelize/Mongoose) or ``repo.find()`` (TypeORM)."""
        if obj is None:
            return
        if method in MODEL_READ:
            op = Operation.READ
        elif method in MODEL_WRITE:
            op = Operation.WRITE
        elif method in MODEL_DELETE:
            op = Operation.DELETE
        else:
            return
        leaf = self.leaf(obj)
        if leaf in self.repo_vars:
            self.ctx.model_fact(
                DETECTOR, call, symbol, "typeorm", self.repo_vars[leaf], op,
                f"TypeORM repository {method}() for {self.repo_vars[leaf]}", Family.RELATIONAL, True,
            )  # fmt: skip
            return
        if obj.type == "call_expression":
            inner = obj.child_by_field_name("function")
            if inner is not None and text(inner).split(".")[-1] == "getRepository":
                entity = _args(obj)
                if entity and _MODEL_NAME.match(text(entity[0])):
                    self.ctx.model_fact(
                        DETECTOR, call, symbol, "typeorm", text(entity[0]), op,
                        f"TypeORM getRepository({text(entity[0])}).{method}()", Family.RELATIONAL, True,
                    )  # fmt: skip
            return
        if (
            obj.type == "identifier"
            and _MODEL_NAME.match(leaf)
            and self.ctx.uses("sequelize", "mongoose", "typeorm")
        ):
            framework = "mongoose" if self.ctx.uses("mongoose") else "sequelize"
            if self.ctx.uses("typeorm") and not self.ctx.uses("sequelize", "mongoose"):
                framework = "typeorm"
            args = _args(call)
            fields = [k for k in _object_pairs(args[0] if args else None) if not k.startswith("$")]
            if self.ctx.uses("sequelize"):
                fields = (
                    list(_object_pairs(_object_pairs(args[0] if args else None).get("where")))
                    or fields
                )
            self.ctx.model_fact(
                DETECTOR, call, symbol, framework, leaf, op, f"{leaf}.{method}()",
                Family.UNKNOWN, False, [f for f in fields if f not in ("where", "attributes", "include", "order", "limit")],
            )  # fmt: skip

    # -- model definitions ---------------------------------------------------------------
    def _declared_name(self, call: Node) -> str | None:
        parent = call.parent
        while parent is not None and parent.type in (
            "await_expression",
            "parenthesized_expression",
            "as_expression",
        ):
            parent = parent.parent
        if parent is not None and parent.type == "variable_declarator":
            return text(parent.child_by_field_name("name"))
        return None

    def _mongoose_model(self, call: Node, args: list[Node], symbol: str | None) -> None:
        model = js_string(args[0])
        if model is None or model.dynamic:
            return
        schema_fields = self.schemas.get(text(args[1]), []) if len(args) > 1 else []
        if len(args) > 1 and args[1].type == "new_expression":
            inner = _args(args[1])
            schema_fields = list(_object_pairs(inner[0] if inner else None))
        explicit = js_string(args[2]) if len(args) > 2 else None
        declared = self._declared_name(call)
        for name in dict.fromkeys(n for n in (model.value, declared) if n):
            if explicit is not None and not explicit.dynamic:
                self._model(call, name, symbol or name, "mongoose", explicit.value, Certainty.EXACT,
                            "collection name passed to model()", schema_fields, Family.DOCUMENT,
                            TargetKind.COLLECTION, "mongodb")  # fmt: skip
            else:
                self._model(call, name, symbol or name, "mongoose", _pluralise(model.value), Certainty.INFERRED,
                            "Mongoose default collection name (lower case, pluralised)", schema_fields,
                            Family.DOCUMENT, TargetKind.COLLECTION, "mongodb")  # fmt: skip
            if declared is None or declared == model.value:
                break

    def _sequelize_define(self, call: Node, args: list[Node], symbol: str | None) -> None:
        model = js_string(args[0])
        if model is None:
            return
        fields = list(_object_pairs(args[1] if len(args) > 1 else None))
        options = _object_pairs(args[2] if len(args) > 2 else None)
        declared = self._declared_name(call)
        self._sequelize_model(call, model.value, declared, fields, options, symbol)

    def _sequelize_init(self, call: Node, name: str, args: list[Node], symbol: str | None) -> None:
        fields = list(_object_pairs(args[0] if args else None))
        options = _object_pairs(args[1] if len(args) > 1 else None)
        self._sequelize_model(call, name, None, fields, options, symbol)

    def _sequelize_model(self, call: Node, model: str, declared: str | None, fields: list[str],
                         options: dict[str, Node], symbol: str | None) -> None:  # fmt: skip
        table_node = options.get("tableName")
        table = js_string(table_node) if table_node is not None else None
        frozen = (
            text(options.get("freezeTableName")) == "true"
            if "freezeTableName" in options
            else False
        )
        for name in dict.fromkeys(n for n in (model, declared) if n):
            if table is not None and not table.dynamic:
                self._model(call, name, symbol or name, "sequelize", table.value, Certainty.EXACT,
                            "tableName option declares the table", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            elif frozen:
                self._model(call, name, symbol or name, "sequelize", model, Certainty.INFERRED,
                            "freezeTableName: table name equals the model name", fields,
                            Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            else:
                plural = model + ("es" if model.endswith(("s", "x", "ch", "sh")) else "s")
                self._model(call, name, symbol or name, "sequelize", plural, Certainty.INFERRED,
                            "Sequelize default table name (pluralised model name)", fields,
                            Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            if declared is None or declared == model:
                break

    def _drizzle_table(
        self, call: Node, fn_name: str, args: list[Node], symbol: str | None
    ) -> None:
        table = js_string(args[0])
        declared = self._declared_name(call)
        if table is None or table.dynamic or declared is None:
            return
        fields: list[str] = []
        for key, value in _object_pairs(args[1] if len(args) > 1 else None).items():
            column = key
            inner: Node | None = value
            while inner is not None and inner.type == "call_expression":
                fn = inner.child_by_field_name("function")
                if fn is not None and fn.type == "identifier":
                    col_args = _args(inner)
                    explicit = js_string(col_args[0]) if col_args else None
                    if explicit is not None:
                        column = explicit.value
                    break
                inner = (
                    fn.child_by_field_name("object")
                    if fn is not None and fn.type == "member_expression"
                    else None
                )
            fields.append(column)
        self._model(call, declared, symbol or declared, "drizzle", table.value, Certainty.EXACT,
                    f"{fn_name}() declares the table", fields, Family.RELATIONAL, TargetKind.TABLE,
                    DRIZZLE_TABLES[fn_name])  # fmt: skip

    def _migration_ddl(
        self, call: Node, obj: Node | None, method: str, args: list[Node], symbol: str | None
    ) -> bool:
        if (
            self.migration_tool == "knex" and method in KNEX_DDL and text(obj).endswith("schema")
        ) or (
            self.migration_tool == "sequelize"
            and method in QUERY_INTERFACE_DDL
            and "queryInterface" in text(obj)
        ):
            table = js_string(args[0]) if args else None
        else:
            return False
        if table is None or table.dynamic:
            return False
        fields = []
        if (
            method in ("addColumn", "removeColumn", "changeColumn", "renameColumn")
            and len(args) > 1
        ):
            col = js_string(args[1])
            fields = [col.value] if col else []
        op = Operation.WRITE if method.startswith("bulk") else Operation.DDL
        if method == "bulkDelete":
            op = Operation.DELETE
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL, fields=fields),
            op, Certainty.EXACT, f"{self.migration_tool} migration {method}()",
        )  # fmt: skip
        return True


def detect(ctx: FileContext, root: Node) -> None:
    JavaScriptDetector(ctx, root).run()


def follow_migration_imports(ctx: FileContext, root: Node, load: Loader) -> None:
    """Read the file's migrations again, now that the other files are at hand."""
    for migration in ctx.migrations:
        if migration.tool in ("knex", "sequelize", "typeorm"):
            script = parse_javascript_migration(root, js_string, migration.tool, ctx.path, load)
            migration.operations = script.operations


def drop_helper_migrations(ctx: FileContext) -> None:
    """A file other files import that has no ``up`` is a helper, not a migration."""
    helpers = [
        m for m in ctx.migrations
        if m.tool in ("knex", "sequelize", "typeorm")
        and [o.note for o in m.operations or []] == [NO_UP]
    ]  # fmt: skip
    for migration in helpers:
        ctx.migrations.remove(migration)
    if helpers:
        ctx.components = [c for c in ctx.components if c.kind is not ComponentKind.MIGRATION]
