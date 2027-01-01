exports.up = function (knex) {
  return knex.schema
    .createTable("customers", (table) => {
      table.uuid("id").primary().defaultTo(knex.fn.uuid());
      table.string("email").notNullable().unique();
      table.string("phone", 20);
      table.boolean("active").notNullable().defaultTo(true);
      table.jsonb("settings");
      table.timestamps(true, true);
    })
    .createTable("orders", function (t) {
      t.increments();
      t.uuid("customer_id").notNullable().references("id").inTable("customers").onDelete("CASCADE").index();
      t.decimal("total", 12, 2).notNullable().defaultTo(0);
      t.enu("status", ["new", "paid"]).defaultTo("new");
      t.text("note");
      t.bigInteger("external_id").unsigned();
      t.timestamp("placed_at").defaultTo(knex.fn.now());
      t.specificType("tags", "text[]");
      t.index(["status", "total"], "orders_by_status");
      t.unique(["external_id", "status"]);
    })
    .createTable("order_lines", (t) => {
      t.bigIncrements("id");
      t.integer("order_id").references("orders.id");
      t.integer("position");
      t.float("weight");
      t.double("volume");
      t.date("day");
      t.time("hour");
      t.binary("image");
      t.smallint("kind");
      t.json("raw");
      t.datetime("seen", { useTz: false });
      t.unique(["order_id", "position"], { indexName: "one_line_per_position" });
    });
};

exports.down = (knex) => knex.schema.dropTable("order_lines").dropTable("orders").dropTable("customers");
