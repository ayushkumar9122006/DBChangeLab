"use strict";

/** @type {import('sequelize-cli').Migration} */
module.exports = {
  async up(queryInterface, Sequelize) {
    await queryInterface.createTable("Customers", {
      id: { type: Sequelize.UUID, defaultValue: Sequelize.UUIDV4, primaryKey: true },
      email: { type: Sequelize.STRING, allowNull: false, unique: true },
      phone: Sequelize.STRING(20),
      createdAt: { allowNull: false, type: Sequelize.DATE },
    });
    await queryInterface.createTable("Orders", {
      id: { allowNull: false, autoIncrement: true, primaryKey: true, type: Sequelize.INTEGER },
      customerId: {
        type: Sequelize.UUID,
        references: { model: "Customers", key: "id" },
        onUpdate: "CASCADE",
        onDelete: "SET NULL",
      },
      total: { type: Sequelize.DECIMAL(12, 2), allowNull: false, defaultValue: 0 },
      note: { type: Sequelize.TEXT, field: "remark" },
    });
    await queryInterface.addIndex("Orders", ["customerId", "total"]);
    await queryInterface.addIndex("Orders", ["total"], { name: "orders_total", concurrently: true });
    await queryInterface.addIndex("Customers", { fields: ["phone"], unique: true });
  },
  async down(queryInterface) {
    await queryInterface.dropTable("Orders");
  },
};
