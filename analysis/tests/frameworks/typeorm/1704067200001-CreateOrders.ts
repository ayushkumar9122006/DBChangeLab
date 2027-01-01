import { MigrationInterface, QueryRunner } from "typeorm";

export class CreateOrders1704067200001 implements MigrationInterface {
  name = "CreateOrders1704067200001";

  public async up(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.query(
      `CREATE TABLE "customer" ("id" uuid NOT NULL, "email" character varying NOT NULL, CONSTRAINT "PK_customer" PRIMARY KEY ("id"))`,
    );
    await queryRunner.query(`ALTER TABLE "customer" ADD "phone" character varying(20)`);
    await queryRunner.query(`CREATE UNIQUE INDEX "customer_email" ON "customer" ("email") `);
  }

  public async down(queryRunner: QueryRunner): Promise<void> {
    await queryRunner.query(`DROP TABLE "customer"`);
  }
}
