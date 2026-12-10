import { Worker } from "bullmq";
import cron from "node-cron";

import { prisma, redis, reviews } from "../lib/clients.js";

export const checkoutWorker = new Worker(
  "checkout",
  async (job) => {
    const { sessionId, items } = job.data as { sessionId: string; items: Record<string, string> };
    for (const sku of Object.keys(items)) {
      await prisma.inventory.updateMany({ where: { product: { sku } }, data: { reserved: { decrement: 1 } } });
    }
    await redis.set(`checkout:${sessionId}:status`, "done", "EX", 3600);
  },
  { connection: { url: process.env.DEMO_REDIS_URL } },
);

// Nightly: drop unapproved reviews older than 30 days and refresh the catalogue cache.
cron.schedule("15 3 * * *", async () => {
  const cutoff = new Date(Date.now() - 30 * 86400 * 1000);
  await reviews.deleteMany({ approved: false, createdAt: { $lt: cutoff } });
  await redis.del("catalogue:all");
});
