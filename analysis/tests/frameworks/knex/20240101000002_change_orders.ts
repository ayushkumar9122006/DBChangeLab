import type { Knex } from "knex";

export async function up(knex: Knex): Promise<void> {
  await knex.schema.alterTable("orders", (table) => {
    table.string("currency", 3).notNullable().defaultTo("EUR");
    table.integer("agent").nullable();
    table.renameColumn("note", "remark");
    table.dropColumn("placed_at");
    table.dropIndex(["status", "total"], "orders_by_status");
    table.dropUnique(["external_id", "status"]);
    table.dropForeign("customer_id");
    table.foreign("customer_id").references("customers.id").onDelete("SET NULL");
    table.string("status", 50).notNullable().defaultTo("new").alter();
    table.bigInteger("agent").alter({ alterNullable: false });
    table.index("agent");
    table.setNullable("customer_id");
    table.dropNullable("total");
  });
  await knex.schema.table("customers", (table) => {
    table.dropTimestamps();
    table.dropColumns("phone", "settings");
    table.unique("active");
  });
  await knex.schema.renameTable("order_lines", "lines");
  await knex.raw("CREATE INDEX lines_kind ON lines (kind)");
  await knex("orders").where({ status: "new" }).update({ agent: 1 });
  await knex("lines").del();
  await knex.schema.dropTableIfExists("nothing");
}

export async function down(knex: Knex): Promise<void> {
  await knex.schema.dropTable("orders");
}
