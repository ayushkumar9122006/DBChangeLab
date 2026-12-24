"""Read Alembic and Django migrations from their syntax tree (never imported or executed)."""

from __future__ import annotations

import ast
import warnings
from pathlib import PurePosixPath
from typing import Any

from dbchangelab_analysis.migrations.lexer import statements
from dbchangelab_analysis.migrations.model import (
    DefaultKind,
    MigrationOperation,
    OpKind,
    Script,
)
from dbchangelab_analysis.migrations.sql import classify_default, parse_sql_script

SA_TYPES = {
    "integer": "integer", "int": "integer", "biginteger": "bigint", "bigint": "bigint",
    "smallinteger": "smallint", "smallint": "smallint", "string": "varchar",
    "unicode": "varchar", "varchar": "varchar", "char": "char", "text": "text",
    "unicodetext": "text", "boolean": "boolean", "float": "double precision",
    "double": "double precision", "numeric": "numeric", "decimal": "numeric",
    "datetime": "timestamp", "timestamp": "timestamp", "date": "date", "time": "time",
    "uuid": "uuid", "json": "json", "jsonb": "jsonb", "largebinary": "bytea",
}  # fmt: skip


def _literal(node: ast.expr | None) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_literal(e) for e in node.elts]
    if isinstance(node, ast.Call) and _dotted(node.func) in ("op.f", "text", "sa.text"):
        return _literal(node.args[0]) if node.args else None
    return None


def _str(node: ast.expr | None) -> str | None:
    value = _literal(node)
    return value if isinstance(value, str) else None


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return f"{_dotted(node.value)}.{node.attr}"
    return ""


def _leaf(node: ast.expr) -> str:
    return _dotted(node.func if isinstance(node, ast.Call) else node).rsplit(".", 1)[-1]


def _kw(call: ast.Call) -> dict[str, ast.expr]:
    return {k.arg: k.value for k in call.keywords if k.arg}


def sa_type(node: ast.expr | None) -> str | None:
    if node is None:
        return None
    name = _leaf(node)
    if not name:
        return None
    base = SA_TYPES.get(name.lower(), name.lower())
    if isinstance(node, ast.Call):
        if base == "timestamp" and _literal(_kw(node).get("timezone")) is True:
            return "timestamptz"
        args = [a for a in (_literal(x) for x in node.args) if isinstance(a, int)]
        length = _literal(_kw(node).get("length"))
        if not args and isinstance(length, int):
            args = [length]
        if not args and base == "numeric":
            args = [
                v for k in ("precision", "scale")
                if isinstance(v := _literal(_kw(node).get(k)), int)
            ]  # fmt: skip
        if args and base in ("varchar", "char", "numeric"):
            return f"{base}({','.join(map(str, args))})"
    return base


def _server_default(node: ast.expr | None) -> DefaultKind | None:
    if node is None:
        return None
    if isinstance(node, ast.Constant):
        if node.value is None or node.value is False:
            return None
        return "constant"
    text = _str(node)
    if text is None and isinstance(node, ast.Call):
        # func.now(), sa.func.gen_random_uuid()
        text = f"{_leaf(node)}()"
    if text is None:
        return "expression"
    found = statements(text)
    return classify_default(found[0]) if found else "constant"


class _Alembic:
    def __init__(self) -> None:
        self.ops: list[MigrationOperation] = []
        self.batch: dict[str, tuple[str, str | None]] = {}  # name -> (table, schema)
        self.helpers: set[str] = set()

    def add(self, kind: OpKind, node: ast.AST, ctx: dict[str, Any], **fields: Any) -> None:
        self.ops.append(
            MigrationOperation(kind=kind, line=getattr(node, "lineno", 1), **ctx, **fields)
        )

    def opaque(self, node: ast.AST, ctx: dict[str, Any], note: str, **fields: Any) -> None:
        self.add(OpKind.OPAQUE, node, ctx, note=note, **fields)

    # -- statements ---------------------------------------------------------------------
    def walk(self, body: list[ast.stmt], ctx: dict[str, Any]) -> None:
        for stmt in body:
            if isinstance(stmt, ast.With):
                inner = dict(ctx)
                for item in stmt.items:
                    expr = item.context_expr
                    if not isinstance(expr, ast.Call):
                        continue
                    if _dotted(expr.func) == "op.batch_alter_table" and expr.args:
                        table = _str(expr.args[0])
                        if table and isinstance(item.optional_vars, ast.Name):
                            schema = _str(_kw(expr).get("schema"))
                            self.batch[item.optional_vars.id] = (table, schema)
                    elif _leaf(expr) == "autocommit_block":
                        inner["in_transaction"] = False
                self.walk(stmt.body, inner)
            elif isinstance(stmt, (ast.If, ast.For, ast.While, ast.Try)):
                inner = {**ctx, "conditional": True}
                self.walk(stmt.body, inner)
                self.walk(stmt.orelse, inner)
                if isinstance(stmt, ast.Try):
                    for handler in stmt.handlers:
                        self.walk(handler.body, inner)
                    self.walk(stmt.finalbody, ctx)
            elif isinstance(stmt, (ast.Expr, ast.Assign, ast.AnnAssign, ast.Return)):
                value = stmt.value
                if isinstance(value, ast.Await):
                    value = value.value
                if isinstance(value, ast.Call):
                    self.call(value, ctx, bare=isinstance(stmt, ast.Expr))
            elif not isinstance(stmt, (ast.Pass, ast.Import, ast.ImportFrom)):
                self.opaque(stmt, ctx, f"{type(stmt).__name__} statement in upgrade()")

    def call(self, call: ast.Call, ctx: dict[str, Any], bare: bool) -> None:
        if isinstance(call.func, ast.Attribute):
            owner = _dotted(call.func.value)
            method = call.func.attr
            if owner == "op" or owner in self.batch:
                self.operation(call, ctx, method, self.batch.get(owner))
                return
            if method in ("execute", "exec_driver_sql") and call.args:
                self.sql(call, ctx)
                return
        name = _dotted(call.func)
        if name in self.helpers:
            self.opaque(call, ctx, f"calls the function {name}(), which is not followed")
        elif bare and name not in ("print", "logger.info", "log.info", "logging.info"):
            self.opaque(call, ctx, f"call to {name or 'an expression'}() is not understood")

    def sql(self, call: ast.Call, ctx: dict[str, Any]) -> None:
        text = _str(call.args[0])
        if text is None:
            self.opaque(call, ctx, "SQL is built at runtime")
            return
        script = parse_sql_script(text)
        for op in script.operations:
            op.line = call.lineno + op.line - 1
            op.in_transaction = ctx.get("in_transaction")
            op.conditional = ctx.get("conditional", False)
            self.ops.append(op)

    # -- op.* ---------------------------------------------------------------------------
    def operation(
        self,
        call: ast.Call,
        ctx: dict[str, Any],
        method: str,
        batch: tuple[str, str | None] | None,
    ) -> None:
        args = list(call.args)
        kw = _kw(call)
        if method == "execute":
            self.sql(call, ctx)
            return
        if method in ("get_bind", "get_context", "f", "inline_literal", "invoke"):
            return

        def arg(index: int, *names: str) -> ast.expr | None:
            for name in names:
                if name in kw:
                    return kw[name]
            return args[index] if index < len(args) else None

        def qualified(table: str | None, schema_kw: str = "schema") -> str | None:
            schema = _str(kw.get(schema_kw)) or (batch[1] if batch else None)
            return f"{schema}.{table}" if schema and table else table

        def required(value: str | None) -> str:
            if value is None:
                raise ValueError("a name is not a literal")
            return value

        # In a batch block the table is implicit and positional arguments shift left.
        def table_at(index: int, *names: str) -> str:
            if batch:
                return required(qualified(batch[0]))
            return required(qualified(_str(arg(index, *names))))

        shift = 1 if batch else 0

        try:
            if method == "create_table":
                table = required(qualified(_str(arg(0, "table_name"))))
                columns, ref = [], None
                for a in args[1:]:
                    if isinstance(a, ast.Call) and _leaf(a) == "Column" and a.args:
                        columns.append(required(_str(a.args[0])))
                    for sub in ast.walk(a):
                        if isinstance(sub, ast.Call) and _leaf(sub) == "ForeignKey" and sub.args:
                            ref = (_str(sub.args[0]) or "").rsplit(".", 1)[0] or None
                self.add(OpKind.CREATE_TABLE, call, ctx, table=table, columns=columns,
                         ref_table=ref)  # fmt: skip
            elif method == "drop_table":
                self.add(OpKind.DROP_TABLE, call, ctx,
                         table=required(qualified(_str(arg(0, "table_name")))))  # fmt: skip
            elif method == "rename_table":
                self.add(OpKind.RENAME_TABLE, call, ctx,
                         table=required(qualified(_str(arg(0, "old_table_name")))),
                         new_name=required(_str(arg(1, "new_table_name"))))  # fmt: skip
            elif method == "add_column":
                self.add_column(call, ctx, table_at(0, "table_name"), arg(1 - shift, "column"))
            elif method == "drop_column":
                self.add(OpKind.DROP_COLUMN, call, ctx, table=table_at(0, "table_name"),
                         column=required(_str(arg(1 - shift, "column_name"))))  # fmt: skip
            elif method == "alter_column":
                self.alter_column(
                    call, ctx, table_at(0, "table_name"),
                    required(_str(arg(1 - shift, "column_name"))), kw,
                )  # fmt: skip
            elif method == "create_index":
                columns_node = arg(2 - shift, "columns")
                literal = _literal(columns_node)
                columns = [c for c in literal if isinstance(c, str)] if isinstance(
                    literal, list) else []  # fmt: skip
                self.add(OpKind.CREATE_INDEX, call, ctx, name=_str(arg(0, "index_name")),
                         table=table_at(1, "table_name"), columns=columns,
                         unique=_literal(kw.get("unique")) is True,
                         concurrently=_literal(kw.get("postgresql_concurrently")) is True)  # fmt: skip
            elif method == "drop_index":
                table_node = arg(1, "table_name")
                on = batch[0] if batch else _str(table_node)
                self.add(OpKind.DROP_INDEX, call, ctx,
                         name=required(_str(arg(0, "index_name"))), table=qualified(on),
                         concurrently=_literal(kw.get("postgresql_concurrently")) is True)  # fmt: skip
            elif method == "create_foreign_key":
                source = table_at(1, "source_table")
                columns = _literal(arg(3 - shift, "local_cols"))
                self.add(OpKind.ADD_CONSTRAINT, call, ctx, constraint="foreign_key",
                         name=_str(arg(0, "constraint_name")), table=source,
                         ref_table=required(qualified(_str(arg(2 - shift, "referent_table")),
                                                      "referent_schema")),
                         columns=columns if isinstance(columns, list) else [],
                         not_valid=_literal(kw.get("postgresql_not_valid")) is True)  # fmt: skip
            elif method in ("create_unique_constraint", "create_primary_key"):
                columns = _literal(arg(2 - shift, "columns"))
                self.add(OpKind.ADD_CONSTRAINT, call, ctx,
                         constraint="unique" if "unique" in method else "primary_key",
                         name=_str(arg(0, "constraint_name", "name")),
                         table=table_at(1, "table_name"),
                         columns=columns if isinstance(columns, list) else [])  # fmt: skip
            elif method == "create_check_constraint":
                self.add(OpKind.ADD_CONSTRAINT, call, ctx, constraint="check",
                         name=_str(arg(0, "constraint_name", "name")),
                         table=table_at(1, "table_name"),
                         not_valid=_literal(kw.get("postgresql_not_valid")) is True)  # fmt: skip
            elif method == "drop_constraint":
                kinds = {"foreignkey": "foreign_key", "primary": "primary_key",
                         "unique": "unique", "check": "check"}  # fmt: skip
                self.add(OpKind.DROP_CONSTRAINT, call, ctx,
                         name=required(_str(arg(0, "constraint_name"))),
                         table=table_at(1, "table_name"),
                         constraint=kinds.get(_str(arg(2 - shift, "type_")) or "", "unknown"))  # fmt: skip
            elif method == "bulk_insert":
                target = args[0] if args else None
                name = None
                if isinstance(target, ast.Call) and target.args:
                    name = _str(target.args[0])
                self.add(OpKind.DATA_INSERT, call, ctx, table=name)
            else:
                self.opaque(call, ctx, f"op.{method}() is not understood")
        except ValueError:
            self.opaque(call, ctx, f"op.{method}() with names built at runtime")

    def add_column(
        self, call: ast.Call, ctx: dict[str, Any], table: str, column: ast.expr | None
    ) -> None:
        if not (isinstance(column, ast.Call) and column.args):
            raise ValueError("column is not a literal")
        name = _str(column.args[0])
        if name is None:
            raise ValueError("column name is not a literal")
        kw = _kw(column)
        primary = _literal(kw.get("primary_key")) is True
        types = [a for a in column.args[1:] if _leaf(a) not in ("ForeignKey", "Identity")]
        ref = next(
            (a for a in column.args[1:] if isinstance(a, ast.Call) and _leaf(a) == "ForeignKey"),
            None,
        )
        self.add(
            OpKind.ADD_COLUMN, call, ctx, table=table, column=name,
            type=sa_type(types[0] if types else kw.get("type_")),
            nullable=_literal(kw.get("nullable")) is not False and not primary,
            default=_server_default(kw.get("server_default")),
            unique=_literal(kw.get("unique")) is True,
            constraint="primary_key" if primary else None,
            generated="identity" if any(_leaf(a) == "Identity" for a in column.args[1:]) else None,
            ref_table=(_str(ref.args[0]) or "").rsplit(".", 1)[0] or None
            if ref is not None and ref.args else None,
        )  # fmt: skip

    def alter_column(
        self,
        call: ast.Call,
        ctx: dict[str, Any],
        table: str,
        column: str,
        kw: dict[str, ast.expr],
    ) -> None:
        before = len(self.ops)
        if "type_" in kw:
            self.add(OpKind.ALTER_COLUMN_TYPE, call, ctx, table=table, column=column,
                     type=sa_type(kw["type_"]),
                     using_expression="postgresql_using" in kw)  # fmt: skip
        nullable = _literal(kw.get("nullable"))
        if nullable is False:
            self.add(OpKind.SET_NOT_NULL, call, ctx, table=table, column=column, nullable=False)
        elif nullable is True:
            self.add(OpKind.DROP_NOT_NULL, call, ctx, table=table, column=column, nullable=True)
        if "server_default" in kw:
            kind = _server_default(kw["server_default"])
            self.add(OpKind.SET_DEFAULT if kind else OpKind.DROP_DEFAULT, call, ctx,
                     table=table, column=column, default=kind)  # fmt: skip
        renamed = _str(kw.get("new_column_name"))
        if renamed:
            self.add(OpKind.RENAME_COLUMN, call, ctx, table=table, column=column,
                     new_name=renamed)  # fmt: skip
        if len(self.ops) == before:
            self.add(OpKind.METADATA, call, ctx, table=table, column=column)


def _assigned(tree: ast.Module, name: str) -> ast.expr | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == name for t in node.targets):
                return node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name:
                return node.value
    return None


def _strings(value: Any) -> list[str]:
    values = value if isinstance(value, list) else [value]
    return [v for v in values if isinstance(v, str)]


def _alembic(tree: ast.Module) -> Script:
    reader = _Alembic()
    functions = {
        n.name: n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    reader.helpers = set(functions) - {"upgrade", "downgrade"}
    upgrade = functions.get("upgrade")
    if upgrade is not None:
        reader.walk(upgrade.body, {"in_transaction": True, "conditional": False})
    revision = _str(_assigned(tree, "revision"))
    return Script(
        operations=reader.ops,
        revision=revision,
        parents=_strings(_literal(_assigned(tree, "down_revision"))),
    )


# -- Django ------------------------------------------------------------------------------
DJANGO_TYPES = {
    "AutoField": "integer", "BigAutoField": "bigint", "IntegerField": "integer",
    "BigIntegerField": "bigint", "SmallIntegerField": "smallint",
    "PositiveIntegerField": "integer", "BooleanField": "boolean", "TextField": "text",
    "CharField": "varchar", "EmailField": "varchar", "SlugField": "varchar",
    "URLField": "varchar", "DateTimeField": "timestamptz", "DateField": "date",
    "UUIDField": "uuid", "JSONField": "jsonb", "DecimalField": "numeric",
    "FloatField": "double precision", "ForeignKey": "bigint", "OneToOneField": "bigint",
}  # fmt: skip


def _django_field(node: ast.expr | None) -> dict[str, Any]:
    if not isinstance(node, ast.Call):
        return {}
    name = _leaf(node)
    kw = _kw(node)
    base = DJANGO_TYPES.get(name)
    if base == "varchar":
        length = _literal(kw.get("max_length"))
        default_length = {"EmailField": 254, "SlugField": 50, "URLField": 200}.get(name)
        length = length if isinstance(length, int) else default_length
        base = f"varchar({length})" if length else base
    elif base == "numeric":
        digits, places = _literal(kw.get("max_digits")), _literal(kw.get("decimal_places"))
        if isinstance(digits, int) and isinstance(places, int):
            base = f"numeric({digits},{places})"
    return {
        "type": base,
        "nullable": _literal(kw.get("null")) is True,
        "unique": _literal(kw.get("unique")) is True,
        "default": _server_default(kw.get("db_default")),
        "relation": name in ("ForeignKey", "OneToOneField"),
        "many": name == "ManyToManyField",
    }


def _django(tree: ast.Module, path: str) -> Script:
    migration = next(
        (n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Migration"), None
    )
    parts = PurePosixPath(path).parts
    app = parts[-3] if len(parts) >= 3 else None
    script = Script(revision=f"{app}.{PurePosixPath(path).stem}")
    if migration is None:
        return script
    values = {
        t.id: n.value
        for n in migration.body
        if isinstance(n, ast.Assign)
        for t in n.targets
        if isinstance(t, ast.Name)
    }
    dependencies = _literal(values.get("dependencies"))
    for dep in dependencies if isinstance(dependencies, list) else []:
        if isinstance(dep, list) and len(dep) == 2 and all(isinstance(d, str) for d in dep):
            script.parents.append(f"{dep[0]}.{dep[1]}")
    atomic = _literal(values.get("atomic")) is not False
    operations = values.get("operations")
    if not isinstance(operations, ast.List):
        script.operations.append(
            MigrationOperation(kind=OpKind.OPAQUE, note="operations is not a literal list")
        )
        return script

    def table(model: str | None) -> str | None:
        return f"{app}_{model.lower()}" if app and model else None

    for call in operations.elts:
        line = getattr(call, "lineno", 1)

        def add(kind: OpKind, line: int = line, **fields: Any) -> None:
            script.operations.append(
                MigrationOperation(
                    kind=kind, line=line, in_transaction=atomic, inferred=True, **fields
                )
            )

        if not isinstance(call, ast.Call):
            add(OpKind.OPAQUE, note="an operation is not a literal call")
            continue
        method, kw = _leaf(call), _kw(call)

        def arg(
            index: int, name: str, call: ast.Call = call, kw: dict[str, ast.expr] = kw
        ) -> ast.expr | None:
            return kw.get(name, call.args[index] if index < len(call.args) else None)

        model = _str(arg(0, "model_name"))
        if method in ("CreateModel", "DeleteModel"):
            name = table(_str(arg(0, "name")))
            options = _literal_dict(arg(2, "options"))
            name = options.get("db_table", name)
            if name is None:
                add(OpKind.OPAQUE, note=f"{method} without a literal model name")
                continue
            add(OpKind.CREATE_TABLE if method == "CreateModel" else OpKind.DROP_TABLE,
                table=name)  # fmt: skip
        elif method == "RenameModel":
            old, new = table(_str(arg(0, "old_name"))), table(_str(arg(1, "new_name")))
            if old and new:
                add(OpKind.RENAME_TABLE, table=old, new_name=new)
            else:
                add(OpKind.OPAQUE, note="RenameModel without literal names")
        elif method in ("AddField", "RemoveField", "AlterField"):
            field_name = _str(arg(1, "name"))
            field = _django_field(arg(2, "field"))
            target = table(model)
            if not field_name or not target or field.get("many"):
                add(OpKind.OPAQUE, note=f"{method}: the column cannot be determined")
                continue
            column = f"{field_name}_id" if field.get("relation") else field_name
            if method == "RemoveField":
                add(OpKind.DROP_COLUMN, table=target, column=column,
                    note="A foreign-key field's column ends in _id")  # fmt: skip
                continue
            add(OpKind.ADD_COLUMN if method == "AddField" else OpKind.ALTER_COLUMN,
                table=target, column=column, type=field.get("type"),
                nullable=field.get("nullable"), unique=field.get("unique", False),
                default=field.get("default"))  # fmt: skip
        elif method == "RenameField":
            old, new = _str(arg(1, "old_name")), _str(arg(2, "new_name"))
            target = table(model)
            if old and new and target:
                add(OpKind.RENAME_COLUMN, table=target, column=old, new_name=new)
            else:
                add(OpKind.OPAQUE, note="RenameField without literal names")
        elif method == "RunSQL":
            sql = _str(arg(0, "sql"))
            if sql is None:
                add(OpKind.OPAQUE, note="RunSQL with SQL that is not a literal string")
                continue
            for op in parse_sql_script(sql, in_transaction=atomic).operations:
                op.line = line
                script.operations.append(op)
        elif method == "RunPython":
            add(OpKind.OPAQUE, note="RunPython: Python data migration code is not analysed")
        else:
            add(OpKind.OPAQUE, note=f"{method} is not understood")
    return script


def _literal_dict(node: ast.expr | None) -> dict[str, str]:
    if not isinstance(node, ast.Dict):
        return {}
    return {
        k: v
        for key, value in zip(node.keys, node.values, strict=True)
        if (k := _str(key)) is not None and (v := _str(value)) is not None
    }


def parse_python_migration(source: str, path: str, tool: str) -> Script:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            tree = ast.parse(source)
        return _alembic(tree) if tool == "alembic" else _django(tree, path)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
        return Script(
            operations=[
                MigrationOperation(
                    kind=OpKind.OPAQUE, note=f"the file could not be parsed ({type(exc).__name__})"
                )
            ]
        )
