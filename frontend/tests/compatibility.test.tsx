import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONNECTION_ID = "0190a000-0000-7000-8000-0000000000c1";
const REPO_ID = "0190a000-0000-7000-8000-0000000000c2";
const REPORT_ID = "0190a000-0000-7000-8000-0000000000f1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const page = (items: unknown[]) => ({ items, total: items.length, limit: 50, offset: 0 });
const scan = (id: string, sha: string) => ({ id, ref: "main", commit_sha: sha, created_at: "2026-01-02T00:00:00Z" });

const cells = (old: string, transitional: string, next: string) => ({
  old: { status: old, issues: 0 },
  transitional: { status: transitional, issues: 0 },
  new: { status: next, issues: next === "breaks" ? 1 : 0 },
});

const report = {
  id: REPORT_ID, connection_id: CONNECTION_ID, source_kind: "sql", migration_path: null,
  content_sha256: "a".repeat(64), engine: "postgresql", recommended: "expand_contract", issue_count: 1,
  created_at: "2026-01-05T00:00:00Z", snapshot_version: 1, applications: [], schema_versions: [],
  matrix: [
    { service: "acme/shop", app_version: "old", cells: cells("no_issue_found", "no_issue_found", "breaks") },
    { service: "acme/shop", app_version: "new", cells: cells("breaks", "no_issue_found", "no_issue_found") },
  ],
  scenarios: [{
    code: "expand_contract", title: "Expand, roll out, then contract", verdict: "no_issue_found",
    steps: [{
      app_version: "old", schema_version: "transitional", label: "expanded", status: "no_issue_found",
      blocking_services: [],
    }],
    background_jobs_at_risk: ["orders.expire_pending"],
  }],
  issues: [{
    code: "missing_column", severity: "breaks", message: "Uses orders.status, which this schema does not have.",
    service: "acme/shop", app_version: "old", schema_version: "new", table: "orders", column: "status",
    component: "GET /customers/top", component_kind: "endpoint", path: "app/main.py", line: 30,
    certainty: "exact", url: "https://github.com/acme/shop/blob/abc/app/main.py#L30",
  }],
  existing_mismatches: [], expand: [], contract: [], sequence: ["contract: drop orders.status"],
  problems: [], limitations: ["An application version is one static scan."],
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
    http.get(`${PROJECT}/migrations`, () => HttpResponse.json([])),
    http.get(`${PROJECT}/repositories`, () => HttpResponse.json([{ id: REPO_ID, full_name: "acme/shop" }])),
    http.get(`${PROJECT}/repositories/${REPO_ID}/scans`, () =>
      HttpResponse.json({ items: [scan("scan-2", "bbbbbbb"), scan("scan-1", "aaaaaaa")], next_cursor: null }),
    ),
    http.get(`${PROJECT}/compatibility-reports`, () => HttpResponse.json({ items: [], next_cursor: null })),
    http.get(`${PROJECT}/compatibility-reports/${REPORT_ID}`, () => HttpResponse.json(report)),
    http.post(`${PROJECT}/compatibility-reports`, async ({ request }) => {
      posted.push(await request.json());
      return HttpResponse.json(report, { status: 201 });
    }),
  ];
}

describe("compatibility simulator", () => {
  it("compares chosen versions and shows the matrix, scenarios and failures", async () => {
    const posted: unknown[] = [];
    server.use(...signedIn(), ...handlers(posted));
    renderAt(`/orgs/${ORG_ID}/compatibility`);
    const user = userEvent.setup();
    await user.selectOptions(await screen.findByLabelText("Running version of acme/shop"), "scan-1");
    await user.selectOptions(screen.getByLabelText("New version of acme/shop"), "scan-2");
    await user.type(screen.getByLabelText("SQL"), "ALTER TABLE orders DROP COLUMN status");
    await user.click(screen.getByRole("button", { name: "Compare versions" }));

    const view = await screen.findByRole("region", { name: "Compatibility report" });
    expect(posted).toEqual([{
      connection_id: CONNECTION_ID,
      sql: "ALTER TABLE orders DROP COLUMN status",
      applications: [{ repository_id: REPO_ID, old_scan_id: "scan-1", new_scan_id: "scan-2" }],
    }]);
    expect(within(view).getByText("Recommended: Expand, roll out, then contract")).toBeInTheDocument();
    expect(within(view).getAllByText("Breaks").length).toBeGreaterThan(0);
    expect(within(view).getByText(/Background workers.*orders\.expire_pending/)).toBeInTheDocument();
    expect(within(view).getByRole("link", { name: "app/main.py:30" })).toBeInTheDocument();
  });

  it("does not offer to compare without the permission", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "change.read"]), ...handlers());
    renderAt(`/orgs/${ORG_ID}/compatibility`);
    expect(await screen.findByText(/can read reports but not create them/)).toBeInTheDocument();
  });
});
