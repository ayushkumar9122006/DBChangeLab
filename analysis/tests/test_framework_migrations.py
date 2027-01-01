"""Rails, Laravel and Entity Framework migrations compared with what the frameworks do.

``frameworks/<name>/<engine>.sql`` is the SQL the real framework sent for the migrations next to
it (recorded with the capture scripts there). Reading the migration's code must give the same
operations as reading that SQL.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from dbchangelab_analysis.migrations import MigrationOperation, parse_sql_script
from dbchangelab_analysis.model import MigrationFile
from tests.helpers import scan

ROOT = Path(__file__).parent / "frameworks"
ALIASES = {
    "character varying": "varchar", "character": "char", "decimal": "numeric", "int": "integer",
    "float": "double precision", "double": "double precision", "int unsigned": "integer unsigned", "bool": "boolean", "float8": "double precision",
    "int8": "bigint", "int4": "integer", "int2": "smallint",
    "timestamp with time zone": "timestamptz", "timestamp without time zone": "timestamp",
}  # fmt: skip
SERIAL = {"bigserial": "bigint", "serial": "integer"}
FIELDS = (
    "kind", "table", "column", "new_name", "name", "type", "nullable", "default", "generated",
    "constraint", "ref_table", "unique", "concurrently", "not_valid", "cascade", "has_where",
)  # fmt: skip


def normal_type(text: str | None) -> str | None:
    if text is None:
        return None
    base, args, rest = re.fullmatch(r"([^(\[]+)(\([^)]*\))?(.*)", text.lower()).groups()  # type: ignore[union-attr]
    base = (base.strip() + rest.replace("[]", "")).replace("time without time zone", "time")
    base = base.replace("stamp without time zone", "stamp").strip()
    args = "" if base == "float" else args  # float(53)
    return (
        ALIASES.get(base, SERIAL.get(base, base))
        + (args or "").replace(" ", "")
        + ("[]" if "[]" in rest else "")
    )


def facts(op: MigrationOperation, engine: str) -> dict[str, Any]:
    values = {f: getattr(op, f) for f in FIELDS}
    values["kind"] = op.kind.value
    if engine != "postgresql" and op.type_mysql:
        values["type"] = op.type_mysql
    values["type"] = normal_type(values["type"])
    if engine == "mysql" and values["type"] == "numeric":
        values["type"] = "numeric(10,0)"  # what MySQL makes of it
    values["columns"] = list(op.columns)
    if values["default"] == "null":
        values["default"] = None
    if op.kind.value == "add_column" and op.nullable is None:
        values["nullable"] = True
    if op.kind.value in ("drop_index", "alter_object"):
        values["table"] = None  # the SQL does not say which table an index belongs to
        values["name"] = (op.name or "").rsplit(".", 1)[-1]
    if op.kind.value == "validate_constraint":
        values["constraint"] = None
    if op.kind.value == "drop_constraint":
        values["constraint"] = None  # nor what kind a constraint is
    if op.kind.value == "create_table":
        values["ref_table"] = None  # the SQL reader keeps the last one, the others the first
        values["columns"].sort()
    return {k: v for k, v in values.items() if v not in (None, [], False)}


CHANGES = ("drop_default", "set_default", "drop_not_null", "set_not_null", "alter_column_type")


def folded(given: list[dict[str, Any]], engine: str) -> list[dict[str, Any]]:
    """Knex and Sequelize redefine a column with one call, which PostgreSQL gets as several
    statements. MySQL writes a unique constraint and a unique index the same way."""
    out: list[dict[str, Any]] = []
    for stated in given:
        op = dict(stated)
        if "table" in op:
            op["table"] = op["table"].removeprefix("public.")
        if engine == "mysql" and op.get("constraint") == "unique":
            del op["constraint"]
            op |= {"kind": "create_index", "unique": True}
        if op["kind"] in CHANGES:
            last = out[-1] if out else {}
            if (last.get("kind"), last.get("table"), last.get("column")) != (
                "alter_column", op["table"], op["column"]
            ):  # fmt: skip
                last = {"kind": "alter_column", "table": op["table"], "column": op["column"]}
                out.append(last)
            last |= {k: v for k, v in op.items() if k in ("type", "default", "nullable")}
            if op["kind"] == "set_not_null":
                last.pop("nullable", None)
            continue
        out.append(op)
    return out


def without_bookkeeping(sql: str) -> str:
    """What the framework adds around a migration, and Laravel's reset of properties the
    column never had."""
    sql = re.sub(
        r"DO \$EF\$.*?CREATE SCHEMA (\w+);.*?\$EF\$;", r"CREATE SCHEMA \1;", sql, flags=re.S
    )
    sql = re.sub(r"(CREATE TABLE IF NOT EXISTS|INSERT INTO) \"__EFMigrationsHistory\".*?;", "", sql,
                 flags=re.S)  # fmt: skip
    sql = re.sub(r"^(START TRANSACTION|COMMIT);|SELECT setval\(.*?false\);", "", sql,
                 flags=re.S | re.M)  # fmt: skip
    sql = re.sub(r', alter column "\w+" drop identity if exists', "", sql)
    return re.sub(r"^comment on column .*? is NULL;", "", sql, flags=re.M)


def recorded(framework: str, engine: str) -> dict[str, list[dict[str, Any]]]:
    text = (ROOT / framework / f"{engine}.sql").read_text()
    parts = re.split(r"^-- file: (.+)$", text, flags=re.M)[1:]
    return {
        name: [facts(op, engine) for op in parse_sql_script(without_bookkeeping(sql)).operations]
        for name, sql in zip(parts[::2], parts[1::2], strict=True)
    }


def migrations(tmp_path: Path, framework: str, suffix: str) -> list[MigrationFile]:
    files = {
        f"{'src/migrations' if suffix[-1] == 's' and suffix != '.cs' else 'db/migrate'}/{p.name}": p.read_text()
        for p in (ROOT / framework).glob(f"*{suffix}")
    }
    return scan(tmp_path, files).migrations


@pytest.mark.parametrize(("framework", "suffix", "engine"), [
        ("rails", ".rb", "postgresql"), ("rails-mysql", ".rb", "mysql"),
        ("laravel", ".php", "postgresql"), ("laravel-mysql", ".php", "mysql"),
        ("efcore", ".cs", "postgresql"),
        ("knex", "s", "postgresql"), ("knex-mysql", ".js", "mysql"),
        ("sequelize", ".js", "postgresql"), ("sequelize-mysql", ".js", "mysql"),
        ("typeorm", ".ts", "postgresql"), ("typeorm-mysql", ".ts", "mysql"),
    ],
)  # fmt: skip
def test_same_operations_as_the_framework(
    tmp_path: Path, framework: str, suffix: str, engine: str
) -> None:
    expected = recorded(framework, engine)
    found = migrations(tmp_path, framework, suffix)
    assert [m.path.rsplit("/", 1)[-1] for m in found] == list(expected)
    for m in found:
        name = m.path.rsplit("/", 1)[-1]
        ours = [facts(op, engine) for op in m.operations or []]
        theirs = expected[name]
        if name == "20240101000003_change_customers.rb":
            # Rails looks up the indexes of a renamed column and renames them too. Which ones
            # there are is not in the code.
            theirs.remove({"kind": "alter_object", "name": "index_customers_on_email",
                           "new_name": "index_customers_on_login"})  # fmt: skip
        if name == "20240201000001_create_parcels.rb":
            # On MySQL the index is part of CREATE TABLE.
            assert ours.pop(1)["name"] == "index_parcels_on_depot_id"
        if framework.startswith(("knex", "sequelize")):
            ours, theirs = folded(ours, engine), folded(theirs, engine)
        if name == "1704067200002-BuildOrders.ts":
            # Before dropping a table TypeORM drops the indexes and foreign keys it finds on it.
            assert [op["kind"] for op in theirs[-3:]] == [
                "drop_index", "drop_constraint", "drop_table"]  # fmt: skip
            del theirs[-3:-1]
        if name == "1704067200004-ChangeColumns.ts":
            # Whether TypeORM replaces a column or changes it in place depends on its old type,
            # which the code does not state. So replacing it is read as something that may happen.
            at = next(i for i, op in enumerate(theirs) if op["kind"] == "add_column")
            assert ours[:2] == theirs[at - 1 : at + 1]
            assert [op["column"] for op in ours] == ["phone", "phone", "email", "email"]
            assert theirs[-1] == {
                "kind": "drop_not_null", "table": "customer", "column": "email", "nullable": True}  # fmt: skip
            assert all(op.conditional and op.note for op in m.operations or [])
            continue
        assert ours == theirs, name


RAILS = "db/migrate/20240101000000_change.rb"
LARAVEL = "database/migrations/2024_01_01_000000_change.php"
EF = "Migrations/20240101000000_Change.cs"


def read(tmp_path: Path, path: str, body: str, **files: str) -> list[MigrationOperation]:
    wrap = {
        RAILS: "class Change < ActiveRecord::Migration[{v}]\n{b}\nend\n",
        LARAVEL: "<?php\nreturn new class extends Migration {{\n{b}\n}};\n",
        EF: "public partial class Change : Migration {{\n{b}\n}}\n",
    }[path]
    source = wrap.format(v=files.pop("version", "7.1"), b=body)
    for name, content in {path: source, **files}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(content)
    (found,) = scan(tmp_path, {}).migrations
    assert found.operations is not None
    return found.operations


def brief(ops: list[MigrationOperation]) -> list[tuple[str, str | None, bool]]:
    return [(o.kind.value, o.column or o.table or o.name, o.conditional) for o in ops]


def test_rails_paths_and_what_is_not_understood(tmp_path: Path) -> None:
    ops = read(tmp_path, RAILS, """
  def up
    return if column_exists?(:orders, :a)
    add_column :orders, :a, :integer
    %w[x y].each { |t| add_column t, :b, :integer }
    Order.where(secret: "hunter2").update_all(a: 1)
    backfill
    say_with_time("x") { remove_column :orders, :c }
    add_column :orders, :d, :string, **shared
    rename_enum_value :mood, from: "a", to: "b"
    execute "UPDATE orders SET a = #{value}"
  end

  def backfill
    execute "DELETE FROM orders"
  end
""")  # fmt: skip
    assert brief(ops) == [
        ("add_column", "a", True), ("opaque", None, True), ("opaque", None, True),
        ("opaque", None, True), ("drop_column", "c", True), ("opaque", None, True),
        ("opaque", None, True), ("opaque", None, True),
    ]  # fmt: skip
    assert [o.note for o in ops if o.note] == [
        "add_column with names or options built at runtime",
        "Ruby code (Order ... update_all) is not analysed",
        "calls the method backfill, which is not followed",
        "add_column with names or options built at runtime",
        "rename_enum_value is not understood",
        "SQL is built at runtime",
    ]
    assert ops[0].line == 5 and ops[-1].line == 12
    assert "hunter2" not in str(ops)


def test_rails_versions_differ(tmp_path: Path) -> None:
    body = """
  def change
    add_timestamps :orders
    add_reference :orders, :user
    add_column :orders, :at, :datetime
  end
"""
    old = read(tmp_path / "a", RAILS, body, version="4.2")
    new = read(tmp_path / "b", RAILS, body, version="7.0")
    assert [(o.kind.value, o.column, o.type, o.nullable) for o in old] == [
        ("add_column", "created_at", "timestamp", True),
        ("add_column", "updated_at", "timestamp", True),
        ("add_column", "user_id", "integer", True), ("add_column", "at", "timestamp", True),
    ]  # fmt: skip
    assert [(o.kind.value, o.column, o.type, o.nullable) for o in new] == [
        ("add_column", "created_at", "timestamp(6)", False),
        ("add_column", "updated_at", "timestamp(6)", False),
        ("add_column", "user_id", "bigint", True), ("create_index", None, None, None),
        ("add_column", "at", "timestamp(6)", True),
    ]  # fmt: skip


def test_transactions(tmp_path: Path) -> None:
    ops = read(tmp_path / "a", RAILS, """
  disable_ddl_transaction!
  def change
    add_index :orders, :a, algorithm: :concurrently
  end
""")  # fmt: skip
    assert ops[0].concurrently and ops[0].in_transaction is False
    ops = read(tmp_path / "b", LARAVEL, """
  public $withinTransaction = false;
  public function up(): void { DB::statement('CREATE INDEX CONCURRENTLY i ON orders (a)'); }
""")  # fmt: skip
    assert ops[0].concurrently and ops[0].in_transaction is False
    ops = read(tmp_path / "c", EF, """
  protected override void Up(MigrationBuilder m) {
    m.Sql("CREATE INDEX CONCURRENTLY i ON orders (a)", suppressTransaction: true);
    m.Sql(@"UPDATE orders SET a = 1 WHERE a IS NULL");
  }
""")  # fmt: skip
    assert [(o.kind.value, o.in_transaction) for o in ops] == [
        ("create_index", False), ("data_update", True),
    ]  # fmt: skip


CHANGE = """
  public function up(): void {
    Schema::table('orders', function (Blueprint $table) {
      $table->string('status', 50)->change();
    });
  }
"""


@pytest.mark.parametrize(
    ("constraint", "expected"),
    [
        ("^12.0", [("alter_column_type", False), ("set_not_null", False), ("drop_default", False)]),
        ("^10.10", [("alter_column_type", False)]),
        ("^10.0|^11.0",
         [("alter_column_type", False), ("set_not_null", True), ("drop_default", True)]),
    ],
)  # fmt: skip
def test_laravel_change_depends_on_the_version(
    tmp_path: Path, constraint: str, expected: list[tuple[str, bool]]
) -> None:
    manifest = json.dumps({"require": {"laravel/framework": constraint}})
    ops = read(tmp_path, LARAVEL, CHANGE, **{"composer.json": manifest})
    assert [(o.kind.value, o.conditional) for o in ops] == expected


def test_laravel_paths_and_what_is_not_understood(tmp_path: Path) -> None:
    ops = read(tmp_path, LARAVEL, """
  public function up(): void {
    if (DB::getDriverName() === 'pgsql') { DB::statement('CREATE EXTENSION citext'); }
    $table = 'orders';
    Schema::table($table, function (Blueprint $t) {
      $t->foreignIdFor(Company::class);
      $t->fancyColumn('x');
      $t->string('a')->sparkle();
      $t->string($this->name);
    });
    foreach (['a', 'b'] as $name) { Schema::dropIfExists($name); }
    Order::where('secret', 'hunter2')->update(['a' => 1]);
    $this->backfill();
    if (Schema::hasColumn('orders', 'z')) { return; }
    Schema::drop('orders');
  }
  private function backfill(): void { DB::statement('DELETE FROM orders'); }
""")  # fmt: skip
    assert brief(ops) == [
        ("create_object", "citext", True), ("add_column", "company_id", False),
        ("opaque", None, False), ("add_column", "a", False), ("opaque", None, False),
        ("opaque", None, False), ("opaque", None, True), ("opaque", None, False),
        ("opaque", None, False), ("drop_table", "orders", True),
    ]  # fmt: skip
    assert [o.note for o in ops if o.note] == [
        "$table->fancyColumn() is not understood",
        "the column modifier sparkle() is not understood",
        "$table->string() with names or options built at runtime",
        "dropIfExists() with names or options built at runtime",
        "PHP code (Order ... update()) is not analysed",
        "calls the method backfill(), which is not followed",
    ]
    assert "hunter2" not in str(ops)


def test_doctrine_migrations_are_read_as_sql(tmp_path: Path) -> None:
    path = "migrations/Version20240301101500.php"
    files = {path: """
        <?php
        final class Version20240301101500 extends AbstractMigration
        {
            public function up(Schema $schema): void
            {
                $this->abortIf($this->platform() !== 'mysql');
                $this->addSql('ALTER TABLE orders ADD note VARCHAR(20) DEFAULT NULL');
                $schema->createTable('later');
            }
            public function down(Schema $schema): void
            {
                $this->addSql('ALTER TABLE orders DROP note');
            }
        }
    """}  # fmt: skip
    (found,) = scan(tmp_path, files).migrations
    assert (found.tool, found.version) == ("doctrine", "20240301101500")
    assert found.operations is not None
    assert brief(found.operations) == [("add_column", "note", False), ("opaque", None, False)]


def test_efcore_paths_and_what_is_not_understood(tmp_path: Path) -> None:
    ops = read(tmp_path, EF, """
  protected override void Up(MigrationBuilder migrationBuilder) {
    if (ActiveProvider == "Npgsql") { migrationBuilder.DropTable(name: "a"); }
    migrationBuilder.DropColumn(name: Name(), table: "b");
    migrationBuilder.CreateFancyThing("x");
    Backfill(migrationBuilder);
    migrationBuilder.AddColumn<string>("code", "b", maxLength: 12, nullable: true);
    migrationBuilder.RenameTable(name: "b", schema: "x", newName: "b", newSchema: "y");
  }
  protected override void Down(MigrationBuilder migrationBuilder) {
    migrationBuilder.DropTable(name: "c");
  }
""")  # fmt: skip
    assert brief(ops) == [
        ("drop_table", "a", True), ("opaque", None, False), ("opaque", None, False),
        ("opaque", None, False), ("add_column", "code", False), ("opaque", None, False),
    ]  # fmt: skip
    assert (ops[4].type, ops[4].nullable) == ("varchar(12)", True)


@pytest.mark.parametrize("folder", ["rails", "laravel", "efcore"])
def test_broken_files_do_not_stop_the_scan(tmp_path: Path, folder: str) -> None:
    files = {}
    for path in (ROOT / folder).iterdir():
        if path.suffix in (".rb", ".php", ".cs"):
            source = path.read_text()
            for i in range(0, len(source), 97):
                files[f"{i}/{path.name}"] = source[:i] + source[i + 7 :]
                files[f"cut{i}/{path.name}"] = source[:i]
    result = scan(tmp_path, files)
    assert not [d for d in result.diagnostics if "failed" in d.message]
