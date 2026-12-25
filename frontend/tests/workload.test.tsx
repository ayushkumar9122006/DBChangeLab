import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONNECTION_ID = "0190a000-0000-7000-8000-0000000000c1";
const CAPTURE_ID = "0190a000-0000-7000-8000-0000000000d1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const summary = {
  id: CAPTURE_ID, connection_id: CONNECTION_ID, label: "baseline", engine: "postgresql",
  server_version: "16.4", stats_since: null, query_count: 0, created_at: "2026-01-05T00:00:00Z",
};
const capture = {
  ...summary, queries: [], tables: [], indexes: [],
  limitations: ["Query statistics not available: the pg_stat_statements extension is not installed."],
  recommendations: [{
    kind: "unused_index", table: "public.orders", confidence: "low",
    problem: "Index i on public.orders has not been used.", evidence: ["0 scans counted"],
    change: 'DROP INDEX CONCURRENTLY "public"."i";', benefit: "Less write work.",
    downside: "Replicas may use it.", verification: "Check every replica.",
  }],
};

const handlers = () => [
  http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
    HttpResponse.json({
      items: [{
        id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
        created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
      }],
      total: 1, limit: 50, offset: 0,
    }),
  ),
  http.get(`${PROJECT}/connections`, () =>
    HttpResponse.json({
      items: [{ id: CONNECTION_ID, name: "orders-db", adapter_id: "postgresql", environment: "development" }],
      total: 1, limit: 50, offset: 0,
    }),
  ),
  http.get(`${PROJECT}/workload-captures`, () => HttpResponse.json({ items: [summary], next_cursor: null })),
  http.get(`${PROJECT}/workload-captures/${CAPTURE_ID}`, () => HttpResponse.json(capture)),
  http.post(`${PROJECT}/connections/${CONNECTION_ID}/explain`, () =>
    HttpResponse.json({
      nodes: [{ depth: 0, operation: "Seq Scan", relation: "orders", index: null, rows: 5, cost: 1 }],
      warnings: ["Sequential scan of orders (about 5 rows returned)."],
      analyzed: false,
    }),
  ),
];

describe("workload intelligence", () => {
  it("shows limitations and evidence, and explains a query", async () => {
    server.use(...signedIn(), ...handlers());
    renderAt(`/orgs/${ORG_ID}/workload`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "baseline" }));
    const view = await screen.findByRole("region", { name: "Capture result" });
    expect(within(view).getByText(/pg_stat_statements extension is not installed/)).toBeInTheDocument();
    expect(within(view).getByText("0 scans counted")).toBeInTheDocument();
    expect(within(view).getByText("low confidence")).toBeInTheDocument();
    await user.type(screen.getByLabelText("SELECT statement"), "SELECT * FROM orders");
    await user.click(screen.getByRole("button", { name: "Explain" }));
    const plan = await screen.findByRole("region", { name: "Query plan" });
    expect(within(plan).getByText(/Seq Scan on orders/)).toBeInTheDocument();
  });

  it("offers neither capturing nor explaining without the permission", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "workload.read"]), ...handlers());
    renderAt(`/orgs/${ORG_ID}/workload`);
    expect(await screen.findByText(/can read captures but not take them/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Explain" })).toBeNull();
  });
});
