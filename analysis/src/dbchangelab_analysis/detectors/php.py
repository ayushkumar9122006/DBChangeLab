"""PHP: PDO, mysqli and pg functions, Laravel (query builder, Eloquent, routes, queued jobs,
migrations), Doctrine (DBAL and ORM), Symfony routes and message handlers, Slim routes, Redis
and the MongoDB library.

Receivers are recognised by their declared type or by an assignment such as ``new Order()``."""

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
from dbchangelab_analysis.libraries import PACKAGIST, PHP_NAMESPACES
from dbchangelab_analysis.migrations.php import parse_php_migration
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

DETECTOR = "php"
VERSION = "2"

CLASSES = {"class_declaration", "interface_declaration", "trait_declaration", "enum_declaration"}
MEMBER_CALLS = {"member_call_expression", "nullsafe_member_call_expression"}
CALLS = MEMBER_CALLS | {"scoped_call_expression", "function_call_expression"}
ACCESS = {"member_access_expression", "nullsafe_member_access_expression"}
ELOQUENT = {
    "Illuminate.Database.Eloquent.Model": "eloquent",
    "Illuminate.Foundation.Auth.User": "eloquent",
    "Illuminate.Database.Eloquent.Relations.Pivot": "eloquent",
    "MongoDB.Laravel.Eloquent.Model": "laravel-mongodb",
    "MongoDB.Laravel.Auth.User": "laravel-mongodb",
    "Jenssegers.Mongodb.Eloquent.Model": "laravel-mongodb",
}
QUERY_OPERATIONS: dict[str, Operation] = {
    **dict.fromkeys(
        ("get", "first", "firstOrFail", "find", "findOrFail", "findMany", "all", "where", "pluck",
         "value", "count", "sum", "avg", "min", "max", "exists", "doesntExist", "paginate",
         "simplePaginate", "cursorPaginate", "cursor", "chunk", "chunkById", "each", "lazy",
         "select", "with", "withCount", "whereIn", "orderBy", "latest", "oldest", "join",
         "leftJoin", "firstWhere", "sole", "whereHas", "query", "fresh", "refresh"), R),
    **dict.fromkeys(
        ("create", "insert", "insertGetId", "insertOrIgnore", "insertUsing", "update", "upsert",
         "updateOrCreate", "firstOrCreate", "updateOrInsert", "increment", "decrement", "save",
         "forceCreate", "saveOrFail", "updateOrFail", "saveQuietly", "touch", "push", "restore",
         "createQuietly", "updateQuietly", "createOrFirst"), W),
    **dict.fromkeys(
        ("delete", "destroy", "forceDelete", "truncate", "deleteOrFail", "deleteQuietly"), D),
}  # fmt: skip
INSTANCE = {
    "find", "findOrFail", "first", "firstOrFail", "create", "firstOrCreate", "updateOrCreate",
    "firstOrNew", "findOrNew", "firstWhere", "sole", "make", "forceCreate", "createOrFirst",
}  # fmt: skip
SQL_METHODS = {
    "query", "exec", "prepare", "execute", "real_query", "multi_query", "executeQuery",
    "executeStatement", "executeUpdate", "fetchAllAssociative", "fetchAssociative", "fetchOne",
    "fetchAllNumeric", "fetchNumeric", "fetchFirstColumn", "fetchAllKeyValue", "fetchAll",
    "fetchAssoc", "fetchColumn", "iterateAssociative", "addSql", "createNativeQuery", "select",
    "selectOne", "insert", "update", "delete", "statement", "unprepared", "affectingStatement",
    "scalar", "cursor", "get_results", "get_row", "get_var", "get_col", "selectResultSets",
}  # fmt: skip
SQL_FUNCTIONS = {
    "mysqli_query", "mysqli_prepare", "mysqli_real_query", "mysqli_multi_query", "pg_query",
    "pg_query_params", "pg_prepare", "pg_send_query", "sqlsrv_query", "sqlite_query",
    "mysql_query",
}  # fmt: skip
MONGO_OPERATIONS = {
    "find": R, "findOne": R, "aggregate": R, "countDocuments": R, "estimatedDocumentCount": R,
    "distinct": R, "watch": R, "insertOne": W, "insertMany": W, "updateOne": W, "updateMany": W,
    "replaceOne": W, "bulkWrite": W, "findOneAndUpdate": W, "findOneAndReplace": W,
    "deleteOne": D, "deleteMany": D, "findOneAndDelete": D, "drop": DDL,
}  # fmt: skip
# $wpdb->posts is the table with the site's prefix; "wp_" is only WordPress's default.
WORDPRESS_TABLES = {
    "posts", "postmeta", "comments", "commentmeta", "terms", "termmeta", "term_taxonomy",
    "term_relationships", "options", "users", "usermeta", "links", "blogs", "blogmeta", "site",
    "sitemeta", "signups", "registration_log",
}  # fmt: skip
MANAGERS = {"EntityManagerInterface", "EntityManager", "ObjectManager", "DocumentManager"}
MANAGER_CALLS = {"getEntityManager", "getManager", "getDoctrine", "getObjectManager"}
REPOSITORIES = {"ServiceEntityRepository", "EntityRepository"}
REPOSITORY_READ = re.compile(r"^(find\w*|count|matching|createQueryBuilder)$")
SCHEMA = {"create", "table", "drop", "dropIfExists", "rename", "dropColumns"}
NOT_COLUMNS = {
    "index", "unique", "primary", "foreign", "dropForeign", "dropIndex", "dropUnique",
    "dropPrimary", "references", "on", "after", "default", "comment", "constrained", "charset",
}  # fmt: skip
HTTP = {"get", "post", "put", "patch", "delete", "options", "any", "map", "match"}
RESOURCE_ACTIONS = [
    ("index", "GET", ""), ("create", "GET", "/create"), ("store", "POST", ""),
    ("show", "GET", "/{}"), ("edit", "GET", "/{}/edit"), ("update", "PUT", "/{}"),
    ("destroy", "DELETE", "/{}"),
]  # fmt: skip
DISPATCH = {"dispatch", "dispatchSync", "dispatchAfterResponse", "dispatchIf", "dispatchUnless"}
_PLACEHOLDER = re.compile(r"'?%(?:\d+\$)?[sdfF]'?")  # $wpdb->prepare()
_DQL = re.compile(r"\b(from|join|update|delete(?:\s+from)?)\s+([A-Z][\w\\]*)", re.IGNORECASE)
_DOC_NAME = r"""\(\s*(?:name\s*=\s*)?["']([^"']+)["']"""

Args = list[tuple[str, Node]]


def _dotted(name: str) -> str:
    return name.strip("\\").replace("\\", ".")


class _Vars:
    """Variables by name; properties of the object as ``->name``."""

    def __init__(self, parent: _Vars | None = None) -> None:
        self.types: dict[str, str] = dict(parent.types) if parent else {}
        self.strings: dict[str, StringValue | None] = dict(parent.strings) if parent else {}
        self.collections: dict[str, StringValue] = dict(parent.collections) if parent else {}


class PhpDetector:
    def __init__(self, ctx: FileContext, root: Node) -> None:
        self.ctx = ctx
        self.root = root
        self.functions: set[str] = set()

    def run(self) -> None:
        self._names()
        self.ctx.seed_packages()
        nodes = list(walk(self.root))
        for node in nodes:
            if node.type in CLASSES:
                self._collect(node, text(node.child_by_field_name("name")))
            elif node.type == "function_definition":
                self.functions.add(text(node.child_by_field_name("name")))
        top = _Vars()
        for node in nodes:
            if node.type in CLASSES:
                self._class(node, text(node.child_by_field_name("name")))
            elif node.type == "anonymous_class":
                self._class(node, "")
            elif node.type == "function_definition":
                name = text(node.child_by_field_name("name"))
                self.ctx.define(name, node)
                self._body(node, "", name, _Vars())
        self._body(self.root, "", None, top)

    # -- names ---------------------------------------------------------------------------
    def _names(self) -> None:
        for node in walk(self.root):
            if node.type == "namespace_definition" and not self.ctx.namespace:
                self.ctx.namespace = _dotted(text(node.child_by_field_name("name")))
            if node.type != "namespace_use_declaration":
                continue
            prefix = next((text(c) for c in node.named_children if c.type == "namespace_name"), "")
            for clause in walk(node):
                if clause.type != "namespace_use_clause" or not clause.named_children:
                    continue
                name = text(clause.named_children[0]).strip("\\")
                name = f"{prefix}\\{name}" if prefix else name
                alias = clause.child_by_field_name("alias")
                simple = name.rsplit("\\", 1)[-1]
                self.ctx.local_imports[text(alias) or simple] = (_dotted(name), simple)
                self._library(node, name + "\\")

    def _library(self, node: Node, name: str) -> None:
        package = next((p for n, p in PHP_NAMESPACES.items() if name.startswith(n)), None)
        if package is None or package in self.ctx.imports:
            return
        lib = PACKAGIST[package]
        self.ctx.imports[package] = (package, lib)
        self.ctx.packages.add(package)
        self.ctx.dependencies.append(
            Dependency(
                name=package, ecosystem="packagist", category=lib.category, engine=lib.engine,
                family=lib.family, source="import", location=self.ctx.location(node, None),
            )
        )  # fmt: skip

    def _known(self, name: str) -> str:
        """Record a class name as it is written, so that other files can answer for it."""
        name = _dotted(name)
        if name and name not in self.ctx.local_imports:
            head, _, rest = name.partition(".")
            if rest and head in self.ctx.local_imports:  # use Doctrine\ORM\Mapping as ORM
                full = f"{self.ctx.local_imports[head][0]}.{rest}"
                self.ctx.local_imports[name] = (full, name.rsplit(".", 1)[-1])
            else:
                self.ctx.local_imports[name] = (f".{name}", name.rsplit(".", 1)[-1])
        return name

    def _full(self, name: str) -> str:
        return self.ctx.local_imports.get(self._known(name), (name, name))[0].lstrip(".")

    def _export(self, name: str) -> Export | None:
        name = self._known(name)
        own = self.ctx.exports.get(name)
        return own if own is not None else self.ctx.seeds.get(name)

    def _class_name(self, node: Node | None) -> str:
        """The class of ``Order::class``, ``new Order`` or a type; empty if it is none."""
        if node is None:
            return ""
        if node.type == "class_constant_access_expression":
            first, last = node.named_children[0], node.named_children[-1]
            return _dotted(text(first)) if text(last) == "class" else ""
        if node.type in ("name", "qualified_name"):
            return _dotted(text(node))
        if node.type in ("named_type", "optional_type", "object_creation_expression", "argument",
                         "parenthesized_expression", "union_type"):  # fmt: skip
            for child in node.named_children:
                if found := self._class_name(child):
                    return "" if found == "null" else found
        return ""

    # -- values --------------------------------------------------------------------------
    @staticmethod
    def _key(node: Node | None) -> str:
        """``$x`` as ``x``, ``$this->x`` as ``->x``."""
        if node is None:
            return ""
        if node.type == "variable_name":
            return text(node).lstrip("$")
        if node.type in ACCESS and text(node.child_by_field_name("object")) == "$this":
            return "->" + text(node.child_by_field_name("name"))
        return ""

    def _args(self, node: Node | None) -> Args:
        """(name or "", value) of a call or an attribute."""
        if node is None:
            return []
        listed = node.child_by_field_name("arguments") or node.child_by_field_name("parameters")
        if listed is None:
            listed = next((c for c in node.named_children if c.type == "arguments"), None)
        return [
            (text(a.child_by_field_name("name")), a.named_children[-1])
            for a in (listed.named_children if listed else [])
            if a.type == "argument" and a.named_children
        ]

    def string(self, node: Node | None, scope: _Vars) -> StringValue | None:
        if node is None:
            return None
        kind = node.type
        if kind in ("string", "encapsed_string", "heredoc_body", "nowdoc_body"):
            out, dynamic = "", False
            for part in node.named_children:
                if part.type in ("string_content", "nowdoc_string"):
                    out += text(part)
                elif part.type == "escape_sequence":
                    single = kind == "string"
                    raw = text(part)
                    out += raw[-1] if single or raw in ('\\"', "\\$") else raw.encode().decode(
                        "unicode_escape", errors="replace")  # fmt: skip
                else:
                    known = self.string(part, scope)
                    given = known is not None and (not known.dynamic or "$wpdb->" in text(part))
                    out += known.value if known and given else DYNAMIC
                    dynamic = dynamic or known is None or known.dynamic
            return StringValue(out, dynamic)
        if kind in ("heredoc", "nowdoc"):
            return self.string(node.child_by_field_name("value"), scope)
        if kind == "binary_expression" and text(node.child_by_field_name("operator")) == ".":
            left = self.string(node.child_by_field_name("left"), scope)
            right = self.string(node.child_by_field_name("right"), scope)
            if left is None and right is None:
                return None
            left, right = left or StringValue(DYNAMIC, True), right or StringValue(DYNAMIC, True)
            return StringValue(left.value + right.value, left.dynamic or right.dynamic)
        if kind == "parenthesized_expression" and node.named_children:
            return self.string(node.named_children[0], scope)
        if kind in ACCESS and text(node.child_by_field_name("object")) == "$wpdb":
            name = text(node.child_by_field_name("name"))
            prefix = name in ("prefix", "base_prefix")
            if prefix or name in WORDPRESS_TABLES:
                return StringValue("wp_" if prefix else f"wp_{name}", True)
            return None
        if kind == "variable_name" or kind in ACCESS:
            return scope.strings.get(self._key(node))
        if kind == "class_constant_access_expression":
            if text(node.named_children[0]) in ("self", "static"):
                return scope.strings.get("::" + text(node.named_children[-1]))
            return None
        if (
            kind == "function_call_expression"
            and text(node.child_by_field_name("function")) == "sprintf"
        ):
            args = self._args(node)
            base = self.string(args[0][1], scope) if args else None
            if base is not None:
                return StringValue(re.sub(r"%(?:\d+\$)?[\d.]*[a-zA-Z]", DYNAMIC, base.value), True)
        return None

    def _array(self, node: Node | None) -> list[tuple[Node | None, Node]]:
        out: list[tuple[Node | None, Node]] = []
        for item in node.named_children if node is not None else []:
            if item.type == "array_element_initializer" and item.named_children:
                pair = item.named_children
                out.append((pair[0], pair[-1]) if len(pair) > 1 else (None, pair[0]))
        return out

    def _strings(self, node: Node | None) -> list[str]:
        if node is None:
            return []
        if node.type != "array_creation_expression":
            value = self.string(node, _Vars())
            return [value.value] if value else []
        return [v.value for _, n in self._array(node) if (v := self.string(n, _Vars()))]

    def attributes(self, node: Node) -> dict[str, Args]:
        out: dict[str, Args] = {}
        for listed in (c for c in node.named_children if c.type == "attribute_list"):
            for item in walk(listed):
                if item.type == "attribute" and item.named_children:
                    out[_dotted(text(item.named_children[0])).rsplit(".", 1)[-1]] = self._args(item)
        return out

    def _attribute(self, notes: dict[str, Args], note: str, *names: str) -> Node | None:
        return next((v for k, v in notes.get(note, []) if k in names), None)

    @staticmethod
    def _doc(node: Node) -> str:
        previous = node.prev_named_sibling
        return text(previous) if previous is not None and previous.type == "comment" else ""

    # -- classes -------------------------------------------------------------------------
    @staticmethod
    def _members(node: Node) -> list[Node]:
        body = node.child_by_field_name("body")
        return list(body.named_children) if body else []

    def _parents(self, node: Node) -> list[str]:
        out = []
        for clause in node.named_children:
            if clause.type in ("base_clause", "class_interface_clause"):
                out += [_dotted(text(c)) for c in clause.named_children]
        for member in self._members(node):
            if member.type == "use_declaration":  # traits
                out += [_dotted(text(c)) for c in member.named_children if "name" in c.type]
        return out

    def _collect(self, node: Node, name: str) -> None:
        """What a class is: a model, an entity, a repository."""
        self.ctx.classes.add(name)
        parents = self._parents(node)
        # Kept with their full names where an import gives one, for the class index.
        self.ctx.supertypes[name] = [p.rsplit(".", 1)[-1] for p in parents]
        if node.type == "interface_declaration":
            self.ctx.interfaces.add(name)
        for parent in parents:
            self._known(parent)
        notes = self.attributes(node)
        doc = self._doc(node)
        if "Entity" in notes or re.search(r"@(?:ORM\\)?Entity\b", doc):
            self._entity(node, name, notes, doc)
            return
        self._eloquent(node, name, parents)
        if REPOSITORIES & {p.rsplit(".", 1)[-1] for p in parents}:
            entity = ""
            for call in walk(node):
                if call.type == "scoped_call_expression" and text(call).startswith(
                    "parent::__construct"
                ):
                    entity = next(
                        (c for _, a in self._args(call) if (c := self._class_name(a))), ""
                    )
            if not entity and (stated := re.search(r"@extends\s+\w+<\\?([\w\\]+)>", doc)):
                entity = _dotted(stated[1])
            if entity:
                self.ctx.exports[name] = Export(
                    "repository", "doctrine", None, entity.rsplit(".", 1)[-1]
                )

    def _entity(self, node: Node, name: str, notes: dict[str, Args], doc: str) -> None:
        stated = self.string(self._attribute(notes, "Table", "name", ""), _Vars())
        found = re.search(r"@(?:ORM\\)?Table" + _DOC_NAME, doc)
        table = stated.value if stated else found[1] if found else ""
        columns = []
        for member in self._members(node):
            if (
                member.type == "method_declaration"
                and text(member.child_by_field_name("name")) == "__construct"
            ):
                listed = member.child_by_field_name("parameters")
                fields = (
                    [p for p in listed.named_children if "promotion" in p.type] if listed else []
                )
            else:
                fields = [member] if member.type == "property_declaration" else []
            for item in fields:
                marks, comment = self.attributes(item), self._doc(item)
                if "Column" not in marks and not re.search(r"@(?:ORM\\)?Column\b", comment):
                    continue
                column = self.string(self._attribute(marks, "Column", "name", ""), _Vars())
                variable = next((c for c in walk(item) if c.type == "variable_name"), None)
                documented = re.search(
                    r"""@(?:ORM\\)?Column\([^)]*\bname\s*=\s*["']([^"']+)""", comment
                )
                if column or documented:
                    columns.append(column.value if column else documented[1] if documented else "")
                else:
                    columns.append(snake(text(variable).lstrip("$")))
        self.ctx.exports[name] = Export("model", "doctrine", None, table or snake(name))
        model_definition(
            self.ctx, DETECTOR, node, "doctrine", name,
            Target(kind=TargetKind.TABLE, name=table or snake(name), family=Family.RELATIONAL,
                   engine=self.ctx.engine_for(Family.RELATIONAL), fields=columns),
            Certainty.EXACT if table else Certainty.INFERRED,
            "the entity names its table" if table else "Symfony's default naming of an entity's table",
        )  # fmt: skip

    def _eloquent(self, node: Node, name: str, parents: list[str]) -> None:
        framework, inherited = "", None
        for parent in parents:
            framework = framework or ELOQUENT.get(self._full(parent), "")
            export = self._export(parent)
            if export is not None and export.role in ("model", "abstract_model"):
                framework, inherited = export.package or "eloquent", export
        if not framework:
            return
        stated = None
        for member in self._members(node):
            if member.type == "property_declaration":
                for item in (c for c in member.named_children if c.type == "property_element"):
                    if text(item.child_by_field_name("name")) in ("$table", "$collection"):
                        stated = self.string(item.child_by_field_name("default_value"), _Vars())
        if any(c.type == "abstract_modifier" for c in node.named_children):
            self.ctx.exports[name] = Export("abstract_model", framework)
            return
        document = framework == "laravel-mongodb"
        family = Family.DOCUMENT if document else Family.RELATIONAL
        table = stated.value if stated else plural(snake(name))
        reason = "the model names its table" if stated else "Laravel's default table name"
        if (
            stated is None
            and inherited is not None
            and inherited.role == "model"
            and inherited.value
        ):
            parent_table = (
                inherited.value
            )  # Laravel itself uses the child's name unless $table is set
            if parent_table != plural(snake(parents[0].rsplit(".", 1)[-1])):
                table, reason = parent_table, "inherits $table"
        self.ctx.exports[name] = Export("model", framework, None, table)
        model_definition(
            self.ctx, DETECTOR, node, framework, name,
            Target(kind=TargetKind.COLLECTION if document else TargetKind.TABLE, name=table,
                   family=family, engine="mongodb" if document else self.ctx.engine_for(family)),
            Certainty.EXACT if stated else Certainty.INFERRED, reason,
        )  # fmt: skip

    def _class(self, node: Node, name: str) -> None:
        scope = _Vars()
        members = self._members(node)
        parents = self._parents(node)
        simple_parents = {p.rsplit(".", 1)[-1] for p in parents}
        for member in members:
            if member.type == "property_declaration":
                kind = self._class_name(member.child_by_field_name("type"))
                documented = re.search(r"@var\s+\\?([\w\\]+)", self._doc(member))
                for item in (c for c in member.named_children if c.type == "property_element"):
                    key = "->" + text(item.child_by_field_name("name")).lstrip("$")
                    self._type(scope, key, kind or (documented[1] if documented else ""))
                    value = self.string(item.child_by_field_name("default_value"), scope)
                    if value is not None:
                        scope.strings[key] = value
            elif member.type == "const_declaration":
                for item in (c for c in member.named_children if c.type == "const_element"):
                    value = self.string(item.named_children[-1], scope)
                    scope.strings["::" + text(item.named_children[0])] = value
        for member in members:
            if text(member.child_by_field_name("name")) == "__construct":
                inner = _Vars(scope)
                self._declare(member, inner)
                for key in (k for k in inner.types if k.startswith("->")):
                    scope.types[key] = inner.types[key]
                scope.collections.update(
                    {k: v for k, v in inner.collections.items() if k.startswith("->")}
                )
        for key in {
            self._key(n.child_by_field_name("left"))
            for n in walk(node) if n.type in ("assignment_expression", "augmented_assignment_expression")
        }:  # fmt: skip
            if key.startswith("->"):
                scope.strings.pop(key, None)  # assigned somewhere: the default says nothing
        if simple_parents & {"Migration", "AbstractMigration", "AbstractMigrate"}:
            framework = "laravel" if "Migration" in simple_parents else "doctrine"
            stem = PurePosixPath(self.ctx.path).name
            digits = re.match(r"(?:Version)?(\d[\d_]*\d)", stem)
            version = digits[1] if digits else None
            self.ctx.component(
                ComponentKind.MIGRATION, stem, node, framework, name or None, version=version
            )
            script = parse_php_migration(node, lambda n: self.string(n, scope), framework)
            self.ctx.migrations.append(
                MigrationFile(
                    path=self.ctx.path, tool=framework, version=version, language="php",
                    operations=script.operations,
                )
            )  # fmt: skip
        notes = self.attributes(node)
        for member in members:
            if member.type != "method_declaration":
                continue
            method = text(member.child_by_field_name("name"))
            symbol = f"{name}.{method}" if name else method
            if name:
                self.ctx.define(symbol, member)
            self._symfony_route(node, notes, member, symbol)
            if method == "handle" and "ShouldQueue" in simple_parents:
                self.ctx.component(ComponentKind.JOB, name, member, "laravel", symbol)
            handler = "AsMessageHandler" in {*notes, *self.attributes(member)}
            if (handler and method == "__invoke") or "AsMessageHandler" in self.attributes(member):
                self.ctx.component(ComponentKind.JOB, name, member, "symfony-messenger", symbol)
            self._body(member, name, symbol, _Vars(scope))

    # -- variables -----------------------------------------------------------------------
    def _type(self, scope: _Vars, key: str, name: str) -> None:
        name = _dotted(name)
        if key and name:
            self._known(name)
            scope.types[key] = name

    def _declare(self, node: Node, scope: _Vars) -> None:
        for child in walk(node):
            if child.type in ("simple_parameter", "property_promotion_parameter"):
                key = text(child.child_by_field_name("name")).lstrip("$")
                kind = self._class_name(child.child_by_field_name("type"))
                self._type(scope, key, kind)
                if child.type == "property_promotion_parameter":
                    self._type(scope, "->" + key, kind)
            elif child.type == "assignment_expression":
                self._assign(child, scope)
            elif child.type == "augmented_assignment_expression":
                scope.strings[self._key(child.child_by_field_name("left"))] = None

    def _assign(self, node: Node, scope: _Vars) -> None:
        key, right = self._key(node.child_by_field_name("left")), node.child_by_field_name("right")
        if not key or right is None:
            return
        value = self.string(right, scope)
        scope.strings[key] = None if key in scope.strings else value
        if right.type == "object_creation_expression":
            self._type(scope, key, self._class_name(right))
        elif right.type == "variable_name" and text(right).lstrip("$") in scope.types:
            scope.types[key] = scope.types[text(right).lstrip("$")]
        elif right.type in CALLS:
            root, chain = self._chain(right)
            if self._model(root) and chain[-1][0] in INSTANCE:
                scope.types[key] = root
            elif self._call_name(right) == "getRepository":
                entity = next((c for _, a in self._args(right) if (c := self._class_name(a))), "")
                scope.types[key] = "repository of " + entity.rsplit(".", 1)[-1]
        if (collection := self._collection(right, scope)) is not None:
            scope.collections[key] = collection

    def _model(self, name: str) -> Export | None:
        export = self._export(name) if name else None
        return export if export is not None and export.role == "model" else None

    # -- statements ----------------------------------------------------------------------
    def _body(self, node: Node, owner: str, symbol: str | None, scope: _Vars) -> None:
        self._declare(node, scope) if node is not self.root else self._declare_top(scope)
        stack = [c for c in reversed(node.children)]
        while stack:
            child = stack.pop()
            if child.type in CLASSES or child.type in ("anonymous_class", "function_definition"):
                continue  # has its own turn
            if child.type in CALLS:
                self._call(child, owner, symbol, scope)
            stack.extend(reversed(child.children))

    def _declare_top(self, scope: _Vars) -> None:
        for child in self.root.named_children:
            if child.type not in CLASSES and child.type != "function_definition":
                self._declare(child, scope)

    @staticmethod
    def _call_name(call: Node) -> str:
        field = "function" if call.type == "function_call_expression" else "name"
        return text(call.child_by_field_name(field)).lstrip("\\")

    def _chain(
        self, node: Node | None, scope: _Vars | None = None
    ) -> tuple[str, list[tuple[str, Node]]]:
        """``Order::where(..)->get()`` as (Order, [(where, call), (get, call)])."""
        chain: list[tuple[str, Node]] = []
        while node is not None and node.type in MEMBER_CALLS:
            chain.insert(0, (self._call_name(node), node))
            node = node.child_by_field_name("object")
        if node is None:
            return "", chain
        if node.type == "scoped_call_expression":
            chain.insert(0, (self._call_name(node), node))
            return _dotted(text(node.child_by_field_name("scope"))), chain
        if scope is not None and (key := self._key(node)):
            return scope.types.get(key, ""), chain
        if node.type in ("parenthesized_expression", "object_creation_expression"):
            return self._class_name(node), chain
        return "", chain

    def _sql(self, call: Node, symbol: str | None, scope: _Vars, how: str) -> bool:
        for _, arg in self._args(call)[:2]:
            query = self.string(arg, scope)
            if query is not None and how == "prepare()" and "$wpdb" in text(call):
                query = StringValue(_PLACEHOLDER.sub("?", query.value), query.dynamic)
            if query is not None and sqlmod.looks_like_sql(query.value):
                self.ctx.sql_facts(DETECTOR, call, symbol, query, how)
                return True
        return False

    def _call(self, call: Node, owner: str, symbol: str | None, scope: _Vars) -> None:
        name = self._call_name(call)
        args = self._args(call)
        if call.type == "function_call_expression":
            if name in SQL_FUNCTIONS:
                self._sql(call, symbol, scope, f"{name}()")
            elif name in ("dispatch", "dispatch_sync") and args:
                self._enqueue(call, self._class_name(args[0][1]), symbol)
            elif name in self.functions:
                self.ctx.call_site("calls", ("name", name), symbol, call)
            return
        if name in SQL_METHODS and self._sql(call, symbol, scope, f"{name}()"):
            return
        if self._store(call, name, args, symbol, scope):
            return
        parent = call.parent
        if parent is not None and parent.type in MEMBER_CALLS:
            held = parent.child_by_field_name("object")
            if held is not None and held.id == call.id:
                return  # judged once, at the end of the chain
        root, chain = self._chain(call, scope)
        if root in ("self", "static", "parent"):
            root = owner
        this = bool(chain) and text(chain[0][1].child_by_field_name("object")) == "$this"
        full = self._full(root) if root else ""
        facade = full.rsplit(".", 1)[-1]
        if facade == "Route" and "Symfony" not in full and not this:
            self._laravel_route(call, chain)
        elif facade in ("Schema", "DB", "Capsule", "Manager") and self._laravel_db(
            call, facade, chain, symbol
        ):
            return
        elif facade in (
            "App",
            "RouteCollectorProxy",
            "RouteCollectorProxyInterface",
        ) and self.ctx.uses("slim/slim"):
            self._slim_route(call, chain)
        elif not self._doctrine(call, chain, root, this, owner, symbol, scope):
            self._uses(call, chain, root, this, owner, symbol, scope)

    def _uses(
        self, call: Node, chain: list[tuple[str, Node]], root: str, this: bool, owner: str,
        symbol: str | None, scope: _Vars,
    ) -> None:  # fmt: skip
        """Eloquent models, then plain calls to scanned classes."""
        names = [n for n, _ in chain]
        if this and names:
            self.ctx.call_site("calls", ("member", owner, names[0]), symbol, call)
            root = owner
        if not root or not names:
            return
        export = self._model(root)
        if export is not None and export.package in ("eloquent", "laravel-mongodb"):
            single = this or chain[0][1].type != "scoped_call_expression"
            if (found := self._operation(names, single)) is not None:
                family = (
                    Family.DOCUMENT if export.package == "laravel-mongodb" else Family.RELATIONAL
                )
                model_fact(self.ctx, DETECTOR, call, symbol, export.package,
                           root.rsplit(".", 1)[-1], found[0], f"{root}::{found[1]}()", family)  # fmt: skip
        if this:
            return
        self._known(root)
        if names[0] in DISPATCH and chain[0][1].type == "scoped_call_expression":
            if root.rsplit(".", 1)[-1] == "Bus":
                args = self._args(chain[0][1])
                root = self._class_name(args[0][1]) if args else ""
            self._enqueue(call, root, symbol)
        else:
            self.ctx.call_site("calls", ("module", root, names[0]), symbol, call)

    def _enqueue(self, call: Node, job: str, symbol: str | None) -> None:
        if job:
            self._known(job)
            self.ctx.call_site("enqueues", ("module", job, "handle"), symbol, call)

    @staticmethod
    def _operation(chain: list[str], single: bool) -> tuple[Operation, str] | None:
        """As for Ruby: ``$order->lines()->delete()`` does not delete the order."""
        found: tuple[Operation, str] | None = None
        for name in chain:
            if name in QUERY_OPERATIONS:
                found = (QUERY_OPERATIONS[name], name)
                single = single or name in INSTANCE
            elif single:
                break
        return found

    # -- Redis and MongoDB ---------------------------------------------------------------
    def _collection(self, node: Node | None, scope: _Vars) -> StringValue | None:
        if node is None:
            return None
        if node.type in CALLS and self._call_name(node) in ("selectCollection", "getCollection"):
            args = self._args(node)
            return (self.string(args[-1][1], scope) if args else None) or StringValue(DYNAMIC, True)
        if (key := self._key(node)) and key in scope.collections:
            return scope.collections[key]
        if node.type in ACCESS and self.ctx.uses("mongodb/mongodb"):
            holder = node.child_by_field_name("object")  # $client->shop->orders, $db->orders
            root = holder
            while root is not None and root.type in ACCESS and not self._key(root):
                root = root.child_by_field_name("object")
            kind = scope.types.get(self._key(root), "").rsplit(".", 1)[-1]
            deep = holder is not None and root is not None and holder.id != root.id
            if kind == "Database" or (kind == "Client" and deep):
                return StringValue(text(node.child_by_field_name("name")))
        return None

    def _store(self, call: Node, name: str, args: Args, symbol: str | None, scope: _Vars) -> bool:
        receiver = call.child_by_field_name("object")
        if name in MONGO_OPERATIONS and (collection := self._collection(receiver, scope)):
            how = f"MongoDB collection {name}()"
            collection_fact(
                self.ctx, DETECTOR, call, symbol, collection, MONGO_OPERATIONS[name], how
            )
            return True
        operation = REDIS_OPERATIONS.get(name.lower())
        if operation is None or not args:
            return False
        if call.type == "scoped_call_expression":
            redis = self._full(text(call.child_by_field_name("scope"))).endswith("Facades.Redis")
        else:
            key = self._key(receiver)
            full = self._full(scope.types[key]) if key in scope.types else ""
            redis = full in ("Redis", "RedisCluster", "Predis.Client", "Predis.ClientInterface")
            redis = redis or (not full and key.lower().endswith("redis"))
        if not redis:
            return False
        key_fact(self.ctx, DETECTOR, call, symbol, self.string(args[0][1], scope), operation, f"Redis {name}()")  # fmt: skip
        return True

    # -- Laravel -------------------------------------------------------------------------
    def _laravel_db(
        self, call: Node, facade: str, chain: list[tuple[str, Node]], symbol: str | None
    ) -> bool:
        names = [n for n, _ in chain]
        at = next((i for i, n in enumerate(names) if n in SCHEMA), None)
        if facade != "Schema" and "schema" not in names:
            at = names.index("table") if "table" in names else None
            if at is None:
                return False
            self._query_builder(call, chain, at, symbol)
            return True
        if at is None:
            return False
        args = self._args(chain[at][1])
        table = self.string(args[0][1], _Vars()) if args else None
        if table is None or table.dynamic:
            return True
        fields = []
        for item in walk(args[-1][1]) if len(args) > 1 else []:
            if item.type in MEMBER_CALLS and self._call_name(item) not in NOT_COLUMNS:
                inner = self._args(item)
                column = self.string(inner[0][1], _Vars()) if inner else None
                if column is not None and self._key(item.child_by_field_name("object")):
                    fields.append(column.value)
        self.ctx.fact(
            DETECTOR, call, symbol,
            Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL,
                   fields=list(dict.fromkeys(fields))),
            DDL, Certainty.EXACT, f"Laravel Schema::{names[at]}()",
        )  # fmt: skip
        return True

    def _query_builder(
        self, call: Node, chain: list[tuple[str, Node]], at: int, symbol: str | None
    ) -> None:
        found = self._operation([n for n, _ in chain[at + 1 :]], False) or (R, "table")
        uses = [(chain[at][1], *found)]
        uses += [(node, R, name) for name, node in chain[at + 1 :] if name.lower().endswith("join")]
        for node, operation, name in uses:
            args = self._args(node)
            table = self.string(args[0][1], _Vars()) if args else None
            if table is None or table.dynamic:
                continue
            self.ctx.fact(
                DETECTOR, call, symbol,
                Target(kind=TargetKind.TABLE, name=re.split(r"\s+as\s+|\s", table.value, flags=re.I)[0],
                       family=Family.RELATIONAL, engine=self.ctx.engine_for(Family.RELATIONAL)),
                operation, Certainty.EXACT, f"Laravel query builder {name}()",
            )  # fmt: skip

    def _route_context(self, call: Node) -> tuple[str, str]:
        """(path prefix, controller) from the groups around a route."""
        prefix, controller = "", ""
        node = call.parent
        while node is not None:
            if node.type in CALLS and self._call_name(node) == "group":
                _, chain = self._chain(node)
                own = ""
                for name, step in chain:
                    args = self._args(step)
                    if name == "prefix" and args:
                        own += "/" + "".join(self._strings(args[0][1])).strip("/")
                    elif name == "controller" and args:
                        controller = controller or self._class_name(args[0][1])
                    elif (
                        name == "group" and args and args[0][1].type == "array_creation_expression"
                    ):
                        for key, value in self._array(args[0][1]):
                            if key is not None and self._strings(key) == ["prefix"]:
                                own += "/" + "".join(self._strings(value)).strip("/")
                    elif name == "group" and len(args) > 1:  # Slim: group("/x", function)
                        own += "/" + "".join(self._strings(args[0][1])).strip("/")
                prefix = own + prefix
            node = node.parent
        return prefix, controller

    def _laravel_route(self, call: Node, chain: list[tuple[str, Node]]) -> None:
        prefix, controller = self._route_context(call)
        for name, node in chain:
            args = self._args(node)
            if name == "prefix" and args and "group" not in [n for n, _ in chain]:
                prefix += "/" + "".join(self._strings(args[0][1])).strip("/")
            elif name == "controller" and args:
                controller = self._class_name(args[0][1]) or controller
            elif name in ("resource", "apiResource") and len(args) > 1:
                self._resource(node, name == "apiResource", chain, prefix)
            elif name in HTTP and len(args) > 1:
                methods = [name.upper()]
                if name == "match":
                    methods, args = [m.upper() for m in self._strings(args[0][1])], args[1:]
                elif name == "any":
                    methods = ["ANY"]
                path = "".join(self._strings(args[0][1]))
                if len(args) > 1:
                    self._endpoint(node, methods, f"{prefix}/{path.strip('/')}", args[1][1],
                                   controller, "laravel")  # fmt: skip

    def _slim_route(self, call: Node, chain: list[tuple[str, Node]]) -> None:
        prefix, _ = self._route_context(call)
        for name, node in chain:
            args = self._args(node)
            if name in HTTP and len(args) > 1:
                methods = [name.upper()]
                if name == "map":
                    methods, args = [m.upper() for m in self._strings(args[0][1])], args[1:]
                path = "".join(self._strings(args[0][1]))
                if len(args) > 1:
                    self._endpoint(
                        node, methods, f"{prefix}/{path.strip('/')}", args[1][1], "", "slim"
                    )

    def _endpoint(
        self, node: Node, methods: list[str], path: str, handler: Node, controller: str,
        framework: str,
    ) -> None:  # fmt: skip
        action = ""
        if handler.type == "array_creation_expression":
            items = [n for _, n in self._array(handler)]
            controller = self._class_name(items[0]) if items else ""
            action = "".join(self._strings(items[1])) if len(items) > 1 else ""
        elif found := self._class_name(handler):
            controller, action = found, "__invoke"
        elif named := self._strings(handler):  # 'OrderController@index', 'index'
            first, separator, last = re.sub(r"[:@]+", "@", named[0]).partition("@")
            controller, action = (_dotted(first), last) if separator else (controller, first)
        symbol = f"{controller}.{action}" if controller and action else None
        route = "/" + path.strip("/")
        place = node
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{'|'.join(methods)} {route}", node, framework, None, body=place,
            methods=methods, path=route, handler=symbol,
        )  # fmt: skip
        if symbol:
            self._known(controller)
            self.ctx.call_site("calls", ("module", controller, action), None, node)

    def _resource(self, node: Node, api: bool, chain: list[tuple[str, Node]], prefix: str) -> None:
        args = self._args(node)
        name = "".join(self._strings(args[0][1])).strip("/")
        controller = self._class_name(args[1][1])
        if not name or not controller:
            return
        limits = {n: self._strings(a[0][1]) for n, c in chain if n in ("only", "except") and (a := self._args(c))}  # fmt: skip
        parts = name.split(".")  # photos.comments: nested
        path = "/".join(f"{p}/{{{self._singular(p)}}}" for p in parts[:-1])
        base = f"{prefix}/{path}/{parts[-1]}".replace("//", "/")
        parameter = "{" + self._singular(parts[-1]) + "}"
        self._known(controller)
        step = 0
        for action, method, suffix in RESOURCE_ACTIONS:
            if (api and action in ("create", "edit")) or action in limits.get("except", []):
                continue
            if "only" in limits and action not in limits["only"]:
                continue
            at = min(node.start_byte + step, node.end_byte - 1)
            place = Span(at, at + 1, node.start_point, node.start_point)
            route = "/" + (base + suffix.replace("{}", parameter)).strip("/")
            self.ctx.component(
                ComponentKind.ENDPOINT, f"{method} {route}", node, "laravel", None, body=place,
                methods=[method], path=route, handler=f"{controller}.{action}",
            )  # fmt: skip
            self.ctx.call_site("calls", ("module", controller, action), None, place)
            step += 1

    @staticmethod
    def _singular(name: str) -> str:
        name = name.replace("-", "_").rsplit("/", 1)[-1]
        if name.endswith("ies"):
            return name[:-3] + "y"
        return name.removesuffix("s") if not name.endswith("ss") else name

    # -- Symfony and Doctrine ------------------------------------------------------------
    def _symfony_route(self, node: Node, outer: dict[str, Args], member: Node, symbol: str) -> None:
        notes = self.attributes(member)
        doc = re.search(r"@Route" + _DOC_NAME + r"([^\n]*)", self._doc(member))
        if "Route" not in notes and not doc:
            return
        above = re.search(r"@Route" + _DOC_NAME, self._doc(node))
        prefix = "".join(self._strings(self._attribute(outer, "Route", "path", ""))) or (
            above[1] if above else ""
        )
        if doc and "Route" not in notes:
            path, methods = doc[1], re.findall(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD)\b", doc[2])
        else:
            path = "".join(self._strings(self._attribute(notes, "Route", "path", "")))
            methods = [m.upper() for m in self._strings(self._attribute(notes, "Route", "methods"))]
        methods = methods or ["ANY"]
        route = "/" + "/".join(p.strip("/") for p in (prefix, path) if p.strip("/"))
        self.ctx.component(
            ComponentKind.ENDPOINT, f"{'|'.join(methods)} {route}", member, "symfony", symbol,
            methods=methods, path=route, handler=symbol,
        )  # fmt: skip

    def _entity_fact(
        self, call: Node, symbol: str | None, entity: str, operation: Operation, how: str
    ) -> None:
        model_fact(
            self.ctx, DETECTOR, call, symbol, "doctrine", entity.rsplit(".", 1)[-1], operation, how
        )

    def _doctrine(
        self, call: Node, chain: list[tuple[str, Node]], root: str, this: bool, owner: str,
        symbol: str | None, scope: _Vars,
    ) -> bool:  # fmt: skip
        names = [n for n, _ in chain]
        simple = root.rsplit(".", 1)[-1]
        last_args = self._args(call)
        manager = simple in MANAGERS or (len(names) > 1 and names[-2] in MANAGER_CALLS)
        if "createQuery" in names:
            args = self._args(chain[names.index("createQuery")][1])
            query = self.string(args[0][1], scope) if args else None
            for verb, entity in _DQL.findall(query.value) if query else []:
                operation = {"u": W, "d": D}.get(verb[0].lower(), R)
                self._entity_fact(call, symbol, _dotted(entity), operation, "Doctrine DQL query")
            return True
        if manager and names[-1] in ("persist", "remove", "find", "getReference") and last_args:
            value = last_args[0][1]
            entity = self._class_name(value) or scope.types.get(self._key(value), "")
            operation = {"persist": W, "remove": D}.get(names[-1], R)
            if entity and self._model(entity):
                self._entity_fact(call, symbol, entity, operation, f"EntityManager.{names[-1]}()")
            return True
        if (
            names
            and names[0] in ("insert", "update", "delete")
            and simple == "Connection"
            and last_args
        ):
            table = self.string(last_args[0][1], scope)
            if table is not None and not table.dynamic:
                self.ctx.fact(
                    DETECTOR, call, symbol,
                    Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL),
                    D if names[0] == "delete" else W, Certainty.EXACT, f"DBAL Connection.{names[0]}()",
                )  # fmt: skip
            return True
        if "createQueryBuilder" in names and "from" in names:
            args = self._args(chain[names.index("from")][1])
            entity = self._class_name(args[0][1]) if args else ""
            table = self.string(args[0][1], scope) if args else None
            if entity:
                self._entity_fact(call, symbol, entity, R, "Doctrine query builder")
                return True
            if table is not None and not table.dynamic and simple == "Connection":
                self.ctx.fact(
                    DETECTOR, call, symbol,
                    Target(kind=TargetKind.TABLE, name=table.value, family=Family.RELATIONAL),
                    R, Certainty.EXACT, "DBAL query builder from()",
                )  # fmt: skip
                return True
        return self._repository(call, chain, root, this, owner, symbol, scope)

    def _repository(
        self, call: Node, chain: list[tuple[str, Node]], root: str, this: bool, owner: str,
        symbol: str | None, scope: _Vars,
    ) -> bool:  # fmt: skip
        names = [n for n, _ in chain]
        entity, rest = "", names
        if "getRepository" in names[:-1]:
            at = names.index("getRepository")
            args = self._args(chain[at][1])
            entity, rest = self._class_name(args[0][1]) if args else "", names[at + 1 :]
        elif root.startswith("repository of "):
            entity = root.removeprefix("repository of ")
        else:
            export = self._export(owner if this else root) if (this or root) else None
            if export is not None and export.role == "repository":
                entity = export.value or ""
        if not entity or not rest or not REPOSITORY_READ.match(rest[0]):
            return False
        operation = D if "delete" in rest else W if "update" in rest else R
        source = owner if this else root
        own = self.ctx.definitions if this else {}
        if f"{owner}.{rest[0]}" in own or (source and not this and self._custom(rest[0])):
            return False  # its own finder: followed as a call
        self._entity_fact(call, symbol, entity, operation, f"Doctrine repository {rest[0]}()")
        return True

    @staticmethod
    def _custom(name: str) -> bool:
        return not re.match(r"^(find|findAll|findBy|findOneBy|findOneBy[A-Z]\w*|findBy[A-Z]\w*|count|matching|createQueryBuilder)$", name)  # fmt: skip


def detect(ctx: FileContext, root: Node) -> None:
    PhpDetector(ctx, root).run()
