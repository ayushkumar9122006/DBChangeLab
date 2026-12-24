import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONNECTION_ID = "0190a000-0000-7000-8000-0000000000c1";
const RUN_ID = "0190a000-0000-7000-8000-0000000000a1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;
const page = (items: unknown[]) => ({ items, total: items.length, limit: 50, offset: 0 });

const summary = {
  id: RUN_ID, connection_id: CONNECTION_ID, label: "before", engine: "postgresql",
  server_version: "16.4", verdict: "block", counts: { violated: 1 }, created_at: "2026-01-05T00:00:00Z",
};
const run = {
  ...summary,
  results: [{
    contract_id: "k1", name: "total is not negative", version: 1, severity: "high", table: "orders",
    rule: { type: "range", column: "total", minimum: 0 }, outcome: "violated", total: 10, violations: 2,
    value: null, samples: [{ id: 4, total: "-1.00" }], statement: "SELECT 1", error: null,
  }],
};

function handlers(posted: unknown[] = []) {
  return [
    http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
      HttpResponse.json(page([{
        id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
        created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
      }])),
    ),
    http.get(`${PROJECT}/connections`, () =>
      HttpResponse.json(page([{ id: CONNECTION_ID, name: "orders-db", adapter_id: "postgresql", environment: "development" }])),
    ),
    http.get(`${PROJECT}/contracts`, () => HttpResponse.json([])),
    http.post(`${PROJECT}/contracts`, async ({ request }) => {
      posted.push(await request.json());
      return HttpResponse.json({}, { status: 201 });
    }),
    http.get(`${PROJECT}/contract-runs`, () => HttpResponse.json({ items: [summary], next_cursor: null })),
    http.get(`${PROJECT}/contract-runs/${RUN_ID}`, () => HttpResponse.json(run)),
  ];
}

describe("data contracts", () => {
  it("defines a contract and shows a run with its evidence", async () => {
    const posted: unknown[] = [];
    server.use(...signedIn(), ...handlers(posted));
    renderAt(`/orgs/${ORG_ID}/contracts`);
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Name"), "total is not negative");
    await user.type(screen.getByLabelText("Table"), "orders");
    await user.selectOptions(screen.getByLabelText("Rule type"), "range");
    await user.type(screen.getByLabelText("Column"), "total");
    await user.type(screen.getByLabelText("Minimum"), "0");
    await user.click(screen.getByRole("button", { name: "Add contract" }));
    await user.click(await screen.findByRole("button", { name: "before" }));
    const view = await screen.findByRole("region", { name: "Run result" });
    expect(posted).toEqual([{
      name: "total is not negative", table: "orders", severity: "high", description: "",
      rule: { type: "range", column: "total", minimum: 0, maximum: null },
    }]);
    expect(within(view).getByText("2 violation(s) in 10 row(s)")).toBeInTheDocument();
    expect(within(view).getByRole("link", { name: "Download evidence report" })).toBeInTheDocument();
  });

  it("offers neither editing nor running without the permissions", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "contract.read"]), ...handlers());
    renderAt(`/orgs/${ORG_ID}/contracts`);
    expect(await screen.findByText(/can read results but not run contracts/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add contract" })).toBeNull();
  });
});
