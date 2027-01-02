import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONNECTION_ID = "0190a000-0000-7000-8000-0000000000c1";
const ID = "0190a000-0000-7000-8000-0000000000e1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const summary = {
  id: ID, connection_id: CONNECTION_ID, job_id: null, label: "drop index", status: "completed",
  cleaned: true, error: null, created_at: "2026-01-05T00:00:00Z", finished_at: null,
};
const measure = { runs: 20, rows: 1, min_ms: 1, p50_ms: 1, p95_ms: 2, mean_ms: 1, plan: null, error: null };
const experiment = {
  ...summary,
  sandbox_name: "dbcl_exp_x",
  spec: { change: "DROP INDEX i", queries: ["SELECT 1"], iterations: 20 },
  result: {
    isolation: "disposable database", engine: "postgresql", version: "16.4", outcome: "slower",
    steps: [{ statement: "DROP INDEX i", duration_ms: 3, error: null }],
    queries: [{ query: "SELECT 1", outcome: "slower", before: measure, after: { ...measure, p50_ms: 9 }, rows_changed: false }],
    size_before_bytes: 1, size_after_bytes: 1, notes: ["Times are client-side."], cleaned: true,
  },
};

function handlers(posted: unknown[] = []) {
  return [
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
        items: [
          { id: CONNECTION_ID, name: "test-db", adapter_id: "postgresql", environment: "test" },
          { id: "0190a000-0000-7000-8000-0000000000c2", name: "live-db", adapter_id: "postgresql", environment: "production" },
        ],
        total: 2, limit: 50, offset: 0,
      }),
    ),
    http.get(`${PROJECT}/experiments`, () => HttpResponse.json({ items: [summary], next_cursor: null })),
    http.get(`${PROJECT}/experiments/${ID}`, () => HttpResponse.json(experiment)),
    http.post(`${PROJECT}/experiments`, async ({ request }) => {
      posted.push(await request.json());
      return HttpResponse.json(
        { type: "about:blank", title: "Conflict", status: 409, detail: "Already running.", code: "conflict" },
        { status: 409 },
      );
    }),
  ];
}

describe("experiments", () => {
  it("requires authorisation, offers no production database and shows the measurements", async () => {
    const posted: unknown[] = [];
    server.use(...signedIn(), ...handlers(posted));
    renderAt(`/orgs/${ORG_ID}/experiments`);
    const user = userEvent.setup();
    const run = await screen.findByRole("button", { name: "Run experiment" });
    expect(screen.queryByRole("option", { name: /live-db/ })).toBeNull();
    await user.type(screen.getByLabelText("Change (SQL)"), "DROP INDEX i");
    await user.type(screen.getByLabelText("Workload queries"), "SELECT 1; SELECT 2;");
    expect(run).toBeDisabled();
    await user.click(screen.getByRole("checkbox"));
    await user.type(screen.getByLabelText("Table to fill with made-up rows"), "orders");
    await user.type(screen.getByLabelText("Made-up rows"), "500");
    await user.click(run);
    expect(await screen.findByText("Already running.")).toBeInTheDocument();
    expect(posted).toEqual([{
      connection_id: CONNECTION_ID, label: "", change: "DROP INDEX i",
      queries: ["SELECT 1", "SELECT 2"], iterations: 20, generate: [{ table: "orders", rows: 500 }], authorized: true,
    }]);
    await user.click(screen.getByRole("button", { name: "drop index" }));
    const view = await screen.findByRole("region", { name: "Experiment result" });
    expect(within(view).getByText("9.00 ms")).toBeInTheDocument();
    expect(within(view).getByRole("link", { name: "Download report" })).toBeInTheDocument();
  });

  it("offers no way to run without the permission", async () => {
    server.use(...signedIn("analyst", ["org.read", "project.read", "experiment.read"]), ...handlers());
    renderAt(`/orgs/${ORG_ID}/experiments`);
    expect(await screen.findByText(/can read experiments but not run them/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Run experiment" })).toBeNull();
  });
});

const rehearsal = {
  ...summary,
  label: "lost connection",
  sandbox_name: "dbcl_exp_y",
  spec: { change: "DROP INDEX i", failure: "interruption", after_statement: 1, transactional: false, recovery: "rerun" },
  result: {
    isolation: "disposable database", engine: "postgresql", version: "16.4", outcome: "recovery_failed",
    broken_contracts: ["customer known"], notes: [], cleaned: true,
    phases: [{ name: "failure", steps: [], state: "partially_applied", differences: ["missing: index i"], contracts: [] }],
  },
};

describe("failure rehearsal", () => {
  it("sends the chosen failure and shows what was left behind", async () => {
    const posted: unknown[] = [];
    server.use(
      ...signedIn(),
      ...handlers(),
      http.get(`${PROJECT}/rehearsals`, () =>
        HttpResponse.json({ items: [{ ...summary, label: "lost connection" }], next_cursor: null }),
      ),
      http.get(`${PROJECT}/rehearsals/${ID}`, () => HttpResponse.json(rehearsal)),
      http.post(`${PROJECT}/rehearsals`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json(
          { type: "about:blank", title: "Conflict", status: 409, detail: "Already running.", code: "conflict" },
          { status: 409 },
        );
      }),
    );
    renderAt(`/orgs/${ORG_ID}/rehearsals`);
    const user = userEvent.setup();
    const run = await screen.findByRole("button", { name: "Run rehearsal" });
    await user.type(screen.getByLabelText("Change (SQL)"), "DROP INDEX i");
    await user.selectOptions(screen.getByLabelText("Failure"), "lock_timeout");
    await user.type(screen.getByLabelText("Locked table"), "public.orders");
    expect(run).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /I authorise/ }));
    await user.click(run);
    expect(await screen.findByText("Already running.")).toBeInTheDocument();
    expect(posted).toEqual([
      expect.objectContaining({ failure: "lock_timeout", lock_table: "public.orders", recovery: "rerun", authorized: true }),
    ]);
    await user.click(screen.getByRole("button", { name: "lost connection" }));
    const view = await screen.findByRole("region", { name: "Rehearsal result" });
    expect(within(view).getByText("missing: index i")).toBeInTheDocument();
    expect(within(view).getByText(/customer known/)).toBeInTheDocument();
  });
});
