import { Router } from "express";

import { prisma, redis } from "../lib/clients.js";
import { checkoutQueue } from "../jobs/queues.js";

export const cart = Router();

cart.post("/cart/:sessionId/items", async (req, res) => {
  await redis.hset(`cart:${req.params.sessionId}`, req.body.sku, req.body.quantity);
  await redis.expire(`cart:${req.params.sessionId}`, 86400);
  res.status(204).end();
});

cart.post("/cart/:sessionId/checkout", async (req, res) => {
  const items = await redis.hgetall(`cart:${req.params.sessionId}`);
  for (const [sku, quantity] of Object.entries(items)) {
    await prisma.inventory.updateMany({
      where: { product: { sku } },
      data: { reserved: { increment: Number(quantity) } },
    });
  }
  await checkoutQueue.add("checkout", { sessionId: req.params.sessionId, items });
  await redis.del(`cart:${req.params.sessionId}`);
  res.status(202).end();
});
