import { Queue } from "bullmq";

export const checkoutQueue = new Queue("checkout", {
  connection: { url: process.env.DEMO_REDIS_URL },
});
