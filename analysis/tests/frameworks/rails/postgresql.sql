-- Active Record 7.2.2
-- file: 20240101000001_create_orders.rb
CREATE EXTENSION IF NOT EXISTS "pgcrypto";
CREATE TABLE "customers" ("id" uuid DEFAULT gen_random_uuid() NOT NULL PRIMARY KEY, "email" character varying NOT NULL, "created_at" timestamp(6) NOT NULL, "updated_at" timestamp(6) NOT NULL);
CREATE UNIQUE INDEX "index_customers_on_email" ON "customers" ("email");
CREATE TABLE "orders" ("id" bigserial primary key, "customer_id" uuid NOT NULL, "subject_type" character varying, "subject_id" bigint, "total" decimal(12,2) DEFAULT 0.0 NOT NULL, "status" character varying(20), "note" text, "created_at" timestamp(6) NOT NULL, "updated_at" timestamp(6) NOT NULL, CONSTRAINT "fk_rails_3dad120da9"
FOREIGN KEY ("customer_id")
  REFERENCES "customers" ("id")
);
CREATE INDEX "index_orders_on_customer_id" ON "orders" ("customer_id");
CREATE INDEX "index_orders_on_subject" ON "orders" ("subject_type", "subject_id");
CREATE INDEX "orders_by_status" ON "orders" ("status", "total");
CREATE INDEX "index_orders_on_total" ON "orders" ("total");
CREATE TABLE "country_codes" ("code" character varying);
CREATE TABLE "categories_products" ("product_id" bigint NOT NULL, "category_id" bigint NOT NULL);
-- file: 20240101000002_change_orders.rb
ALTER TABLE "orders" ADD "currency" character varying(3) DEFAULT 'EUR' NOT NULL;
ALTER TABLE "orders" ADD "weight" float;
ALTER TABLE "orders" ADD "placed_at" timestamp(6);
ALTER TABLE "orders" ADD "flags" bigint DEFAULT 0;
ALTER TABLE "orders" ADD "token" uuid DEFAULT gen_random_uuid();
ALTER TABLE "orders" ADD "tags" character varying[];
ALTER TABLE "orders" ADD "paid" boolean DEFAULT FALSE NOT NULL;
ALTER TABLE "orders" ADD "coupon_id" bigint;
ALTER TABLE "orders" ADD "agent_id" uuid;
CREATE INDEX "index_orders_on_agent_id" ON "orders" ("agent_id");
ALTER TABLE "orders" ADD CONSTRAINT "fk_rails_f534492a7f"
FOREIGN KEY ("agent_id")
  REFERENCES "customers" ("id");
ALTER TABLE "orders" ADD "owner_type" character varying NOT NULL;
ALTER TABLE "orders" ADD "owner_id" bigint DEFAULT 1 NOT NULL;
CREATE INDEX "index_orders_on_owner" ON "orders" ("owner_type", "owner_id");
ALTER TABLE "orders" RENAME COLUMN "note" TO "remark";
ALTER TABLE "orders" ALTER COLUMN "status" TYPE character varying(40), ALTER COLUMN "status" SET DEFAULT 'new', ALTER COLUMN "status" SET NOT NULL;
ALTER TABLE "orders" ALTER COLUMN "flags" TYPE text USING flags::text;
UPDATE "orders" SET "weight"=0.0 WHERE "weight" IS NULL;
ALTER TABLE "orders" ALTER COLUMN "weight" SET NOT NULL;
ALTER TABLE "orders" ALTER COLUMN "currency" DROP NOT NULL;
ALTER TABLE "orders" ALTER COLUMN "currency" DROP DEFAULT;
ALTER TABLE "orders" ALTER COLUMN "remark" SET DEFAULT 'none';
DROP INDEX  "orders_by_status";
DROP INDEX  "index_orders_on_total";
CREATE UNIQUE INDEX "index_orders_on_status_and_total" ON "orders" ("status", "total");
CREATE INDEX "orders_by_remark" ON "orders" (lower(remark));
ALTER TABLE "orders" DROP COLUMN "placed_at";
ALTER TABLE "orders" DROP COLUMN "paid", DROP COLUMN "tags";
UPDATE orders SET remark = '' WHERE remark IS NULL;
-- file: 20240101000003_change_customers.rb
ALTER TABLE "customers" ADD "phone" character varying;
ALTER TABLE "customers" ADD "visits" integer DEFAULT 0 NOT NULL;
ALTER TABLE "customers" ADD "manager_id" uuid;
CREATE INDEX "index_customers_on_manager_id" ON "customers" ("manager_id");
ALTER TABLE "customers" RENAME COLUMN "email" TO "login";
ALTER INDEX "index_customers_on_email" RENAME TO "index_customers_on_login";
CREATE INDEX "index_customers_on_phone" ON "customers" ("phone");
ALTER TABLE "customers" ALTER COLUMN "phone" SET DEFAULT '';
ALTER TABLE "customers" ALTER COLUMN "phone" SET NOT NULL;
ALTER TABLE "customers" DROP COLUMN "visits";
ALTER TABLE "customers" ADD CONSTRAINT "fk_rails_7987ce3a5e"
FOREIGN KEY ("manager_id")
  REFERENCES "customers" ("id")
 NOT VALID;
ALTER TABLE "customers" VALIDATE CONSTRAINT "fk_rails_7987ce3a5e";
ALTER TABLE "orders" DROP CONSTRAINT "fk_rails_3dad120da9";
ALTER TABLE "orders" DROP CONSTRAINT "fk_rails_f534492a7f";
ALTER TABLE "orders" ADD CONSTRAINT total_not_negative CHECK (total >= 0);
DELETE FROM customers WHERE login = '';
ALTER TABLE "orders" ALTER COLUMN "total" DROP DEFAULT;
ALTER TABLE "country_codes" RENAME TO "countries";
DROP TABLE "categories_products";
ALTER TABLE "orders" DROP COLUMN "owner_id";
ALTER TABLE "orders" DROP COLUMN "owner_type";
ALTER TABLE "orders" DROP COLUMN "updated_at", DROP COLUMN "created_at";
ALTER TABLE "orders" DROP CONSTRAINT "total_not_negative";
ALTER INDEX "index_customers_on_phone" RENAME TO "customers_by_phone";
DROP TABLE IF EXISTS "countries";
-- file: 20240101000004_index_customers.rb
CREATE INDEX CONCURRENTLY IF NOT EXISTS "index_customers_on_login" ON "customers" ("login");
DROP INDEX CONCURRENTLY "customers_by_phone";
