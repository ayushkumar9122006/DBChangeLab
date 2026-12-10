from pathlib import Path

from .helpers import component_names, facts, scan, summary


def test_drivers_template_literals_and_tagged_sql(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "db.js": """
                const { Pool } = require("pg");
                const mysql = require("mysql2/promise");
                const postgres = require("postgres");

                const pool = new Pool({ connectionString: process.env.DATABASE_URL });
                const my = mysql.createPool(process.env.MYSQL_URL);
                const sql = postgres(process.env.PG_URL);
                const LIST = "SELECT id, name FROM products WHERE active = $1";

                async function run(table, id) {
                  await pool.query("UPDATE orders SET status = $1 WHERE id = $2", ["paid", id]);
                  await pool.query(LIST, [true]);
                  await pool.query(`SELECT * FROM ${table}`);
                  await pool.query(`SELECT * FROM orders WHERE id = ${id}`);
                  await my.execute("DELETE FROM carts WHERE id = ?", [id]);
                  await sql`SELECT * FROM customers WHERE id = ${id}`;
                }
                module.exports = { run };
            """
        },
    )
    got = summary(result)
    assert ("orders", "table", "write", "exact") in got
    assert ("products", "table", "read", "exact") in got
    assert ("(dynamic table name)", "table", "unknown", "uncertain") in got
    assert ("orders", "table", "read", "inferred") in got  # interpolated value, not a bind
    assert ("carts", "table", "delete", "exact") in got
    assert ("customers", "table", "read", "exact") in got  # tagged template = parameterised
    assert facts(result, name="carts")[0].target.engine == "mysql"
    assert facts(result, name="orders", op="write")[0].location.symbol == "run"
    engines = {
        c.attributes.get("engine") for c in result.components if c.kind.value == "connection"
    }
    assert {"postgresql", "mysql"} <= engines


def test_prisma_client_resolves_against_schema(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "prisma/schema.prisma": """
                datasource db {
                  provider = "postgresql"
                  url      = env("DATABASE_URL")
                }
                model User {
                  id    Int    @id
                  email String @unique @map("email_address")
                  posts Post[]
                  @@map("users")
                }
                model Post {
                  id       Int  @id
                  authorId Int
                  author   User @relation(fields: [authorId], references: [id])
                }
            """,
            "src/users.ts": """
                import { PrismaClient } from "@prisma/client";
                const prisma = new PrismaClient();
                export async function f(email: string) {
                  await prisma.user.findUnique({ where: { email }, include: { posts: true } });
                  await prisma.post.deleteMany({ where: { author: { email } } });
                  await prisma.$queryRaw`SELECT count(*) FROM users WHERE id = ${1}`;
                  await prisma.$executeRawUnsafe("TRUNCATE users");
                  await prisma.ghost.findMany();
                }
            """,
        },
    )
    got = summary(result)
    assert ("users", "table", "maps", "exact") in got
    assert ("Post", "table", "maps", "inferred") in got
    assert ("users", "table", "read", "inferred") in got
    assert ("Post", "table", "read", "inferred") in got  # include: { posts }
    assert ("Post", "table", "delete", "inferred") in got
    assert ("users", "table", "read", "exact") in got  # $queryRaw
    assert ("users", "table", "delete", "exact") in got  # $executeRawUnsafe TRUNCATE
    assert ("ghost", "model", "read", "uncertain") in got
    read = facts(result, name="users", op="read", certainty="inferred")[0]
    assert read.target.fields == ["email_address"]  # translated through @map
    assert read.target.engine == "postgresql"


def test_typeorm_nestjs(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "order.entity.ts": """
                import { Column, Entity, PrimaryGeneratedColumn } from "typeorm";

                @Entity({ name: "orders" })
                export class Order {
                  @PrimaryGeneratedColumn() id: number;
                  @Column({ name: "total_cents" }) total: number;
                  @Column() status: string;
                }

                @Entity()
                export class OrderLine {
                  @PrimaryGeneratedColumn() id: number;
                }
            """,
            "orders.controller.ts": """
                import { Controller, Get, Post, Param } from "@nestjs/common";
                import { InjectRepository } from "@nestjs/typeorm";
                import { Repository } from "typeorm";
                import { Order } from "./order.entity";

                @Controller("orders")
                export class OrdersController {
                  constructor(@InjectRepository(Order) private readonly repo: Repository<Order>) {}

                  @Get(":id")
                  findOne(@Param("id") id: string) {
                    return this.repo.findOneBy({ id: Number(id) });
                  }

                  @Post()
                  create() {
                    return this.repo.save({ status: "new" });
                  }
                }
            """,
        },
    )
    got = summary(result)
    assert ("orders", "table", "maps", "exact") in got
    assert ("order_line", "table", "maps", "inferred") in got
    assert ("orders", "table", "read", "inferred") in got
    assert ("orders", "table", "write", "inferred") in got
    assert {"GET /orders/:id", "POST /orders"} <= component_names(result, "endpoint")
    order = next(c for c in result.components if c.name == "Order")
    assert order.attributes["fields"] == ["id", "total_cents", "status"]
    get = next(c for c in result.components if c.name == "GET /orders/:id")
    assert facts(result, name="orders", op="read")[0].component_id == get.id


def test_sequelize_mongoose_knex_drizzle(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "models.js": """
                const { Sequelize, DataTypes, Model } = require("sequelize");
                const sequelize = new Sequelize(process.env.DATABASE_URL);
                const Invoice = sequelize.define("Invoice", { amount: DataTypes.INTEGER }, { tableName: "invoices" });
                class Customer extends Model {}
                Customer.init({ email: DataTypes.STRING }, { sequelize });
                async function f() {
                  await Invoice.findAll({ where: { amount: 5 } });
                  await Customer.destroy({ where: { email: "x" } });
                }
            """,
            "mongo.js": """
                const mongoose = require("mongoose");
                const reviewSchema = new mongoose.Schema({ text: String, rating: Number });
                const Review = mongoose.model("Review", reviewSchema);
                const Log = mongoose.model("Log", new mongoose.Schema({ msg: String }), "app_logs");
                async function g() {
                  await Review.find({ rating: 5 });
                  await Log.insertMany([]);
                }
            """,
            "repo.ts": """
                import knex from "knex";
                const db = knex({ client: "pg" });
                export async function h(id: number) {
                  await db("shipments").where({ id }).update({ state: "sent" });
                  await db("shipments").select("id");
                  await db.from("warehouses").del();
                }
            """,
            "schema.ts": """
                import { pgTable, serial, text } from "drizzle-orm/pg-core";
                export const accounts = pgTable("accounts", { id: serial("id"), displayName: text("display_name") });
            """,
            "use.ts": """
                import { drizzle } from "drizzle-orm/node-postgres";
                import { eq } from "drizzle-orm";
                import { accounts } from "./schema";
                const db = drizzle(process.env.DATABASE_URL!);
                export const q = () => db.select().from(accounts).where(eq(accounts.id, 1));
                export const d = () => db.delete(accounts);
            """,
        },
    )
    got = summary(result)
    assert ("invoices", "table", "maps", "exact") in got
    assert ("Customers", "table", "maps", "inferred") in got
    assert ("invoices", "table", "read", "inferred") in got
    assert ("Customers", "table", "delete", "inferred") in got
    assert ("reviews", "collection", "maps", "inferred") in got
    assert ("app_logs", "collection", "maps", "exact") in got
    assert ("reviews", "collection", "read", "inferred") in got
    assert ("app_logs", "collection", "write", "inferred") in got
    assert ("shipments", "table", "write", "exact") in got
    assert ("shipments", "table", "read", "exact") in got
    assert ("warehouses", "table", "delete", "exact") in got
    assert ("accounts", "table", "maps", "exact") in got
    assert ("accounts", "table", "read", "inferred") in got
    assert ("accounts", "table", "delete", "inferred") in got
    accounts = next(c for c in result.components if c.name == "accounts")
    assert accounts.attributes["fields"] == ["id", "display_name"]


def test_express_fastify_and_jobs(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "server.js": """
                const express = require("express");
                const app = express();
                const router = express.Router();
                app.get("/health", (req, res) => res.send("ok"));
                router.post("/orders", createOrder);
                app.route("/items/:id").get(getItem).delete(removeItem);
                app.use("/api", router);
            """,
            "fast.ts": """
                import Fastify from "fastify";
                const server = Fastify();
                server.get("/ping", async () => "pong");
                server.route({ method: ["GET", "POST"], url: "/things", handler: async () => [] });
            """,
            "jobs.ts": """
                import { Worker } from "bullmq";
                import cron from "node-cron";
                import Queue from "bull";
                import { Agenda } from "agenda";

                new Worker("emails", async (job) => {});
                cron.schedule("0 * * * *", () => {});
                const video = new Queue("video");
                video.process(async (job) => {});
                const agenda = new Agenda();
                agenda.define("cleanup", async () => {});
            """,
            "App.tsx": """
                import React from "react";
                export const App = () => <div className="x">{"SELECT * FROM nothing"}</div>;
            """,
        },
    )
    endpoints = component_names(result, "endpoint")
    assert {"GET /health", "POST /orders", "GET /items/:id", "DELETE /items/:id",
            "GET /ping", "GET POST /things"} <= endpoints  # fmt: skip
    jobs = component_names(result, "job")
    assert {"emails", "cron 0 * * * *", "video", "cleanup"} <= jobs
    assert not facts(result, path="App.tsx")  # a string that looks like SQL is not a query
    assert next(f.status.value for f in result.files if f.path == "App.tsx") == "analyzed"


def test_js_migrations(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "migrations/20240101_init.js": """
                exports.up = function (knex) {
                  return knex.schema.createTable("tickets", (t) => { t.increments("id"); });
                };
                exports.down = (knex) => knex.schema.dropTable("tickets");
            """,
            "db/migrations/20240102-add.js": """
                module.exports = {
                  async up(queryInterface, Sequelize) {
                    await queryInterface.addColumn("tickets", "priority", Sequelize.INTEGER);
                  },
                  async down(queryInterface) {
                    await queryInterface.removeColumn("tickets", "priority");
                  },
                };
            """,
            "src/migration/1700000000000-Init.ts": """
                import { MigrationInterface, QueryRunner } from "typeorm";
                export class Init1700000000000 implements MigrationInterface {
                  async up(q: QueryRunner) { await q.query("CREATE TABLE audit (id int)"); }
                  async down(q: QueryRunner) { await q.query("DROP TABLE audit"); }
                }
            """,
        },
    )
    assert sorted(m.tool for m in result.migrations) == ["knex", "sequelize", "typeorm"]
    got = summary(result)
    assert ("tickets", "table", "ddl", "exact") in got
    assert ("audit", "table", "ddl", "exact") in got
    ticket_cols = {f for fact in facts(result, name="tickets") for f in fact.target.fields}
    assert ticket_cols == {"priority"}
