exports.config = { transaction: false };

exports.up = async (knex) => {
  await knex.schema.raw("CREATE INDEX CONCURRENTLY orders_total ON orders (total)");
  await knex.schema.withSchema("public").createTable("audit", (t) => {
    t.increments("number", { primaryKey: false });
    t.string("who");
    t.primary(["number", "who"]);
  });
  await knex.schema.createSchemaIfNotExists("archive");
  await knex.schema.createView("totals", (view) => {
    view.as(knex("orders").select("total"));
  });
  await knex.schema.dropView("totals");
};
