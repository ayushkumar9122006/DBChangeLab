import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const ID = "0190a000-0000-7000-8000-0000000000f4";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

describe("assistant", () => {
  it("answers from evidence and hides asking without a provider", async () => {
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
          items: [{ id: ID, migration_path: "001.sql", content_sha256: "a".repeat(64),
                    created_at: "2026-01-05T00:00:00Z" }],
          next_cursor: null,
        }),
      ),
      http.get(`*/api/v1/organizations/${ORG_ID}/assistant`, () =>
        HttpResponse.json({ provider_configured: false, enabled: false, model: null }),
      ),
      http.post(`${PROJECT}/assistant/explain`, () =>
        HttpResponse.json({
          statements: [{ kind: "fact", text: "Verdict block.", evidence: ["E1"] }],
          evidence: [{ id: "E1", section: "verdict", text: "Risk verdict block.",
                       link: `risk?assessment=${ID}` }],
          provenance: { source: "rules", model: null, prompt_version: null,
                        evidence_sha256: "x", evidence_items: 4, evidence_omitted: 0 },
        }),
      ),
    );
    renderAt(`/orgs/${ORG_ID}/assistant`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Why is it risky?" }));
    const view = await screen.findByRole("region", { name: "Answer" });
    expect(within(view).getByRole("link", { name: "E1" })).toHaveAttribute(
      "href",
      `/orgs/${ORG_ID}/risk?project=${PROJECT_ID}&assessment=${ID}`,
    );
    expect(within(view).getByText(/no model was used/)).toBeInTheDocument();
    expect(screen.getByText(/No AI provider is configured/)).toBeInTheDocument();
    expect(screen.queryByRole("textbox", { name: "Question" })).toBeNull();
  });
});
