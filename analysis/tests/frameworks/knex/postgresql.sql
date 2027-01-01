-- knex 3.3.0
-- file: 20240101000001_create_orders.js
create table "customers" ("id" uuid default (gen_random_uuid()), "email" varchar(255) not null, "phone" varchar(20), "active" boolean not null default '1', "settings" jsonb, "created_at" timestamptz not null default CURRENT_TIMESTAMP, "updated_at" timestamptz not null default CURRENT_TIMESTAMP, constraint "customers_pkey" primary key ("id"));
alter table "customers" add constraint "customers_email_unique" unique ("email");
create table "orders" ("id" serial primary key, "customer_id" uuid not null, "total" decimal(12, 2) not null default '0', "status" text check ("status" in ('new', 'paid')) default 'new', "note" text, "external_id" bigint, "placed_at" timestamptz default CURRENT_TIMESTAMP, "tags" text[]);
alter table "orders" add constraint "orders_customer_id_foreign" foreign key ("customer_id") references "customers" ("id") on delete CASCADE;
create index "orders_customer_id_index" on "orders" ("customer_id");
create index "orders_by_status" on "orders" ("status", "total");
alter table "orders" add constraint "orders_external_id_status_unique" unique ("external_id", "status");
create table "order_lines" ("id" bigserial primary key, "order_id" integer, "position" integer, "weight" real, "volume" double precision, "day" date, "hour" time, "image" bytea, "kind" smallint, "raw" json, "seen" timestamp);
alter table "order_lines" add constraint "order_lines_order_id_foreign" foreign key ("order_id") references "orders" ("id");
alter table "order_lines" add constraint "one_line_per_position" unique ("order_id", "position");
-- file: 20240101000002_change_orders.ts
alter table "orders" add column "currency" varchar(3) not null default 'EUR', add column "agent" integer null;
alter table "orders" alter column "status" drop default;
alter table "orders" alter column "status" drop not null;
alter table "orders" alter column "status" type varchar(50) using ("status"::varchar(50));
alter table "orders" alter column "status" set default 'new';
alter table "orders" alter column "status" set not null;
alter table "orders" alter column "agent" drop default;
alter table "orders" alter column "agent" type bigint using ("agent"::bigint);
alter table "orders" rename "note" to "remark";
alter table "orders" drop column "placed_at";
drop index "orders_by_status";
alter table "orders" drop constraint "orders_external_id_status_unique";
alter table "orders" drop constraint "orders_customer_id_foreign";
alter table "orders" add constraint "orders_customer_id_foreign" foreign key ("customer_id") references "customers" ("id") on delete SET NULL;
create index "orders_agent_index" on "orders" ("agent");
alter table "orders" alter column "customer_id" drop not null;
alter table "orders" alter column "total" set not null;
alter table "customers" drop column "created_at", drop column "updated_at";
alter table "customers" drop column "phone", drop column "settings";
alter table "customers" add constraint "customers_active_unique" unique ("active");
alter table "order_lines" rename to "lines";
CREATE INDEX lines_kind ON lines (kind);
update "orders" set "agent" = $1 where "status" = $2;
delete from "lines";
drop table if exists "nothing";
-- file: 20240101000003_concurrent_index.js
CREATE INDEX CONCURRENTLY orders_total ON orders (total);
create table "public"."audit" ("number" serial, "who" varchar(255), constraint "audit_pkey" primary key ("number", "who"));
create schema if not exists "archive";
create view "totals" as select "total" from "orders";
drop view "totals";
