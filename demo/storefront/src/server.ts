import express from "express";

import { cart } from "./routes/cart.js";
import { products } from "./routes/products.js";
import "./jobs/workers.js";

const app = express();
app.use(express.json());
app.use(products);
app.use(cart);

app.get("/healthz", (_req, res) => {
  res.json({ ok: true });
});

app.listen(Number(process.env.PORT ?? 3000));
