import type { MigrationInterface, QueryRunner } from "typeorm";

export class Concurrently1704067200003 implements MigrationInterface {
  transaction = false;

  public async up(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.query(`CREATE INDEX CONCURRENTLY "customer_phone" ON "customer" ("phone")`);
  }

  public async down(queryRunner: QueryRunner): Promise<void> {}
}
