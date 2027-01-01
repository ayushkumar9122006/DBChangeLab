-- sequelize 6.37.8
-- file: 20240101000001-create-orders.js
CREATE TABLE IF NOT EXISTS "Customers" ("id" UUID , "email" VARCHAR(255) NOT NULL UNIQUE, "phone" VARCHAR(20), "createdAt" TIMESTAMP WITH TIME ZONE NOT NULL, PRIMARY KEY ("id"));
CREATE TABLE IF NOT EXISTS "Orders" ("id"   SERIAL , "customerId" UUID REFERENCES "Customers" ("id") ON DELETE SET NULL ON UPDATE CASCADE, "total" DECIMAL(12,2) NOT NULL DEFAULT 0, "remark" TEXT, PRIMARY KEY ("id"));
CREATE INDEX "orders_customer_id_total" ON "Orders" ("customerId", "total");
CREATE INDEX CONCURRENTLY "orders_total" ON "Orders" ("total");
CREATE UNIQUE INDEX "customers_phone" ON "Customers" ("phone");
-- file: 20240101000002-change-orders.js
ALTER TABLE "public"."Orders" ADD COLUMN "status" VARCHAR(20) NOT NULL DEFAULT 'new';
ALTER TABLE "public"."Orders" ADD COLUMN "agentId" UUID REFERENCES "Customers" ("id");
UPDATE "Orders" SET "total" = 0;
ALTER TABLE "public"."Orders" ADD COLUMN "weight" DOUBLE PRECISION;
ALTER TABLE "public"."Orders" ADD COLUMN "height" FLOAT;
ALTER TABLE "public"."Orders" ADD COLUMN "big" BIGINT;
ALTER TABLE "public"."Orders" ADD COLUMN "flag" BOOLEAN DEFAULT false;
ALTER TABLE "public"."Orders" ADD COLUMN "extra" JSONB;
ALTER TABLE "public"."Orders" ADD COLUMN "day" DATE;
ALTER TABLE "public"."Orders" ADD COLUMN "seenAt" TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP;
ALTER TABLE "public"."Orders" ADD COLUMN "tags" VARCHAR(255)[];
ALTER TABLE "Orders" ALTER COLUMN "weight" SET NOT NULL;ALTER TABLE "Orders" ALTER COLUMN "weight" DROP DEFAULT;ALTER TABLE "Orders" ALTER COLUMN "weight" TYPE DECIMAL(10,3);
ALTER TABLE "Orders" ALTER COLUMN "status" SET NOT NULL;ALTER TABLE "Orders" ALTER COLUMN "status" SET DEFAULT 'open';ALTER TABLE "Orders" ALTER COLUMN "status" TYPE VARCHAR(50);
ALTER TABLE "Orders" RENAME COLUMN "remark" TO "comment";
ALTER TABLE "public"."Orders" DROP COLUMN "height";
ALTER TABLE "Orders" ADD CONSTRAINT "orders_customer" FOREIGN KEY ("customerId") REFERENCES "Customers" ("id");
ALTER TABLE "Orders" ADD CONSTRAINT "Orders_big_day_uk" UNIQUE ("big", "day");
ALTER TABLE "Orders" ADD CONSTRAINT "total_ok" CHECK ("total" >= 0);
ALTER TABLE "Orders" DROP CONSTRAINT "total_ok";
DROP INDEX IF EXISTS "orders_total";
DROP INDEX IF EXISTS "orders_customer_id_total";
ALTER TABLE "Customers" RENAME TO "Clients";
UPDATE "Orders" SET "flag" = true WHERE "flag" IS NULL;
INSERT INTO "Clients" ("id","email","createdAt") VALUES ('0190a000-0000-7000-8000-000000000001','x','2027-01-01 11:44:39.425 +00:00');
UPDATE "Clients" SET "phone"=$1 WHERE "email" = $2;
DELETE FROM "Clients";
