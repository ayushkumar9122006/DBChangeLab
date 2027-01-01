-- typeorm 0.3.31
-- file: 1704067200001-CreateOrders.ts
CREATE TABLE "customer" ("id" uuid NOT NULL, "email" character varying NOT NULL, CONSTRAINT "PK_customer" PRIMARY KEY ("id"));
ALTER TABLE "customer" ADD "phone" character varying(20);
CREATE UNIQUE INDEX "customer_email" ON "customer" ("email");
-- file: 1704067200002-BuildOrders.ts
CREATE TABLE "orders" ("id" SERIAL NOT NULL, "customer_id" uuid NOT NULL, "total" decimal(12,2) NOT NULL DEFAULT 0, "note" varchar(200), CONSTRAINT "FK_772d0ce0473ac2ccfa26060dbe9" FOREIGN KEY ("customer_id") REFERENCES "customer" ("id"), CONSTRAINT "PK_710e2d4957aa5878dfe94e4ac2f" PRIMARY KEY ("id"));
ALTER TABLE "orders" ADD "status" varchar NOT NULL DEFAULT 'new';
ALTER TABLE "orders" ADD "agent" integer;
ALTER TABLE "orders" ADD "seen" timestamp NOT NULL DEFAULT now();
ALTER TABLE "orders" ADD "code" varchar(10);
ALTER TABLE "orders" ADD CONSTRAINT "UQ_3e413c10c595c04c6c70e58a4dc" UNIQUE ("code");
CREATE INDEX "orders_status" ON "orders" ("status", "total");
CREATE UNIQUE INDEX "orders_agent" ON "orders" ("agent");
ALTER TABLE "orders" ADD CONSTRAINT "orders_customer" FOREIGN KEY ("customer_id") REFERENCES "customer"("id") ON DELETE CASCADE;
ALTER TABLE "orders" ADD CONSTRAINT "one_note" UNIQUE ("note");
ALTER TABLE "orders" ADD CONSTRAINT "total_ok" CHECK (total >= 0);
ALTER TABLE "orders" DROP CONSTRAINT "total_ok";
ALTER TABLE "orders" DROP CONSTRAINT "one_note";
ALTER TABLE "orders" DROP CONSTRAINT "orders_customer";
DROP INDEX "public"."orders_agent";
ALTER TABLE "orders" RENAME COLUMN "note" TO "remark";
ALTER TABLE "orders" DROP COLUMN "agent";
ALTER TABLE "orders" DROP COLUMN "seen";
ALTER TABLE "orders" DROP COLUMN "remark";
TRUNCATE TABLE "orders";
CREATE SCHEMA IF NOT EXISTS "archive";
DROP INDEX "public"."orders_status";
ALTER TABLE "orders" DROP CONSTRAINT "FK_772d0ce0473ac2ccfa26060dbe9";
DROP TABLE "orders";
-- file: 1704067200003-Concurrently.ts
CREATE INDEX CONCURRENTLY "customer_phone" ON "customer" ("phone");
-- file: 1704067200004-ChangeColumns.ts
DROP INDEX "public"."customer_phone";
ALTER TABLE "customer" DROP COLUMN "phone";
ALTER TABLE "customer" ADD "phone" character varying(30);
ALTER TABLE "customer" ALTER COLUMN "email" DROP NOT NULL;
