import { MigrationInterface, QueryRunner, TableColumn } from "typeorm";

export class ChangeColumns1704067200004 implements MigrationInterface {
  public async up(queryRunner: QueryRunner): Promise<void> {
    // A new length: TypeORM drops the column and adds it again.
    await queryRunner.changeColumn(
      "customer", "phone", new TableColumn({ name: "phone", type: "character varying", length: "30", isNullable: true }),
    );
    // The same type: changed in place.
    await queryRunner.changeColumn(
      "customer", "email", new TableColumn({ name: "email", type: "character varying", isNullable: true }),
    );
  }

  public async down(queryRunner: QueryRunner): Promise<void> {}
}
