import { MigrationInterface, QueryRunner, Table, TableCheck, TableColumn, TableForeignKey, TableIndex, TableUnique } from "typeorm";

export class BuildOrders1704067200002 implements MigrationInterface {
  async up(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.createTable(
      new Table({
        name: "orders",
        columns: [
          { name: "id", type: "int", isPrimary: true, isGenerated: true, generationStrategy: "increment" },
          { name: "customer_id", type: "uuid" },
          { name: "total", type: "decimal", precision: 12, scale: 2, default: 0 },
          new TableColumn({ name: "note", type: "varchar", length: "200", isNullable: true }),
        ],
        foreignKeys: [
          { columnNames: ["customer_id"], referencedTableName: "customer", referencedColumnNames: ["id"] },
        ],
      }),
      true,
    );
    await queryRunner.addColumn("orders", new TableColumn({ name: "status", type: "varchar", default: "'new'" }));
    await queryRunner.addColumns("orders", [
      new TableColumn({ name: "agent", type: "integer", isNullable: true }),
      new TableColumn({ name: "seen", type: "timestamp", default: "now()" }),
      new TableColumn({ name: "code", type: "varchar", length: "10", isNullable: true, isUnique: true }),
    ]);
    await queryRunner.createIndex("orders", new TableIndex({ name: "orders_status", columnNames: ["status", "total"] }));
    await queryRunner.createIndices("orders", [new TableIndex({ name: "orders_agent", columnNames: ["agent"], isUnique: true })]);
    await queryRunner.createForeignKey("orders", new TableForeignKey({
      name: "orders_customer", columnNames: ["customer_id"], referencedColumnNames: ["id"], referencedTableName: "customer", onDelete: "CASCADE",
    }));
    await queryRunner.createUniqueConstraint("orders", new TableUnique({ name: "one_note", columnNames: ["note"] }));
    await queryRunner.createCheckConstraint("orders", new TableCheck({ name: "total_ok", expression: "total >= 0" }));
    await queryRunner.dropCheckConstraint("orders", "total_ok");
    await queryRunner.dropUniqueConstraint("orders", "one_note");
    await queryRunner.dropForeignKey("orders", "orders_customer");
    await queryRunner.dropIndex("orders", "orders_agent");
    await queryRunner.renameColumn("orders", "note", "remark");
    await queryRunner.dropColumn("orders", "agent");
    await queryRunner.dropColumns("orders", ["seen", "remark"]);
    await queryRunner.clearTable("orders");
    await queryRunner.createSchema("archive", true);
    await queryRunner.dropTable("orders");
  }

  async down(): Promise<void> {}
}
