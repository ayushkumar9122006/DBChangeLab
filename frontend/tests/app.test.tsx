import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";

const emptyProjects = http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
  HttpResponse.json({ items: [], next_cursor: null }),
);

describe("application shell", () => {
  it("sends users without an organization to onboarding", async () => {
    server.use(...signedIn());
    server.use(http.get("*/api/v1/organizations", () => HttpResponse.json([])));
    renderAt("/");
    expect(
      await screen.findByRole("heading", { name: "Create an organization" }),
    ).toBeInTheDocument();
  });

  it("marks unimplemented sections as planned instead of linking to them", async () => {
    server.use(...signedIn(), emptyProjects);
    renderAt(`/orgs/${ORG_ID}`);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).getByRole("link", { name: "Projects" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Database Connections" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Database Explorer" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Schema Intelligence" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Dependency Graph" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Change Impact Lab" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Compatibility Simulator" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Data Contracts" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Workload Intelligence" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Experiments & Benchmarks" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Failure Rehearsal" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Deployment Risk" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Post-Deployment Verification" })).toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Change Passports" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: /AI Assistant/ })).toBeNull();
    const planned = within(nav).getByText("AI Assistant").closest("[aria-disabled]");
    expect(planned).toHaveAttribute("aria-disabled", "true");
  });

  it("shows honest empty states on the overview", async () => {
    server.use(...signedIn(), emptyProjects);
    renderAt(`/orgs/${ORG_ID}`);
    expect(await screen.findByText(/metadata snapshots and schema diffs/)).toBeInTheDocument();
    expect(screen.getByText(/in the Change Impact Lab/)).toBeInTheDocument();
  });

  it("reports organizations the user cannot access", async () => {
    server.use(...signedIn());
    server.use(
      http.get(`*/api/v1/organizations/${ORG_ID}`, () =>
        HttpResponse.json(
          { status: 404, code: "not_found", title: "Not found", detail: "Organization not found." },
          { status: 404 },
        ),
      ),
    );
    renderAt(`/orgs/${ORG_ID}/projects`);
    expect(await screen.findByRole("alert")).toHaveTextContent(/not a member/);
  });
});

describe("projects", () => {
  it("lets maintainers create a project and sends the CSRF header", async () => {
    document.cookie = "dbcl_csrf=csrf-token-value; path=/";
    let csrfHeader: string | null = null;
    let created = false;
    server.use(
      ...signedIn("maintainer", ["org.read", "members.read", "project.read", "project.create", "project.update"]),
      http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
        HttpResponse.json({
          items: created
            ? [{ id: "p1", org_id: ORG_ID, name: "Payments", slug: "payments", description: "",
                 created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" }]
            : [],
          next_cursor: null,
        }),
      ),
      http.post(`*/api/v1/organizations/${ORG_ID}/projects`, async ({ request }) => {
        csrfHeader = request.headers.get("X-CSRF-Token");
        created = true;
        const body = (await request.json()) as { name: string };
        return HttpResponse.json({ id: "p1", org_id: ORG_ID, name: body.name, slug: "payments",
          description: "", created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z" },
          { status: 201 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/projects`);
    await userEvent.click(await screen.findByRole("button", { name: "New project" }));
    await userEvent.type(screen.getByLabelText("Project name"), "Payments");
    await userEvent.click(screen.getByRole("button", { name: "Create project" }));
    expect(await screen.findByText("payments")).toBeInTheDocument();
    expect(csrfHeader).toBe("csrf-token-value");
  });

  it("hides creation from viewers and explains the empty state", async () => {
    server.use(...signedIn("viewer", ["org.read", "members.read", "project.read"]), emptyProjects);
    renderAt(`/orgs/${ORG_ID}/projects`);
    expect(await screen.findByText(/Ask a maintainer/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "New project" })).toBeNull();
  });
});

describe("members", () => {
  it("does not offer the owner role to admins", async () => {
    server.use(
      ...signedIn("admin", ["org.read", "members.read", "members.manage", "project.read", "audit.read"]),
      http.get(`*/api/v1/organizations/${ORG_ID}/members`, () =>
        HttpResponse.json([
          { id: "m1", user_id: "u-owner", email: "owner@example.com", display_name: "Owner",
            role: "owner", created_at: "2026-01-01T00:00:00Z" },
          { id: "m2", user_id: "u-bob", email: "bob@example.com", display_name: "Bob",
            role: "viewer", created_at: "2026-01-01T00:00:00Z" },
        ]),
      ),
    );
    renderAt(`/orgs/${ORG_ID}/settings/members`);
    const roleSelect = await screen.findByLabelText("Role");
    const options = within(roleSelect).getAllByRole("option").map((o) => o.textContent);
    expect(options).not.toContain("owner");
    // The owner's row is read-only for an admin; Bob's role is editable.
    expect(screen.queryByLabelText("Role for owner@example.com")).toBeNull();
    expect(screen.getByLabelText("Role for bob@example.com")).toBeInTheDocument();
  });
});
