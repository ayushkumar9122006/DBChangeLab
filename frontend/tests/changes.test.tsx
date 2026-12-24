import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, problem, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONNECTION_ID = "0190a000-0000-7000-8000-0000000000c1";
const REPO_ID = "0190a000-0000-7000-8000-0000000000c2";
const ANALYSIS_ID = "0190a000-0000-7000-8000-0000000000e1";
const ORGS = `*/api/v1/organizations/${ORG_ID}`;
const PROJECT = `${ORGS}/projects/${PROJECT_ID}`;
const PATH = "migrations/versions/0003_drop_status.py";

const page = (items: unknown[]) => ({ items, total: items.length, limit: 50, offset: 0 });

const analysis = {
  id: ANALYSIS_ID, connection_id: CONNECTION_ID, source_kind: "sql", migration_path: null,
  content_sha256: "a".repeat(64), engine: "postgresql", server_version: "16.4",
  analysis_version: "1.0.0", risk_level: "unknown", conclusive: false, finding_counts: {},
  snapshot_id: null, scan_id: null, graph_id: null, created_at: "2026-01-05T00:00:00Z",
  snapshot_version: 2, graph_version: null,
  checks: [{ name: "application_impact", status: "skipped", reason: "No dependency graph has been built." }],
  operations: [{
    index: 0, kind: "drop_column", line: 1, description: "drop column orders.status", table: "public.orders",
    column: "status", status: "applies", status_detail: null, estimated_rows: 10,
    behaviour: { work: "metadata", lock: "ACCESS EXCLUSIVE", blocks_reads: true, blocks_writes: true, algorithm: null, note: null },
  }],
  findings: [{
    code: "data_loss", severity: "high", title: "Drops the column public.orders.status",
    detail: "Its values cannot be recovered.", recommendation: "Expand and contract.", operation: 0,
    confidence: "high", evidence: [],
  }],
  impact: [{
    operation: 0, object: "status", node_id: 2, counts: { confirmed: 1 }, total: 1,
    items: [{
      node_id: 3, kind: "endpoint", label: "GET /customers/top", certainty: "confirmed", direct: true,
      path: "app/main.py", line: 30, edge_id: 1, url: "https://github.com/acme/shop/blob/abc/app/main.py#L30",
    }],
  }],
  limitations: ["Migrations are read statically; nothing is executed."],
};

function handlers(posted: unknown[] = []) {
  return [
    http.get(`${ORGS}/projects`, () =>
      HttpResponse.json(page([{
        id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
        created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
      }])),
    ),
    http.get(`${PROJECT}/connections`, () =>
      HttpResponse.json(page([{ id: CONNECTION_ID, name: "orders-db", adapter_id: "postgresql", environment: "development" }])),
    ),
    http.get(`${PROJECT}/migrations`, () =>
      HttpResponse.json([{
        repository_id: REPO_ID, repository: "acme/shop", commit_sha: "abc", needs_rescan: false,
        chains: [{
          tool: "alembic", directory: "migrations/versions", problems: [],
          migrations: [{ path: PATH, version: "0003", revision: "0003", head: true, operation_count: 1 }],
        }],
      }]),
    ),
    http.get(`${PROJECT}/change-analyses`, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`${PROJECT}/change-analyses/${ANALYSIS_ID}`, () => HttpResponse.json(analysis)),
    http.post(`${PROJECT}/change-analyses`, async ({ request }) => {
      const body = (await request.json()) as { sql?: string };
      posted.push(body);
      if (body.sql === "nonsense") return problem(422, "invalid_input", "The text contains no SQL statements.");
      return HttpResponse.json(analysis, { status: 201 });
    }),
  ];
}

describe("change impact lab", () => {
  it("analyses proposed SQL and shows findings, affected code and what was not checked", async () => {
    const posted: unknown[] = [];
    server.use(...signedIn(), ...handlers(posted));
    renderAt(`/orgs/${ORG_ID}/change-impact`);
    const user = userEvent.setup();
    await user.click(await screen.findByLabelText("Proposed SQL"));
    await user.type(screen.getByLabelText("SQL"), "ALTER TABLE orders DROP COLUMN status");
    await user.click(screen.getByRole("button", { name: "Analyse" }));

    const result = await screen.findByRole("region", { name: "Analysis result" });
    expect(posted).toEqual([{ connection_id: CONNECTION_ID, sql: "ALTER TABLE orders DROP COLUMN status" }]);
    expect(within(result).getByText("unknown")).toBeInTheDocument();
    expect(within(result).getByText(/Inconclusive/)).toBeInTheDocument();
    expect(within(result).getByText("skipped")).toBeInTheDocument();
    expect(within(result).getByText("Drops the column public.orders.status")).toBeInTheDocument();
    expect(within(result).getByRole("link", { name: "app/main.py:30" })).toHaveAttribute(
      "href", "https://github.com/acme/shop/blob/abc/app/main.py#L30",
    );
  });

  it("analyses a repository migration and reports API errors", async () => {
    const posted: unknown[] = [];
    server.use(...signedIn(), ...handlers(posted));
    renderAt(`/orgs/${ORG_ID}/change-impact`);
    const user = userEvent.setup();
    await screen.findByRole("option", { name: /0003_drop_status\.py \(head\)/ });
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    await screen.findByRole("region", { name: "Analysis result" });
    expect(posted[0]).toEqual({ connection_id: CONNECTION_ID, repository_id: REPO_ID, path: PATH });

    await user.click(screen.getByLabelText("Proposed SQL"));
    await user.type(screen.getByLabelText("SQL"), "nonsense");
    await user.click(screen.getByRole("button", { name: "Analyse" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("no SQL statements");
  });

  it("does not offer to analyse without the permission", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "change.read"]), ...handlers());
    renderAt(`/orgs/${ORG_ID}/change-impact`);
    expect(await screen.findByText(/can read analyses but not run them/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Analyse" })).toBeNull();
  });
});
