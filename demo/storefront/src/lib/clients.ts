import { PrismaClient } from "@prisma/client";
import Redis from "ioredis";
import { MongoClient } from "mongodb";

export const prisma = new PrismaClient();

export const redis = new Redis(process.env.DEMO_REDIS_URL ?? "redis://localhost:6379/0");

const mongo = new MongoClient(process.env.DEMO_MONGO_URL!);
export const reviews = mongo.db("demo_shop").collection("product_reviews");
