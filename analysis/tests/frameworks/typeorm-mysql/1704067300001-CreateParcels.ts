import { MigrationInterface, QueryRunner, Table, TableColumn } from "typeorm";

export default class CreateParcels1704067300001 implements MigrationInterface {
  public async up(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.createTable(new Table({
      name: "parcels",
      columns: [
        { name: "id", type: "bigint", isPrimary: true, isGenerated: true, generationStrategy: "increment" },
        { name: "code", type: "varchar", length: "10" },
      ],
    }));
    await queryRunner.addColumn("parcels", new TableColumn({ name: "sent", type: "tinyint", default: 0 }));
    await queryRunner.addColumn("parcels", new TableColumn({ name: "due", type: "datetime", isNullable: true }));
    await queryRunner.query("ALTER TABLE `parcels` ADD INDEX `parcels_code` (`code`)");
  }

  public async down(queryRunner: QueryRunner): Promise<void> {}
}
