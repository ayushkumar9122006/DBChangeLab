"""Python: drivers, SQLAlchemy / SQLModel / Django / MongoEngine models, raw SQL, pymongo,
redis-py, FastAPI / Flask / Django endpoints, Celery / RQ / Dramatiq jobs, Alembic and Django
migrations."""

from __future__ import annotations

import re
from pathlib import PurePosixPath

from tree_sitter import Node

from dbchangelab_analysis import sql as sqlmod
from dbchangelab_analysis.detectors.base import Export, FileContext
from dbchangelab_analysis.detectors.keys import key_pattern
from dbchangelab_analysis.libraries import PY_IMPORTS, PYPI
from dbchangelab_analysis.migrations.python import parse_python_migration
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
from dbchangelab_analysis.parsing import DYNAMIC, StringValue, py_string, text, walk

DETECTOR = "python"
VERSION = "1"
MAX_DEPTH = 300

SQL_METHODS = {
    "execute", "executemany", "executescript", "exec_driver_sql", "fetch", "fetchrow",
    "fetchval", "execute_many", "read_sql", "read_sql_query", "raw",
}  # fmt: skip
SQL_FUNCTIONS = {"sqlalchemy.text", "sqlalchemy.sql.text", "sqlalchemy.sql.expression.text"}
HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}
WEB_DECORATORS = HTTP_METHODS | {"route", "api_route", "websocket"}
WEB_FACTORIES = {
    "fastapi.FastAPI": "fastapi", "fastapi.APIRouter": "fastapi", "flask.Flask": "flask",
    "flask.Blueprint": "flask", "starlette.applications.Starlette": "starlette",
}  # fmt: skip
CONNECT = {
    "psycopg.connect": "postgresql", "psycopg.AsyncConnection.connect": "postgresql",
    "psycopg.Connection.connect": "postgresql", "psycopg_pool.ConnectionPool": "postgresql",
    "psycopg2.connect": "postgresql", "psycopg2.pool.SimpleConnectionPool": "postgresql",
    "asyncpg.connect": "postgresql", "asyncpg.create_pool": "postgresql",
    "pymysql.connect": "mysql", "MySQLdb.connect": "mysql", "mysql.connector.connect": "mysql",
    "aiomysql.connect": "mysql", "aiomysql.create_pool": "mysql",
    "sqlite3.connect": "sqlite", "aiosqlite.connect": "sqlite",
    "sqlalchemy.create_engine": "", "sqlalchemy.ext.asyncio.create_async_engine": "",
    "pymongo.MongoClient": "mongodb", "motor.motor_asyncio.AsyncIOMotorClient": "mongodb",
    "redis.Redis": "redis", "redis.StrictRedis": "redis", "redis.from_url": "redis",
    "redis.Redis.from_url": "redis", "redis.asyncio.Redis": "redis",
    "redis.asyncio.from_url": "redis", "redis.asyncio.Redis.from_url": "redis",
    "aioredis.from_url": "redis",
}  # fmt: skip
MONGO_READ = {
    "find", "find_one", "aggregate", "count_documents", "estimated_document_count",
    "distinct", "watch", "find_raw_batches", "list_indexes",
}  # fmt: skip
MONGO_WRITE = {
    "insert_one", "insert_many", "update_one", "update_many", "replace_one", "bulk_write",
    "find_one_and_update", "find_one_and_replace",
}  # fmt: skip
MONGO_DELETE = {"delete_one", "delete_many", "find_one_and_delete"}
MONGO_DDL = {"create_index", "create_indexes", "drop_index", "drop_indexes", "drop", "rename"}
REDIS_READ = {
    "get", "mget", "exists", "hget", "hgetall", "hmget", "hkeys", "hvals", "hexists", "hlen",
    "lrange", "llen", "lindex", "smembers", "sismember", "scard", "srandmember", "zrange",
    "zrevrange", "zrangebyscore", "zrevrangebyscore", "zscore", "zrank", "zcard", "ttl",
    "pttl", "type", "strlen", "getrange", "xrange", "xread", "xlen", "pfcount", "getbit",
    "json.get",
}  # fmt: skip
REDIS_WRITE = {
    "set", "setex", "psetex", "setnx", "mset", "msetnx", "hset", "hmset", "hsetnx",
    "hincrby", "lpush", "rpush", "lset", "linsert", "sadd", "smove", "zadd", "zincrby",
    "incr", "incrby", "incrbyfloat", "decr", "decrby", "expire", "pexpire", "expireat",
    "persist", "getset", "append", "setrange", "xadd", "pfadd", "setbit", "rename",
    "lpushx", "rpushx", "rpoplpush", "lmove", "json.set",
}  # fmt: skip
REDIS_DELETE = {
    "delete", "unlink", "hdel", "srem", "zrem", "lpop", "rpop", "spop", "lrem", "ltrim",
    "zremrangebyscore", "zremrangebyrank", "getdel", "xdel", "xtrim", "blpop", "brpop",
}  # fmt: skip
DJANGO_READ = {
    "all", "filter", "get", "exclude", "first", "last", "count", "exists", "values",
    "values_list", "aggregate", "annotate", "order_by", "select_related",
    "prefetch_related", "in_bulk", "iterator", "only", "defer", "distinct", "latest",
    "earliest", "get_queryset", "none", "using",
}  # fmt: skip
DJANGO_WRITE = {
    "create", "get_or_create", "update_or_create", "bulk_create", "bulk_update", "update",
}  # fmt: skip
SA_OPERATIONS = {
    "select": Operation.READ, "query": Operation.READ, "get": Operation.READ,
    "insert": Operation.WRITE, "update": Operation.WRITE, "delete": Operation.DELETE,
    "merge": Operation.WRITE,
}  # fmt: skip
ALEMBIC_DDL = {
    "create_table", "drop_table", "add_column", "drop_column", "alter_column", "rename_table",
    "create_index", "drop_index", "create_foreign_key", "create_unique_constraint",
    "create_check_constraint", "drop_constraint", "create_primary_key", "bulk_insert",
}  # fmt: skip
DJANGO_MIGRATION_OPS = {
    "CreateModel": "name", "DeleteModel": "name", "AddField": "model_name",
    "RemoveField": "model_name", "AlterField": "model_name", "RenameField": "model_name",
    "AddIndex": "model_name", "RemoveIndex": "model_name", "AlterModelTable": "name",
    "AddConstraint": "model_name", "RemoveConstraint": "model_name", "RenameModel": "old_name",
}  # fmt: skip
_MODEL_NAME = re.compile(r"^[A-Z][A-Za-z0-9_]*$")


def _snake(name: str) -> str:
    return re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower()


def _call_args(call: Node) -> tuple[list[Node], dict[str, Node]]:
    args = call.child_by_field_name("arguments")
    positional: list[Node] = []
    keywords: dict[str, Node] = {}
    if args is None or args.type != "argument_list":
        return positional, keywords
    for child in args.named_children:
        if child.type == "keyword_argument":
            name = child.child_by_field_name("name")
            value = child.child_by_field_name("value")
            if name is not None and value is not None:
                keywords[text(name)] = value
        elif child.type not in ("comment", "list_splat", "dictionary_splat"):
            positional.append(child)
    return positional, keywords


def _strings(node: Node | None) -> list[str]:
    if node is None:
        return []
    if node.type in ("list", "tuple", "set"):
        out = []
        for child in node.named_children:
            value = py_string(child)
            if value is not None and not value.dynamic:
                out.append(value.value)
        return out
    value = py_string(node)
    return [value.value] if value is not None and not value.dynamic else []


class PythonDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.alias: dict[str, str] = {}  # local name -> qualified module path
        self.constants: dict[str, StringValue] = {}
        self.web_apps: dict[str, tuple[str, str]] = {}  # var -> (framework, prefix)
        self.celery_apps: set[str] = set()
        self.redis_vars: set[str] = set()
        self.mongo_clients: set[str] = set()
        self.mongo_dbs: set[str] = set()
        self.collections: dict[str, str] = {}
        self.rq_queues: set[str] = set()
        self.django_models: set[str] = set()  # model classes in this file, abstract included
        self.migration_tool: str | None = None

    # -- names ---------------------------------------------------------------------------
    def qualified(self, node: Node | None) -> str:
        """Dotted callee name with the first segment resolved through imports."""
        if node is None:
            return ""
        raw = text(node)
        if node.type not in ("identifier", "attribute") or "(" in raw:
            return raw
        head, _, rest = raw.partition(".")
        base = self.alias.get(head, head)
        return f"{base}.{rest}" if rest else base

    @staticmethod
    def leaf(node: Node | None) -> str:
        """Last name of a receiver: 'self.redis' -> 'redis', 'r' -> 'r'."""
        if node is None:
            return ""
        if node.type == "attribute":
            return text(node.child_by_field_name("attribute"))
        return text(node) if node.type == "identifier" else ""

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
            if export.role == "redis":
                self.redis_vars.add(local)
            elif export.role == "mongo_client":
                self.mongo_clients.add(local)
            elif export.role == "mongo_db":
                self.mongo_dbs.add(local)
            elif export.role == "mongo_collection" and export.value:
                self.collections[local] = export.value

    def _record_exports(self) -> None:
        exports = self.ctx.exports
        for name in self.redis_vars:
            exports[name] = Export("redis", "redis", "redis")
        for name in self.mongo_clients:
            exports[name] = Export("mongo_client", "pymongo", "mongodb")
        for name in self.mongo_dbs:
            exports[name] = Export("mongo_db", "pymongo", "mongodb")
        for name, collection in self.collections.items():
            exports[name] = Export("mongo_collection", "pymongo", "mongodb", collection)

    def _imports(self) -> None:
        seen: set[str] = set()
        for node in walk(self.root):
            if node.type == "import_statement":
                for child in node.named_children:
                    if child.type == "dotted_name":
                        name = text(child)
                        self.alias[name.split(".")[0]] = name.split(".")[0]
                        self._uses(name, child, seen)
                    elif child.type == "aliased_import":
                        name = text(child.child_by_field_name("name"))
                        alias = text(child.child_by_field_name("alias"))
                        self.alias[alias] = name
                        self._uses(name, child, seen)
            elif node.type == "import_from_statement":
                module_node = node.child_by_field_name("module_name")
                module = text(module_node)
                for child in node.children_by_field_name("name"):
                    if child.type == "dotted_name":
                        self.ctx.local_imports[text(child)] = (module, text(child))
                    elif child.type == "aliased_import":
                        local = text(child.child_by_field_name("alias"))
                        self.ctx.local_imports[local] = (
                            module,
                            text(child.child_by_field_name("name")),
                        )
                if module.startswith("."):
                    continue
                self._uses(module, node, seen)
                for child in node.children_by_field_name("name"):
                    if child.type == "dotted_name":
                        self.alias[text(child)] = f"{module}.{text(child)}"
                    elif child.type == "aliased_import":
                        name = text(child.child_by_field_name("name"))
                        self.alias[text(child.child_by_field_name("alias"))] = f"{module}.{name}"

    def _uses(self, module: str, node: Node, seen: set[str]) -> None:
        top = module.split(".", maxsplit=1)[0]
        if top == "mysql" and not module.startswith("mysql.connector"):
            return
        package = PY_IMPORTS.get(top)
        if package is None:
            return
        lib = PYPI[package]
        self.ctx.imports[top] = (package, lib)
        self.ctx.packages.add(package)
        if package not in seen:
            seen.add(package)
            self.ctx.dependencies.append(
                Dependency(
                    name=package, ecosystem="pypi", category=lib.category, engine=lib.engine,
                    family=lib.family, source="import", location=self.ctx.location(node, None),
                )
            )  # fmt: skip

    def _prepass(self) -> None:
        reassigned: set[str] = set()
        for node in walk(self.root):
            if node.type != "assignment":
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            if left is None or right is None:
                continue
            name = self.leaf(left)
            if not name:
                continue
            value = py_string(right)
            if value is not None:
                if name in self.constants and self.constants[name].value != value.value:
                    reassigned.add(name)
                self.constants[name] = value
                continue
            self._classify_assignment(name, right)
        for name in reassigned:
            self.constants.pop(name, None)

    def _classify_assignment(self, name: str, right: Node) -> None:
        if right.type == "await" and right.named_children:
            right = right.named_children[0]
        if right.type == "call":
            callee = self.qualified(right.child_by_field_name("function"))
            if callee in WEB_FACTORIES:
                _, kw = _call_args(right)
                prefix = py_string(kw["prefix"]) if "prefix" in kw else None
                prefix = prefix or (py_string(kw["url_prefix"]) if "url_prefix" in kw else None)
                self.web_apps[name] = (WEB_FACTORIES[callee], prefix.value if prefix else "")
            elif callee in ("celery.Celery",):
                self.celery_apps.add(name)
            elif callee in ("rq.Queue",):
                self.rq_queues.add(name)
            elif CONNECT.get(callee) == "redis":
                self.redis_vars.add(name)
            elif CONNECT.get(callee) == "mongodb":
                self.mongo_clients.add(name)
            fn = right.child_by_field_name("function")
            if fn is not None and fn.type == "attribute":
                obj_leaf = self.leaf(fn.child_by_field_name("object"))
                attr = text(fn.child_by_field_name("attribute"))
                if attr == "pipeline" and obj_leaf in self.redis_vars:
                    self.redis_vars.add(name)
                elif attr in ("get_database", "get_default_database") and (
                    obj_leaf in self.mongo_clients
                ):
                    self.mongo_dbs.add(name)
                elif attr == "get_collection" and obj_leaf in self.mongo_dbs:
                    args, _ = _call_args(right)
                    coll = py_string(args[0]) if args else None
                    if coll and not coll.dynamic:
                        self.collections[name] = coll.value
        elif right.type in ("attribute", "subscript"):
            collection = self._collection_of(right)
            if collection is not None:
                self.collections[name] = collection
            elif self._is_db_expr(right):
                self.mongo_dbs.add(name)

    def _is_db_expr(self, node: Node) -> bool:
        """``client.shop`` or ``client["shop"]`` where client is a MongoClient."""
        base = (
            node.child_by_field_name("object")
            if node.type == "attribute"
            else node.child_by_field_name("value")
        )
        return self._is_client_expr(base)

    def _is_client_expr(self, node: Node | None) -> bool:
        """A MongoClient variable or a ``MongoClient(...)`` call."""
        if node is None:
            return False
        if node.type == "call":
            return CONNECT.get(self.qualified(node.child_by_field_name("function"))) == "mongodb"
        return self.leaf(node) in self.mongo_clients

    def _is_db_node(self, node: Node | None) -> bool:
        """A database handle: a known variable, ``client.shop``, ``client["shop"]`` or
        ``client.get_database("shop")``."""
        if node is None:
            return False
        if node.type in ("attribute", "subscript"):
            return self._is_db_expr(node)
        if node.type == "call":
            fn = node.child_by_field_name("function")
            return (
                fn is not None
                and fn.type == "attribute"
                and text(fn.child_by_field_name("attribute"))
                in ("get_database", "get_default_database")
                and self._is_client_expr(fn.child_by_field_name("object"))
            )
        return self.leaf(node) in self.mongo_dbs

    def _collection_of(self, node: Node | None) -> str | None:
        if node is None:
            return None
        if node.type == "identifier":
            return self.collections.get(text(node))
        if node.type == "call":  # db.get_collection("name")
            fn = node.child_by_field_name("function")
            if (
                fn is None
                or fn.type != "attribute"
                or text(fn.child_by_field_name("attribute")) != "get_collection"
            ):
                return None
            if not self._is_db_node(fn.child_by_field_name("object")):
                return None
            call_args, _ = _call_args(node)
            value = py_string(call_args[0]) if call_args else None
            return value.value if value is not None and not value.dynamic else None
        if node.type == "attribute":
            base = node.child_by_field_name("object")
            name = text(node.child_by_field_name("attribute"))
            if self._is_db_node(base):
                return name
            return None
        if node.type == "subscript":
            base = node.child_by_field_name("value")
            key = node.child_by_field_name("subscript")
            value = py_string(key) if key is not None else None
            if value is None or value.dynamic:
                return None
            if self._is_db_node(base):
                return value.value
        return None

    def _detect_migration(self) -> None:
        names = set(self.constants) | {
            self.leaf(n.child_by_field_name("left"))
            for n in walk(self.root)
            if n.type == "assignment"
        }
        functions = {
            text(n.child_by_field_name("name"))
            for n in self.root.named_children
            if n.type == "function_definition"
        }
        path = PurePosixPath(self.ctx.path)
        if {"revision", "down_revision"} <= names and "upgrade" in functions:
            rev = self.constants.get("revision")
            self._migration("alembic", rev.value if rev else None)
        elif "migrations" in path.parts[:-1] and "Migration" in {
            text(n.child_by_field_name("name"))
            for n in self.root.named_children
            if n.type == "class_definition"
        }:
            self._migration("django", path.stem.split("_")[0])

    def _migration(self, tool: str, version: str | None) -> None:
        self.migration_tool = tool
        script = parse_python_migration(
            self.ctx.source.decode("utf-8", errors="replace"), self.ctx.path, tool
        )
        self.ctx.migrations.append(
            MigrationFile(
                path=self.ctx.path, tool=tool, version=version, language="python",
                revision=script.revision, parents=script.parents, operations=script.operations,
            )
        )  # fmt: skip
        self.ctx.component(
            ComponentKind.MIGRATION, PurePosixPath(self.ctx.path).name, self.root, tool, None,
            version=version,
        )  # fmt: skip

    # -- traversal -----------------------------------------------------------------------
    def _visit(self, node: Node, scope: list[str], depth: int) -> None:
        if depth > MAX_DEPTH:
            return
        kind = node.type
        if kind == "decorated_definition":
            definition = node.child_by_field_name("definition")
            decorators = [c for c in node.named_children if c.type == "decorator"]
            for d in decorators:
                self._visit(d, scope, depth + 1)
            if definition is not None:
                self._definition(definition, decorators, scope, depth)
            return
        if kind in ("function_definition", "class_definition"):
            self._definition(node, [], scope, depth)
            return
        if kind == "call":
            self._call(node, ".".join(scope) or None)
        for child in node.children:
            self._visit(child, scope, depth + 1)

    def _definition(self, node: Node, decorators: list[Node], scope: list[str], depth: int) -> None:
        name = text(node.child_by_field_name("name"))
        inner = [*scope, name]
        symbol = ".".join(inner)
        body = node.child_by_field_name("body")
        if node.type == "class_definition":
            self.ctx.classes.add(symbol)
            self._class(node, name, symbol)
        else:
            self.ctx.define(symbol, node)
            for decorator in decorators:
                self._decorator(decorator, node, name, symbol)
        if node.type == "class_definition":
            superclasses = node.child_by_field_name("superclasses")
            if superclasses is not None:
                self._visit(superclasses, scope, depth + 1)
        if body is not None:
            for child in body.children:
                self._visit(child, inner, depth + 1)

    # -- endpoints and jobs --------------------------------------------------------------
    def _decorator(self, decorator: Node, fn: Node, name: str, symbol: str) -> None:
        expr = decorator.named_children[0] if decorator.named_children else None
        if expr is None:
            return
        call = expr if expr.type == "call" else None
        target = call.child_by_field_name("function") if call is not None else expr
        qualified = self.qualified(target)
        body = fn.child_by_field_name("body")
        if target is not None and target.type == "attribute":
            obj = target.child_by_field_name("object")
            attr = text(target.child_by_field_name("attribute"))
            owner = self.leaf(obj)
            if attr in WEB_DECORATORS and call is not None:
                self._endpoint(call, fn, attr, owner, name, symbol, body)
                return
            if attr == "task" and (
                owner in self.celery_apps
                or (self.ctx.uses("celery") and owner in ("app", "celery", "celery_app"))
            ):
                self._job(fn, call, "celery", name, symbol, body, owner in self.celery_apps)
                return
        if qualified in ("celery.shared_task", "shared_task") and self.ctx.uses("celery"):
            self._job(fn, call, "celery", name, symbol, body, True)
        elif qualified in ("dramatiq.actor",) and self.ctx.uses("dramatiq"):
            self._job(fn, call, "dramatiq", name, symbol, body, True)

    def _endpoint(
        self, call: Node, fn: Node, attr: str, owner: str, name: str, symbol: str,
        body: Node | None,
    ) -> None:  # fmt: skip
        args, kw = _call_args(call)
        path_node = args[0] if args else kw.get("path")
        path_value = py_string(path_node, self.constants)
        if path_value is None:
            return
        if owner in self.web_apps:
            framework, prefix = self.web_apps[owner]
            certainty = Certainty.EXACT
        elif self.ctx.uses("fastapi", "flask", "starlette") and owner in (
            "app", "router", "api", "bp", "blueprint",
        ):  # fmt: skip
            framework = next(f for f in ("fastapi", "flask", "starlette") if self.ctx.uses(f))
            prefix = ""
            certainty = Certainty.INFERRED
        else:
            return
        if attr in HTTP_METHODS:
            methods = [attr.upper()]
        elif attr == "websocket":
            methods = ["WEBSOCKET"]
        else:
            methods = [m.upper() for m in _strings(kw.get("methods"))] or (
                ["GET"] if framework == "flask" else ["ANY"]
            )
        route = (prefix + path_value.value).replace(DYNAMIC, "{?}")
        if path_value.dynamic:
            certainty = Certainty.INFERRED
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{' '.join(methods)} {route}", fn, framework, symbol,
            body=body, certainty=certainty, methods=methods, path=route, handler=name,
            router=owner, router_prefix=prefix or None,
        )  # fmt: skip

    def _job(
        self, fn: Node, call: Node | None, framework: str, name: str, symbol: str,
        body: Node | None, exact: bool,
    ) -> None:  # fmt: skip
        task_name = name
        queue = None
        if call is not None:
            _, kw = _call_args(call)
            explicit = py_string(kw["name"]) if "name" in kw else None
            if explicit is not None:
                task_name = explicit.value
            q = py_string(kw["queue"]) if "queue" in kw else None
            queue = q.value if q else None
        self.ctx.component(
            ComponentKind.JOB, task_name, fn, framework, symbol, body=body,
            certainty=Certainty.EXACT if exact else Certainty.INFERRED, handler=name, queue=queue,
        )  # fmt: skip

    # -- ORM models ----------------------------------------------------------------------
    def _class(self, node: Node, name: str, symbol: str) -> None:
        bases = [
            self.qualified(b)
            for b in (node.child_by_field_name("superclasses") or node).named_children
        ]
        base_text = " ".join(bases)
        body = node.child_by_field_name("body")
        if body is None:
            return
        assignments = self._class_assignments(body)
        if self.migration_tool == "django" and name == "Migration":
            return
        if "__tablename__" in assignments:
            value = py_string(assignments["__tablename__"])
            if value is None or value.dynamic:
                return
            fields = self._sqlalchemy_fields(body)
            framework = "sqlmodel" if self.ctx.uses("sqlmodel") else "sqlalchemy"
            self._model(node, name, symbol, framework, value.value, Certainty.EXACT,
                        "__tablename__ declares the table", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            return
        keywords = {}
        superclasses = node.child_by_field_name("superclasses")
        if superclasses is not None:
            keywords = {
                text(k.child_by_field_name("name")): text(k.child_by_field_name("value"))
                for k in superclasses.named_children
                if k.type == "keyword_argument"
            }
        if self.ctx.uses("sqlmodel") and keywords.get("table") == "True":
            self._model(node, name, symbol, "sqlmodel", name.lower(), Certainty.INFERRED,
                        "SQLModel default table name (class name, lower case)",
                        self._sqlalchemy_fields(body), Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            return
        if self.ctx.uses("django") and any(
            b.endswith("models.Model") or b == "django.db.models.Model" or b in self.django_models
            for b in bases
        ):
            self.django_models.add(name)
            meta = self._meta(body)
            if meta.get("abstract") == "True":
                return
            fields = self._django_fields(body)
            if "db_table" in meta:
                table = meta["db_table"].strip("'\"")
                self._model(node, name, symbol, "django", table, Certainty.EXACT,
                            "Meta.db_table declares the table", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            else:
                app = self._django_app()
                self._model(node, name, symbol, "django", f"{app}_{name.lower()}", Certainty.INFERRED,
                            f"Django default table name '<app label>_<model>' with app label '{app}' "
                            "taken from the directory name", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip
            return
        if self.ctx.uses("mongoengine") and re.search(r"\b(Document|DynamicDocument)$", base_text):
            meta_value = assignments.get("meta")
            collection = None
            if meta_value is not None and meta_value.type == "dictionary":
                for pair in meta_value.named_children:
                    key = (
                        py_string(pair.child_by_field_name("key")) if pair.type == "pair" else None
                    )
                    if key and key.value == "collection":
                        value = py_string(pair.child_by_field_name("value"))
                        collection = value.value if value else None
            fields = [
                k
                for k, v in assignments.items()
                if v.type == "call" and "Field" in text(v.child_by_field_name("function"))
            ]
            if collection:
                self._model(node, name, symbol, "mongoengine", collection, Certainty.EXACT,
                            "meta['collection'] declares the collection", fields, Family.DOCUMENT, TargetKind.COLLECTION)  # fmt: skip
            else:
                self._model(node, name, symbol, "mongoengine", _snake(name), Certainty.INFERRED,
                            "MongoEngine default collection name (class name in snake case)",
                            fields, Family.DOCUMENT, TargetKind.COLLECTION)  # fmt: skip

    def _model(
        self, node: Node, name: str, symbol: str, framework: str, target_name: str,
        certainty: Certainty, reason: str, fields: list[str], family: Family, kind: TargetKind,
    ) -> None:  # fmt: skip
        engine = self.ctx.engine_for(family)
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

    @staticmethod
    def _class_assignments(body: Node) -> dict[str, Node]:
        out: dict[str, Node] = {}
        for stmt in body.named_children:
            node = (
                stmt.named_children[0]
                if stmt.type == "expression_statement" and stmt.named_children
                else stmt
            )
            if node.type == "assignment":
                left = node.child_by_field_name("left")
                right = node.child_by_field_name("right")
                if left is not None and left.type == "identifier":
                    out[text(left)] = right if right is not None else node
        return out

    def _sqlalchemy_fields(self, body: Node) -> list[str]:
        fields: list[str] = []
        for stmt in body.named_children:
            node = (
                stmt.named_children[0]
                if stmt.type == "expression_statement" and stmt.named_children
                else stmt
            )
            if node.type != "assignment":
                continue
            left = node.child_by_field_name("left")
            right = node.child_by_field_name("right")
            annotation = text(node.child_by_field_name("type"))
            if left is None or left.type != "identifier" or text(left).startswith("__"):
                continue
            column = text(left)
            if right is not None and right.type == "call":
                callee = self.qualified(right.child_by_field_name("function")).rsplit(".", 1)[-1]
                if callee not in ("Column", "mapped_column", "Field"):
                    continue
                args, kw = _call_args(right)
                explicit = py_string(args[0]) if args else None
                if explicit is not None and not explicit.dynamic:
                    column = explicit.value
                elif "name" in kw and callee != "Field":
                    named = py_string(kw["name"])
                    column = named.value if named else column
                if callee == "Field" and "sa_column" not in kw and "relationship" in annotation:
                    continue
            elif right is None and annotation.startswith("Mapped["):
                if "relationship" in annotation or annotation.startswith("Mapped[list"):
                    continue
            elif right is None and self.ctx.uses("sqlmodel"):
                pass
            else:
                continue
            if column not in fields:
                fields.append(column)
        return fields

    def _django_fields(self, body: Node) -> list[str]:
        fields: list[str] = []
        for name, value in self._class_assignments(body).items():
            if value.type != "call":
                continue
            callee = text(value.child_by_field_name("function")).rsplit(".", 1)[-1]
            if not callee.endswith("Field") and callee not in ("ForeignKey", "OneToOneField"):
                continue
            if callee == "ManyToManyField":
                continue
            _, kw = _call_args(value)
            column = name + ("_id" if callee in ("ForeignKey", "OneToOneField") else "")
            if "db_column" in kw:
                explicit = py_string(kw["db_column"])
                column = explicit.value if explicit else column
            fields.append(column)
        return fields

    def _meta(self, body: Node) -> dict[str, str]:
        for stmt in body.named_children:
            if stmt.type == "class_definition" and text(stmt.child_by_field_name("name")) == "Meta":
                inner = stmt.child_by_field_name("body")
                if inner is None:
                    return {}
                return {k: text(v) for k, v in self._class_assignments(inner).items()}
        return {}

    def _django_app(self) -> str:
        parts = PurePosixPath(self.ctx.path).parts
        if len(parts) >= 2 and parts[-1] == "models.py":
            return parts[-2]
        if len(parts) >= 3 and parts[-2] == "models":
            return parts[-3]
        return parts[-2] if len(parts) >= 2 else "app"

    # -- calls ---------------------------------------------------------------------------
    def _call(self, call: Node, symbol: str | None) -> None:
        fn = call.child_by_field_name("function")
        if fn is None:
            return
        qualified = self.qualified(fn)
        args, kw = _call_args(call)
        self._call_site(call, fn, symbol, args)
        if qualified in CONNECT:
            self._connection(call, symbol, qualified, args, kw)
            return
        if qualified in SQL_FUNCTIONS and args:
            self._sql(call, symbol, args[0], "sqlalchemy text() construct")
            return
        if fn.type == "attribute":
            obj = fn.child_by_field_name("object")
            method = text(fn.child_by_field_name("attribute"))
            if self.migration_tool == "alembic" and self.leaf(obj) == "op":
                self._alembic(call, symbol, method, args)
                return
            if self.migration_tool == "django" and method in DJANGO_MIGRATION_OPS:
                self._django_migration(call, symbol, method, kw)
                return
            if method in SQL_METHODS and args:
                self._sql(call, symbol, args[0], f"string passed to {text(fn)[:60]}()")
                if method != "raw":
                    return
            if self._mongo(call, symbol, obj, method, args):
                return
            if self._redis(call, symbol, obj, method, args):
                return
            if (
                self.ctx.uses("sqlalchemy", "sqlmodel")
                and method in SA_OPERATIONS
                and method != "get"
            ):
                self._sqlalchemy_query(call, symbol, method, args, obj)
            elif self.ctx.uses("sqlalchemy", "sqlmodel") and method == "get" and len(args) >= 2:
                self._sqlalchemy_query(call, symbol, method, args[:1], obj)
            elif (
                self.ctx.uses("sqlalchemy", "sqlmodel")
                and method == "add"
                and args
                and args[0].type == "call"
                and ("session" in text(obj).lower() or self.leaf(obj) == "db")
            ):
                model = text(args[0].child_by_field_name("function"))
                if _MODEL_NAME.match(model):
                    self.ctx.model_fact(DETECTOR, call, symbol, "sqlalchemy", model, Operation.WRITE,
                                        f"session.add({model}(...))", Family.RELATIONAL, True)  # fmt: skip
            if self.ctx.uses("django"):
                self._django_query(call, symbol)
            if method == "enqueue" and self.leaf(obj) in self.rq_queues and args:
                self.ctx.component(
                    ComponentKind.JOB, text(args[0]), call, "rq", symbol,
                    certainty=Certainty.INFERRED, handler=text(args[0]), enqueued_from=symbol,
                )  # fmt: skip
            return
        if (
            qualified.rsplit(".", 1)[-1] in ("select", "insert", "update", "delete")
            and (
                qualified.startswith(("sqlalchemy", "sqlmodel"))
                or qualified in ("select", "insert", "update", "delete")
            )
            and self.ctx.uses("sqlalchemy", "sqlmodel")
        ):
            self._sqlalchemy_query(call, symbol, qualified.rsplit(".", 1)[-1], args, None)
            return
        if qualified.endswith(("django.urls.path", "django.urls.re_path")) or (
            self.ctx.uses("django")
            and qualified in ("path", "re_path")
            and self.ctx.path.endswith("urls.py")
        ):
            self._django_url(call, symbol, args)
            return
        if qualified in ("sqlalchemy.Table", "sqlalchemy.schema.Table") and args:
            name = py_string(args[0])
            if name is not None and not name.dynamic:
                fields = []
                for arg in args[2:]:
                    if arg.type == "call" and text(arg.child_by_field_name("function")).endswith(
                        "Column"
                    ):
                        col_args, _ = _call_args(arg)
                        col = py_string(col_args[0]) if col_args else None
                        if col:
                            fields.append(col.value)
                self._model(call, name.value, symbol or name.value, "sqlalchemy", name.value,
                            Certainty.EXACT, "Table() declares the table", fields, Family.RELATIONAL, TargetKind.TABLE)  # fmt: skip

    def _code_ref(self, node: Node | None, symbol: str | None) -> tuple[str, ...] | None:
        """How to find the function a callee expression names, if it is one we can follow."""
        if node is None:
            return None
        if node.type == "identifier":
            return ("name", text(node))
        if node.type != "attribute":
            return None
        obj = node.child_by_field_name("object")
        attr = text(node.child_by_field_name("attribute"))
        if obj is None or obj.type != "identifier":
            return None
        owner = text(obj)
        if owner in ("self", "cls"):
            return ("member", symbol.rsplit(".", 1)[0], attr) if symbol and "." in symbol else None
        if owner in self.ctx.local_imports:
            return ("module", owner, attr)
        return None

    def _call_site(self, call: Node, fn: Node, symbol: str | None, args: list[Node]) -> None:
        if fn.type == "attribute":
            method = text(fn.child_by_field_name("attribute"))
            obj = fn.child_by_field_name("object")
            # The callee must resolve to a recognised job, so the method name is enough here
            # (the caller usually imports the task, not the job library).
            if method in ("delay", "apply_async", "send"):
                ref = self._code_ref(obj, symbol)
                if ref is not None:
                    self.ctx.call_site("enqueues", ref, symbol, call)
                return
            if method == "send_task" and args:  # resolved only to a job of that name
                name = py_string(args[0], self.constants)
                if name is not None and not name.dynamic:
                    self.ctx.call_site("enqueues", ("task", name.value), symbol, call)
                return
        ref = self._code_ref(fn, symbol)
        if ref is not None:
            self.ctx.call_site("calls", ref, symbol, call)

    def _sql(self, call: Node, symbol: str | None, arg: Node, how: str) -> None:
        value = py_string(arg, self.constants)
        if value is None or not sqlmod.looks_like_sql(value.value.replace(DYNAMIC, "x")):
            return
        if arg.type == "identifier":
            how += f" (via constant {text(arg)})"
        self.ctx.sql_facts(DETECTOR, call, symbol, value, how)

    def _connection(
        self, call: Node, symbol: str | None, qualified: str, args: list[Node], kw: dict[str, Node]
    ) -> None:
        engine = CONNECT[qualified] or None
        source = "expression"
        first = args[0] if args else kw.get("url") or kw.get("dsn") or kw.get("host")
        if first is not None:
            value = py_string(first, self.constants)
            if value is not None and not value.dynamic:
                scheme = (
                    value.value.split("://", 1)[0].split("+", 1)[0]
                    if "://" in value.value
                    else None
                )
                engine = engine or {"postgresql": "postgresql", "postgres": "postgresql", "mysql": "mysql",
                                    "sqlite": "sqlite", "mongodb": "mongodb", "redis": "redis",
                                    "mssql": "mssql", "oracle": "oracle"}.get(scheme or "")  # fmt: skip
                source = "literal (value not stored)"
            else:
                env = self._env_name(first)
                source = f"env:{env}" if env else "expression"
        self.ctx.component(
            ComponentKind.CONNECTION, f"{engine or 'database'} client", call,
            qualified.split(".", maxsplit=1)[0], symbol, certainty=Certainty.EXACT if engine else Certainty.INFERRED,
            engine=engine, constructor=qualified, config_source=source,
        )  # fmt: skip

    def _env_name(self, node: Node) -> str | None:
        raw = text(node)
        match = re.search(r"(?:environ\[|environ\.get\(|getenv\()\s*['\"]([A-Z0-9_]+)['\"]", raw)
        if match:
            return match.group(1)
        match = re.search(r"settings\.([A-Za-z0-9_]+)$", raw)
        return f"settings.{match.group(1)}" if match else None

    def _mongo(
        self, call: Node, symbol: str | None, obj: Node | None, method: str, args: list[Node]
    ) -> bool:
        if not self.ctx.uses("pymongo", "motor"):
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
        collection = self._collection_of(obj)
        if collection is None:
            return False
        fields = self._filter_fields(args[0]) if args else []
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.COLLECTION, name=collection, family=Family.DOCUMENT,
                   engine="mongodb", fields=fields),
            op, Certainty.EXACT, f"pymongo {method}() on collection '{collection}'",
        )  # fmt: skip
        return True

    @staticmethod
    def _filter_fields(node: Node) -> list[str]:
        if node.type != "dictionary":
            return []
        out = []
        for pair in node.named_children:
            if pair.type != "pair":
                continue
            key = py_string(pair.child_by_field_name("key"))
            if key is not None and not key.dynamic and not key.value.startswith("$"):
                out.append(key.value)
        return out

    def _redis(
        self, call: Node, symbol: str | None, obj: Node | None, method: str, args: list[Node]
    ) -> bool:
        if not self.ctx.uses("redis", "aioredis") or not args:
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
        if receiver in self.redis_vars:
            client_certainty = Certainty.EXACT
        elif "redis" in receiver.lower() or receiver in ("cache", "r", "rds"):
            client_certainty = Certainty.INFERRED
        else:
            return False
        value = py_string(args[0], self.constants)
        if value is None:
            self.ctx.fact(
                DETECTOR, call, symbol,
                Target(kind=TargetKind.KEY_PATTERN, name="(dynamic key)", family=Family.KEY_VALUE, engine="redis"),
                op, Certainty.UNCERTAIN, f"redis {method}() with a key computed at runtime",
            )  # fmt: skip
            return True
        pattern, generalised = key_pattern(value.value)
        certainty = client_certainty
        reason = f"redis {method}() on key '{value.value.replace(DYNAMIC, '{…}')}'"
        if value.dynamic or generalised:
            certainty = Certainty.INFERRED
            reason += f", generalised to the pattern '{pattern}'"
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.KEY_PATTERN, name=pattern, family=Family.KEY_VALUE, engine="redis"),
            op, certainty, reason,
        )  # fmt: skip
        return True

    def _sqlalchemy_query(
        self, call: Node, symbol: str | None, method: str, args: list[Node], obj: Node | None
    ) -> None:
        if (
            method in ("query", "get")
            and obj is not None
            and not ("session" in text(obj).lower() or self.leaf(obj) in ("db", "s"))
        ):
            return
        op = SA_OPERATIONS[method]
        models = [
            text(a.child_by_field_name("object")) if a.type == "attribute" else text(a)
            for a in args[:4]
        ]
        single = len({m for m in models if _MODEL_NAME.match(m)}) == 1
        for arg, model in zip(args[:4], models, strict=False):
            field = text(arg.child_by_field_name("attribute")) if arg.type == "attribute" else None
            if not _MODEL_NAME.match(model):
                continue
            fields = [field] if field else []
            if single and obj is None:
                # update(M).where(M.status == x).values(total=y): columns named in the chain.
                fields = list(dict.fromkeys([*fields, *self._chain_fields(call, model)]))
            self.ctx.model_fact(
                DETECTOR, call, symbol, "sqlalchemy", model, op, f"SQLAlchemy {method}({text(arg)[:60]})",
                Family.RELATIONAL, True, fields or None,
            )  # fmt: skip
            if op != Operation.READ:
                break

    def _chain_fields(self, call: Node, model: str) -> list[str]:
        """Attributes of ``model`` used in the method chain built on ``call``
        (``.where(Model.col == ...)``, ``.order_by(Model.col)``), and keyword names given
        to ``.values()``. Not every column the statement touches: ORM statements may use
        more (defaults, relationships), so the result is never treated as complete."""
        out: list[str] = []
        node = call
        for _ in range(16):
            parent = node.parent
            if parent is None or parent.type != "attribute":
                break
            outer = parent.parent
            if outer is None or outer.type != "call":
                break
            method = text(parent.child_by_field_name("attribute"))
            args, kw = _call_args(outer)
            if method == "values":
                out.extend(kw)
            for arg in [*args, *kw.values()]:
                for found in walk(arg):
                    if (
                        found.type == "attribute"
                        and text(found.child_by_field_name("object")) == model
                    ):
                        out.append(text(found.child_by_field_name("attribute")))
            node = outer
        return out

    def _django_query(self, call: Node, symbol: str | None) -> None:
        # Only the outermost call of a chain: Order.objects.filter(...).delete()
        parent = call.parent
        if (
            parent is not None
            and parent.type == "attribute"
            and parent.parent is not None
            and parent.parent.type == "call"
        ):
            return
        methods: list[str] = []
        fields: list[str] = []
        node: Node | None = call
        model = None
        while node is not None and node.type == "call":
            fn = node.child_by_field_name("function")
            if fn is None or fn.type != "attribute":
                return
            methods.append(text(fn.child_by_field_name("attribute")))
            _, kw = _call_args(node)
            fields.extend(k.split("__")[0] for k in kw if k not in ("defaults", "using"))
            obj = fn.child_by_field_name("object")
            if (
                obj is not None
                and obj.type == "attribute"
                and text(obj.child_by_field_name("attribute")) == "objects"
            ):
                model = text(obj.child_by_field_name("object"))
                break
            node = obj
        if model is None or not _MODEL_NAME.match(model):
            return
        op = Operation.READ
        if any(m == "delete" for m in methods):
            op = Operation.DELETE
        elif any(m in DJANGO_WRITE for m in methods):
            op = Operation.WRITE
        elif not all(m in DJANGO_READ or m == "raw" for m in methods):
            return
        self.ctx.model_fact(
            DETECTOR, call, symbol, "django", model, op,
            f"Django {model}.objects.{'.'.join(reversed(methods))}()", Family.RELATIONAL, False,
            list(dict.fromkeys(fields)),
        )  # fmt: skip

    def _django_url(self, call: Node, symbol: str | None, args: list[Node]) -> None:
        if len(args) < 2:
            return
        route = py_string(args[0])
        if route is None:
            return
        handler = text(args[1])
        if args[1].type == "call" and "include" in text(args[1].child_by_field_name("function")):
            return
        self.ctx.component(
            ComponentKind.ENDPOINT, f"ANY /{route.value}", call, "django", symbol,
            methods=["ANY"], path="/" + route.value, handler=handler,
        )  # fmt: skip

    def _alembic(self, call: Node, symbol: str | None, method: str, args: list[Node]) -> None:
        if method == "execute" and args:
            self._sql(call, symbol, args[0], "Alembic op.execute()")
            return
        if method not in ALEMBIC_DDL or not (args or _call_args(call)[1]):
            return
        index = 1 if method in ("create_index", "drop_index", "create_unique_constraint",
                                "create_check_constraint", "drop_constraint", "create_primary_key") else 0  # fmt: skip
        if method == "create_foreign_key":
            index = 1
        _, kw = _call_args(call)
        table_node = (
            args[index] if len(args) > index else kw.get("table_name", kw.get("source_table"))
        )
        table = py_string(table_node) if table_node is not None else None
        if table is None or table.dynamic:
            return
        fields: list[str] = []
        if method == "create_table":
            for arg in args[1:]:
                if arg.type == "call" and text(arg.child_by_field_name("function")).endswith(
                    "Column"
                ):
                    col_args, _ = _call_args(arg)
                    col = py_string(col_args[0]) if col_args else None
                    if col is not None and not col.dynamic:
                        fields.append(col.value)
        elif method == "create_index" and len(args) > 2:
            fields = _strings(args[2])
        elif method in ("add_column",) and len(args) > 1 and args[1].type == "call":
            col_args, _ = _call_args(args[1])
            col = py_string(col_args[0]) if col_args else None
            fields = [col.value] if col else []
        elif method in ("drop_column", "alter_column") and len(args) > 1:
            col = py_string(args[1])
            fields = [col.value] if col else []
        op = Operation.WRITE if method == "bulk_insert" else Operation.DDL
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL, fields=fields),
            op, Certainty.EXACT, f"Alembic op.{method}()",
        )  # fmt: skip

    def _django_migration(
        self, call: Node, symbol: str | None, method: str, kw: dict[str, Node]
    ) -> None:
        key = DJANGO_MIGRATION_OPS[method]
        value = py_string(kw[key]) if key in kw else None
        if value is None:
            return
        fields = []
        if "name" in kw and key == "model_name":
            field = py_string(kw["name"])
            fields = [field.value] if field else []
        self.ctx.model_fact(
            DETECTOR, call, symbol, "django", value.value, Operation.DDL,
            f"Django migration {method}", Family.RELATIONAL, True, fields,
        )  # fmt: skip


def detect(ctx: FileContext, root: Node) -> None:
    PythonDetector(ctx, root).run()
