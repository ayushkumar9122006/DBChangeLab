import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const ID = "0190a000-0000-7000-8000-0000000000f3";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const summary = {
  id: ID, analysis_id: ID, sha256: "abcdef0123456789", verdict: "inconclusive",
  outcome: null, created_at: "2026-01-05T00:00:00Z",
};

describe("change passports", () => {
  it("creates a passport and names the sections without evidence", async () => {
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
          items: [{ id: ID, migration_path: "001_add.sql", content_sha256: "a".repeat(64),
                    created_at: "2026-01-05T00:00:00Z" }],
          next_cursor: null,
        }),
      ),
      http.get(`${PROJECT}/passports`, () => HttpResponse.json({ items: [], next_cursor: null })),
      http.get(`${PROJECT}/passports/${ID}`, () =>
        HttpResponse.json({ ...summary, document: {}, unavailable: ["data_contracts"] }),
      ),
      http.post(`${PROJECT}/passports`, async ({ request }) => {
        posted.push(await request.json());
        return HttpResponse.json({ ...summary, document: {}, unavailable: [] }, { status: 201 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/passports`);
    await userEvent.setup().click(await screen.findByRole("button", { name: "Create passport" }));
    const view = await screen.findByRole("region", { name: "Passport" });
    expect(posted).toEqual([{ analysis_id: ID }]);
    expect(within(view).getByText("No evidence for: data contracts.")).toBeInTheDocument();
    expect(within(view).getByRole("link", { name: "Download HTML" })).toHaveAttribute(
      "href",
      `/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}/passports/${ID}/export/html`,
    );
  });
});
