import { Router } from "express";

import { prisma, redis, reviews } from "../lib/clients.js";

export const products = Router();

products.get("/products", async (_req, res) => {
  const cached = await redis.get("catalogue:all");
  if (cached) return res.json(JSON.parse(cached));
  const items = await prisma.product.findMany({ where: { active: true }, include: { inventory: true } });
  await redis.set("catalogue:all", JSON.stringify(items), "EX", 60);
  res.json(items);
});

products.get("/products/:sku", async (req, res) => {
  const product = await prisma.product.findUnique({ where: { sku: req.params.sku } });
  if (!product) return res.sendStatus(404);
  const recent = await reviews.find({ sku: req.params.sku, approved: true }).limit(10).toArray();
  res.json({ ...product, reviews: recent });
});

products.post("/products/:sku/reviews", async (req, res) => {
  await reviews.insertOne({ sku: req.params.sku, rating: req.body.rating, text: req.body.text, approved: false });
  res.status(202).end();
});

products.get("/products/:sku/stock", async (req, res) => {
  const rows = await prisma.$queryRaw`
    SELECT i.on_hand - i.reserved AS available
    FROM inventory i JOIN products p ON p.id = i.product_id
    WHERE p.sku = ${req.params.sku}`;
  res.json(rows);
});
