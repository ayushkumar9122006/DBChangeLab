import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { org, ORG_ID, problem, server, signedIn, signedOut, user } from "./server";

const TOKEN = "a".repeat(32) + "." + "b".repeat(43);
const preview = (email: string, has_account: boolean) =>
  http.post("*/api/v1/auth/invitations/preview", () =>
    HttpResponse.json({ organization: "Acme", email, role: "analyst", has_account }),
  );

describe("invitations", () => {
  afterEach(() => {
    window.location.hash = "";
  });

  it("creates an account for the invited address", async () => {
    let sent: unknown;
    window.location.hash = `#token=${TOKEN}`;
    server.use(
      ...signedOut,
      preview("new@example.com", false),
      http.post("*/api/v1/auth/register", async ({ request }) => {
        sent = await request.json();
        return problem(403, "permission_denied", "Registration is closed");
      }),
    );
    renderAt("/invitation");
    expect(await screen.findByText("new@example.com is invited as analyst.")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Name"), "New");
    await userEvent.type(screen.getByLabelText("Password"), "correct-horse-battery");
    await userEvent.click(screen.getByRole("button", { name: "Create account and join" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Registration is closed");
    expect(sent).toEqual({
      email: "new@example.com",
      display_name: "New",
      password: "correct-horse-battery",
      invitation: TOKEN,
    });
  });

  it("joins only with the invited account", async () => {
    let accepted = 0;
    window.location.hash = `#token=${TOKEN}`;
    server.use(
      ...signedIn(),
      preview(user.email, true),
      http.post("*/api/v1/auth/invitations/accept", () => {
        accepted += 1;
        return HttpResponse.json({ org_id: ORG_ID });
      }),
    );
    const { unmount } = renderAt("/invitation");
    await userEvent.click(await screen.findByRole("button", { name: "Join" }));
    expect(await screen.findByLabelText("Organization")).toBeInTheDocument();
    expect(accepted).toBe(1);
    unmount();

    server.use(preview("someone@example.com", true));
    renderAt("/invitation");
    expect(await screen.findByText(/Sign out to use this invitation/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Join" })).not.toBeInTheDocument();
  });

  it("shows the link when the server cannot send email, and lists open invitations", async () => {
    const invitation = {
      id: "0190a000-0000-7000-8000-0000000000f1",
      email: "new@example.com",
      role: "viewer",
      created_at: "2026-01-01T00:00:00Z",
      expires_at: "2026-01-08T00:00:00Z",
    };
    let open: unknown[] = [];
    server.use(
      ...signedIn(),
      http.get(`*/organizations/${ORG_ID}/members`, () => HttpResponse.json([])),
      http.get(`*/organizations/${ORG_ID}/invitations`, () => HttpResponse.json(open)),
      http.post(`*/organizations/${ORG_ID}/invitations`, () => {
        open = [invitation];
        return HttpResponse.json(
          { ...invitation, link: `/invitation#token=${TOKEN}` },
          { status: 201 },
        );
      }),
      http.delete(`*/organizations/${ORG_ID}/invitations/${invitation.id}`, () => {
        open = [];
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/settings/members`);
    await userEvent.type(await screen.findByLabelText("Email"), "new@example.com");
    await userEvent.click(screen.getByRole("button", { name: "Invite" }));
    expect(
      await screen.findByText(`${window.location.origin}/invitation#token=${TOKEN}`),
    ).toBeInTheDocument();
    await userEvent.click(
      await screen.findByRole("button", { name: "Withdraw the invitation for new@example.com" }),
    );
    await expect.poll(() => screen.queryByText("Open invitations")).toBeNull();
  });
});

describe("required two-factor authentication", () => {
  it("offers the setup instead of the organization until it is on", async () => {
    let enabled = false;
    server.use(...signedIn());
    server.use(
      http.get(`*/api/v1/organizations/${ORG_ID}`, () =>
        enabled
          ? HttpResponse.json({ ...org("viewer"), require_mfa: true })
          : problem(403, "mfa_setup_required", "This organization requires two-factor."),
      ),
      http.get("*/api/v1/auth/sessions", () => HttpResponse.json([])),
      http.get("*/api/v1/auth/security", () =>
        HttpResponse.json({ mfa_enabled: enabled, recovery_codes_left: 0 }),
      ),
    );
    renderAt(`/orgs/${ORG_ID}/projects`);
    expect(await screen.findByRole("button", { name: "Set up" })).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Projects" })).not.toBeInTheDocument();
    enabled = true;
    await userEvent.click(screen.getByRole("button", { name: "Continue to the organization" }));
    expect(await screen.findByRole("heading", { name: "Projects" })).toBeInTheDocument();
  });
});
