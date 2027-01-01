"""Forms of Knex, Sequelize and TypeORM migrations that the recorded ones do not cover."""

from __future__ import annotations

from pathlib import Path

from dbchangelab_analysis.migrations import MigrationOperation
from dbchangelab_analysis.scanner import scan_directory
from tests.helpers import scan


def read(tmp_path: Path, source: str, name: str = "20240101_x.js") -> list[MigrationOperation]:
    (found,) = scan(tmp_path, {f"migrations/{name}": source}).migrations
    return found.operations or []


def kinds(ops: list[MigrationOperation]) -> list[tuple[str, str | None]]:
    return [(op.kind.value, op.table) for op in ops]


def test_knex_constants_helpers_and_paths(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        const TABLE = "orders";
        const COLUMNS = ["a", "b"];
        function addIndex(db, column) {
          return db.schema.alterTable(TABLE, (t) => t.index(column, "by_total"));
        }
        module.exports = {
          async up(knex) {
            console.log("start");
            if (!(await knex.schema.hasTable(TABLE))) {
              await knex.schema.createTable(TABLE, (t) => { t.increments(); });
            }
            await knex.schema.hasColumn(TABLE, "total").then((exists) => {
              if (!exists) return knex.schema.table(TABLE, (t) => t.decimal("total"));
            });
            await knex.raw(`DELETE FROM ${TABLE} WHERE total IS NULL`);
            await knex.transaction(async (trx) => { await trx(TABLE).update({ total: 1 }); });
            await Promise.all([knex.schema.dropTable("x"), knex.schema.dropTable("y")]);
            await knex.schema.table(TABLE, (t) => { t.dropColumns(COLUMNS); });
            await addIndex(knex, "total");
          },
          async down(knex) { await knex.schema.dropTable(TABLE); },
        };
    """)  # fmt: skip
    assert kinds(ops) == [
        ("create_table", "orders"), ("add_column", "orders"), ("data_delete", "orders"),
        ("data_update", "orders"), ("drop_table", "x"), ("drop_table", "y"),
        ("drop_column", "orders"), ("drop_column", "orders"), ("create_index", "orders"),
    ]  # fmt: skip
    assert [op.conditional for op in ops[:3]] == [True, True, False]
    assert ops[1].type == "numeric(8,2)"
    assert (ops[2].has_where, ops[3].has_where) == (True, False)


def test_what_is_only_known_at_run_time_is_said(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        const { addAudit } = require("./helpers");
        exports.up = async function (knex) {
          for (const table of ["a", "b"]) {
            await knex.schema.table(table, (t) => { t.string("x"); });
          }
          await knex.schema.createTable("t", (t) => { t.increments(); addAudit(t); });
          await knex.raw("DROP TABLE ??", ["t"]);
          await knex.raw(process.env.SQL);
          await addAudit(knex);
          const rows = await knex("t").select("id");
          await Promise.all(rows.map((row) => knex("t").where("id", row.id).del()));
        };
    """)  # fmt: skip
    assert [(op.kind.value, op.conditional) for op in ops] == [
        ("opaque", True), ("create_table", False), ("opaque", False), ("opaque", False),
        ("opaque", False), ("opaque", False), ("data_delete", True),
    ]  # fmt: skip
    assert all(op.note for op in ops if op.kind.value == "opaque")


def test_knex_helpers_get_their_arguments_and_branches_are_followed(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        const logger = require("./logger");
        async function clean(db, table, days) {
          await db.raw(`DELETE FROM ${table} WHERE age > 1`);
        }
        exports.up = async (knex) => {
          const names = [];
          names.push("x");
          logger.info("working");
          const rows = await knex.raw("SELECT 1 FROM logs");
          await clean(knex, "logs", 3);
          await knex.schema.alterTable("logs", (t) => {
            if (rows.length) { t.string("a"); t.index("a"); } else { t.dropColumn("b"); }
            t.integer("c");
          });
        };
    """)  # fmt: skip
    assert [(op.kind.value, op.conditional) for op in ops] == [
        ("data_delete", False), ("add_column", True), ("add_column", False),
        ("create_index", True), ("drop_column", True),
    ]  # fmt: skip
    assert ops[0].table == "logs"


def test_knex_transactions(tmp_path: Path) -> None:
    inside = "export async function up(knex) { await knex.schema.dropTable('a'); }"
    assert [op.in_transaction for op in read(tmp_path, inside, "1_a.ts")] == [True]
    outside = "export const config = { transaction: false };\n" + inside
    assert [op.in_transaction for op in read(tmp_path / "b", outside, "1_a.ts")] == [False]


def test_sequelize_forms(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        import { DataTypes } from "sequelize";
        export const up = async ({ context: queryInterface }) => {
          await queryInterface.sequelize.transaction(async (transaction) => {
            await queryInterface.addColumn({ tableName: "users", schema: "app" }, "state",
              { type: DataTypes.ENUM("a", "b"), defaultValue: null }, { transaction });
            await queryInterface.sequelize.query("DROP TABLE old", { transaction });
          });
          const table = await queryInterface.describeTable("users");
          if (table.age) { await queryInterface.removeColumn("users", "age"); }
          await queryInterface.createTable("logs", { id: DataTypes.INTEGER, ...common });
          await queryInterface.addConstraint("users", ["a_id"], {
            type: "foreign key", references: { table: "accounts", field: "id" } });
          await queryInterface.bulkDelete("users", { age: 1 });
        };
    """, "2024.ts")  # fmt: skip
    found = [(op.kind.value, op.table, op.in_transaction, op.conditional) for op in ops]
    assert found == [
        ("add_column", "app.users", True, False), ("drop_table", "old", True, False),
        ("drop_column", "users", False, True), ("opaque", None, False, False),
        ("add_constraint", "users", False, False), ("data_delete", "users", False, False),
    ]  # fmt: skip
    assert (ops[0].type, ops[0].default) == ("enum", "null")
    assert (ops[4].name, ops[4].ref_table, ops[5].has_where) == (
        "users_a_id_accounts_fk", "accounts", True)  # fmt: skip


def test_the_handle_can_come_out_of_an_object(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        import type { MigrationContext } from "../types";
        export class DropA1700000000000 {
          async up({ queryRunner, tablePrefix }: MigrationContext) {
            await queryRunner.query("DROP TABLE a");
            await queryRunner.query(`DROP TABLE ${tablePrefix}b`);
          }
        }
    """, "1700000000000-DropA.ts")  # fmt: skip
    assert kinds(ops) == [("drop_table", "a"), ("opaque", None)]
    ops = read(tmp_path / "b", """
        exports.up = async (knex) => {
          const trx = await knex.transaction();
          const schema = knex.schema;
          await trx.schema.dropTable("a");
          await schema.dropTable("b");
          const later = [];
          later.push(knex("c").insert({ id: 1 }));
          await Promise.all(later);
          await trx.commit();
        };
    """)  # fmt: skip
    assert kinds(ops) == [("drop_table", "a"), ("drop_table", "b"), ("data_insert", "c")]
    ops = read(tmp_path / "c", """
        module.exports = { up: async (queryInterface) => {
          const { sequelize } = queryInterface;
          const db = queryInterface.sequelize;
          await db.query("DROP TABLE a");
        } };
    """)  # fmt: skip
    assert kinds(ops) == [("drop_table", "a")]


def test_typeorm_forms(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        module.exports = class Change1700000000000 {
          async up(queryRunner) {
            const table = await queryRunner.getTable("orders");
            const key = table.foreignKeys.find((k) => k.columnNames.includes("a"));
            await queryRunner.dropForeignKey("orders", key);
            await queryRunner.dropColumn(table, "a");
            await queryRunner.manager.query("UPDATE orders SET b = 1");
            await queryRunner.manager.save(Order, {});
            await queryRunner.commitTransaction();
            await queryRunner.query(`CREATE INDEX CONCURRENTLY i ON orders (b)`);
          }
          async down(queryRunner) { await queryRunner.query("DROP TABLE orders"); }
        };
    """)  # fmt: skip
    assert [(op.kind.value, op.in_transaction) for op in ops] == [
        ("opaque", True), ("drop_column", True), ("data_update", True), ("opaque", True),
        ("create_index", False),
    ]  # fmt: skip
    assert ops[1].table == "orders"


def test_no_up_function_and_broken_files(tmp_path: Path) -> None:
    ops = read(tmp_path, "const knex = 1; exports.up = make(knex);")
    assert [(op.kind.value, op.note) for op in ops] == [
        ("opaque", "the up function was not found")]  # fmt: skip
    broken = "exports.up = (knex) => knex.schema.createTable(;\nknex.schema.dropTable("
    assert all(op.kind.value == "opaque" for op in read(tmp_path / "b", broken))


def test_literals_are_not_kept(tmp_path: Path) -> None:
    ops = read(tmp_path, """
        exports.up = (knex) => knex.schema
          .table("t", (t) => { t.string("a").defaultTo("SECRET-1"); t.enu("b", ["SECRET-2"]); })
          .raw("UPDATE t SET a = 'SECRET-3'");
    """)  # fmt: skip
    assert len(ops) == 3
    assert "SECRET" not in "".join(op.model_dump_json() for op in ops)


def scan_files(tmp_path: Path, files: dict[str, str]) -> dict[str, list[tuple[str, str | None]]]:
    for name, source in files.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(source)
    return {
        m.path: [(o.kind.value, o.table if o.table else o.note) for o in m.operations]
        for m in scan_directory(tmp_path).migrations
    }


def test_helpers_of_other_files_are_followed(tmp_path: Path) -> None:
    found = scan_files(
        tmp_path,
        {
            "db/index.ts": "export * from './more'\n"
            "const PREFIX = 'app_'\n"
            "export async function addAge(queryRunner: any, table: string) {\n"
            "  await queryRunner.dropColumn(PREFIX + table, 'age')\n}\n",
            "db/more.ts": "export const dropIt = async (runner: any, t: string) => {\n"
            '  await runner.query(`DROP TABLE "${t}"`)\n}\n',
            "src/migrations/1-a.ts": "import { addAge, dropIt } from '../../db'\n"
            "import * as h from '../../db'\n"
            "export class A1 {\n"
            "  async make(queryRunner: any) { await h.addAge(queryRunner, 'zips') }\n"
            "  async up(queryRunner: any) {\n"
            "    await addAge(queryRunner, 'users')\n"
            "    await dropIt(queryRunner, 'old')\n"
            "    await this.make(queryRunner)\n  }\n}\n",
        },
    )
    assert found["src/migrations/1-a.ts"] == [
        ("drop_column", "app_users"),
        ("drop_table", "old"),
        ("drop_column", "app_zips"),
    ]


def test_a_helper_that_cannot_be_read_stays_one_note(tmp_path: Path) -> None:
    found = scan_files(
        tmp_path,
        {
            "migrations/utils/pick.js": "exports.pick = function (knex) {\n"
            "  return new dialects[client(knex)](knex)\n}\n",
            "migrations/utils/types.d.ts": "export declare function up(queryRunner: any): void\n",
            "migrations/1_a.js": "// knex\nconst { pick } = require('./utils/pick')\n"
            "exports.up = async function (knex) { await pick(knex) }\n",
        },
    )
    assert found == {"migrations/1_a.js": [("opaque", "calls pick(), which is not followed")]}


def test_a_wrapped_up_and_compiled_calls(tmp_path: Path) -> None:
    found = scan_files(
        tmp_path,
        {
            "migrations/1_a.js": "// knex\n"
            "const utils = require('./utils')\n"
            "const commands = require('./commands')\n"
            "exports.default = (0, utils.transactional)(async function up(knex) {\n"
            "  log.info('x')\n"
            "  await knex.schema.dropTable('w')\n"
            "  await (0, commands.dropForeign)({ transaction: knex })\n"
            "}, async function down() {})\n",
        },
    )
    assert found["migrations/1_a.js"] == [
        ("drop_table", "w"),
        ("opaque", "calls dropForeign(), which is not followed"),
    ]
