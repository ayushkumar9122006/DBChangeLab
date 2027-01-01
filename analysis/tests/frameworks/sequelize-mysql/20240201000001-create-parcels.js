module.exports = {
  up(queryInterface, Sequelize) {
    return queryInterface
      .createTable("Parcels", {
        id: { allowNull: false, autoIncrement: true, primaryKey: true, type: Sequelize.INTEGER },
        code: { type: Sequelize.STRING(10), allowNull: false },
      })
      .then(() => queryInterface.addColumn("Parcels", "sent", { type: Sequelize.BOOLEAN, defaultValue: false }))
      .then(() => queryInterface.addColumn("Parcels", "tracking", Sequelize.UUID))
      .then(() => queryInterface.addColumn("Parcels", "weight", Sequelize.DOUBLE))
      .then(() => queryInterface.addColumn("Parcels", "height", Sequelize.FLOAT))
      .then(() => queryInterface.addColumn("Parcels", "due", Sequelize.DATE))
      .then(() => queryInterface.addColumn("Parcels", "label", Sequelize.TEXT))
      .then(() => queryInterface.addColumn("Parcels", "raw", Sequelize.JSON))
      .then(() => queryInterface.addColumn("Parcels", "photo", Sequelize.BLOB))
      .then(() => queryInterface.addColumn("Parcels", "depot", Sequelize.INTEGER.UNSIGNED))
      .then(() => queryInterface.addColumn("Parcels", "kind", Sequelize.SMALLINT))
      .then(() => queryInterface.changeColumn("Parcels", "code", { type: Sequelize.STRING(30), allowNull: false }))
      .then(() => queryInterface.addIndex("Parcels", ["code", "due"], { unique: true }))
      .then(() => queryInterface.removeColumn("Parcels", "raw"));
  },
};
