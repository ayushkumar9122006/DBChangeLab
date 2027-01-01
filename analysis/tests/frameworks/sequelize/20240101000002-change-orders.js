const { DataTypes } = require("sequelize");

module.exports = {
  up: async (queryInterface, Sequelize) => {
    const transaction = await queryInterface.sequelize.transaction();
    try {
      await queryInterface.addColumn("Orders", "status", {
        type: DataTypes.STRING(20), allowNull: false, defaultValue: "new",
      }, { transaction });
      await queryInterface.addColumn("Orders", "agentId", {
        type: DataTypes.UUID,
        references: { model: { tableName: "Customers" }, key: "id" },
      }, { transaction });
      for (const agent of [1]) {
        await queryInterface.sequelize.query('UPDATE "Orders" SET "total" = 0', { transaction });
      }
      await transaction.commit();
    } catch (error) {
      await transaction.rollback();
      throw error;
    }
    await queryInterface.addColumn("Orders", "weight", DataTypes.DOUBLE);
    await queryInterface.addColumn("Orders", "height", DataTypes.FLOAT);
    await queryInterface.addColumn("Orders", "big", { type: DataTypes.BIGINT });
    await queryInterface.addColumn("Orders", "flag", { type: DataTypes.BOOLEAN, defaultValue: false });
    await queryInterface.addColumn("Orders", "extra", { type: DataTypes.JSONB, allowNull: true });
    await queryInterface.addColumn("Orders", "day", DataTypes.DATEONLY);
    await queryInterface.addColumn("Orders", "seenAt", {
      type: DataTypes.DATE, defaultValue: Sequelize.literal("CURRENT_TIMESTAMP"),
    });
    await queryInterface.addColumn("Orders", "tags", DataTypes.ARRAY(DataTypes.STRING));
    await queryInterface.changeColumn("Orders", "weight", { type: DataTypes.DECIMAL(10, 3), allowNull: false });
    await queryInterface.changeColumn("Orders", "status", { type: DataTypes.STRING(50), allowNull: false, defaultValue: "open" });
    await queryInterface.renameColumn("Orders", "remark", "comment");
    await queryInterface.removeColumn("Orders", "height");
    await queryInterface.addConstraint("Orders", {
      fields: ["customerId"], type: "foreign key", name: "orders_customer",
      references: { table: "Customers", field: "id" },
    });
    await queryInterface.addConstraint("Orders", { fields: ["big", "day"], type: "unique" });
    await queryInterface.addConstraint("Orders", {
      type: "check", fields: ["total"], name: "total_ok", where: { total: { [Sequelize.Op.gte]: 0 } },
    });
    await queryInterface.removeConstraint("Orders", "total_ok");
    await queryInterface.removeIndex("Orders", "orders_total");
    await queryInterface.removeIndex("Orders", ["customerId", "total"]);
    await queryInterface.renameTable("Customers", "Clients");
    await queryInterface.sequelize.query('UPDATE "Orders" SET "flag" = true WHERE "flag" IS NULL');
    await queryInterface.bulkInsert("Clients", [{ id: "0190a000-0000-7000-8000-000000000001", email: "x", createdAt: new Date() }]);
    await queryInterface.bulkUpdate("Clients", { phone: null }, { email: "x" });
    await queryInterface.bulkDelete("Clients", null, {});
  },
  down: async () => {},
};
