exports.up = async function (knex) {
  await knex.schema.createTable("depots", (t) => {
    t.increments("id");
    t.string("code", 10).notNullable();
  });
  await knex.schema.createTable("parcels", (t) => {
    t.bigIncrements();
    t.integer("depot_id").unsigned().notNullable();
    t.boolean("sent").defaultTo(false);
    t.decimal("weight", 8, 3);
    t.double("volume");
    t.float("height");
    t.uuid("tracking");
    t.text("label");
    t.text("history", "longtext");
    t.json("raw");
    t.datetime("due");
    t.binary("photo");
    t.timestamp("seen").nullable();
    t.smallint("kind");
    t.tinyint("zone");
  });
  await knex.schema.alterTable("parcels", (t) => {
    t.string("note").notNullable().defaultTo("");
    t.text("label").notNullable().alter();
    t.dropColumn("volume");
  });
};
