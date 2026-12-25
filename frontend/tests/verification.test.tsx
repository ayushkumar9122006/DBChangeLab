import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const ID = "0190a000-0000-7000-8000-0000000000f2";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;
const ref = { id: ID, created_at: "2026-01-05T00:00:00Z" };

const summary = { id: ID, connection_id: ID, assessment_id: ID, label: "add note", outcome: "fail", created_at: "2026-01-05T00:00:00Z" };
const detail = {
  ...summary,
  baseline: { snapshot: ref, workload: null, contracts: ref },
  runs: [{
    verified_at: "2026-01-06T00:00:00Z", deployed_at: "2026-01-05T01:00:00Z", outcome: "fail",
    reasons: [{ level: "fail", detail: "Not visible in the schema: create index orders." }],
    operations: [{ operation: "create index orders", state: "not_applied" }], unexpected_changes: [],
    queries: null, contracts: null, error_rate: null, evidence: {}, not_checked: ["locks"],
    prediction: { verdict: "warning", duration_s: [1, 2], actual_duration_s: null, duration_result: null },
  }],
};

describe("post-deployment verification", () => {
  it("needs an override for a blocked change and shows what is missing", async () => {
    const posted: unknown[] = [];
    server.use(
      ...signedIn(),
      http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
        HttpResponse.json({
          items: [{
            id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
            created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
          }],
          total: 1, limit: 50, offset: 0,
        }),
      ),
      http.get(`${PROJECT}/risk-assessments`, () =>
        HttpResponse.json({
          items: [{ id: ID, verdict: "block", risk: "critical", created_at: "2026-01-05T00:00:00Z" }],
          next_cursor: null,
        }),
      ),
      http.get(`${PROJECT}/verifications`, () => HttpResponse.json({ items: [summary], next_cursor: null })),
      http.get(`${PROJECT}/verifications/${ID}`, () => HttpResponse.json(detail)),
      http.post(`${PROJECT}/verifications`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json(detail, { status: 201 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/verification`);
    const user = userEvent.setup();
    const record = await screen.findByRole("button", { name: "Record approval and baseline" });
    await user.click(screen.getByRole("checkbox", { name: /I approve/ }));
    expect(record).toBeDisabled();
    await user.click(screen.getByRole("checkbox", { name: /Approve anyway/ }));
    await user.click(record);
    const view = await screen.findByRole("region", { name: "Verification" });
    expect(posted).toEqual([{ assessment_id: ID, label: "", approved: true, override_block: true }]);
    expect(within(view).getByText("Not visible in the schema: create index orders.")).toBeInTheDocument();
    expect(within(view).getByText(/no workload capture/)).toBeInTheDocument();
    expect(within(view).getByText(/not reported/)).toBeInTheDocument();
  });
});
