import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const ANALYSIS_ID = "0190a000-0000-7000-8000-0000000000a1";
const ID = "0190a000-0000-7000-8000-0000000000f1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const assessment = {
  id: ID, connection_id: ID, analysis_id: ANALYSIS_ID, verdict: "inconclusive", risk: "unknown",
  confidence: "low", created_at: "2026-01-05T00:00:00Z", strategy: "undetermined",
  confidence_reasons: ["No workload statistics."], recommendations: ["Run an experiment."],
  reasons: [{ level: "inconclusive", code: "evidence_missing", detail: "Required evidence is missing: workload." }],
  duration_s: null, write_blocking_s: [1, 2], extra_disk_bytes: null, measured_size_change_bytes: null,
  operations: [], workload: [], missing_evidence: ["workload"], required_evidence: ["workload"],
  max_write_blocking_s: null, not_estimated: ["replication lag"], evidence: [], assumptions: [],
};

describe("deployment risk", () => {
  it("sends the policy and never presents an unknown as a number", async () => {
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
      http.get(`${PROJECT}/change-analyses`, () =>
        HttpResponse.json({
          items: [{ id: ANALYSIS_ID, migration_path: null, content_sha256: "abcdef0123", created_at: "2026-01-05T00:00:00Z" }],
          next_cursor: null,
        }),
      ),
      http.get(`${PROJECT}/risk-assessments`, () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get(`${PROJECT}/risk-assessments/${ID}`, () => HttpResponse.json(assessment)),
      http.post(`${PROJECT}/risk-assessments`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json(assessment, { status: 201 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/risk`);
    const user = userEvent.setup();
    const assess = await screen.findByRole("button", { name: "Assess risk" });
    await user.click(screen.getByRole("checkbox", { name: "Experiment" }));
    await user.type(screen.getByLabelText(/write blocking/), "10");
    await user.click(assess);
    const view = await screen.findByRole("region", { name: "Risk assessment" });
    expect(posted).toEqual([{
      analysis_id: ANALYSIS_ID, max_write_blocking_s: 10,
      required_evidence: ["application_impact", "workload", "compatibility", "contracts", "experiment"],
    }]);
    expect(within(view).getAllByText("unknown").length).toBeGreaterThan(0);
    expect(within(view).getByText("Required evidence is missing: workload.")).toBeInTheDocument();
  });
});
