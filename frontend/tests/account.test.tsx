import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, problem, server, signedIn, signedOut, user } from "./server";

describe("account security", () => {
  it("asks for the second factor only when the server wants it", async () => {
    const sent: unknown[] = [];
    server.use(
      ...signedOut,
      http.post("*/api/v1/auth/login", async ({ request }) => {
        const body = (await request.json()) as { code?: string };
        sent.push(body);
        return body.code
          ? problem(401, "invalid_mfa_code", "The code is not valid")
          : problem(401, "mfa_required", "Enter the code");
      }),
    );
    renderAt("/login");
    await userEvent.type(await screen.findByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "correct-horse-battery");
    expect(screen.queryByLabelText("Authentication code")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await userEvent.type(await screen.findByLabelText("Authentication code"), "123456");
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The code is not valid");
    expect(sent[1]).toEqual({ email: user.email, password: "correct-horse-battery", code: "123456" });
  });

  it("sets up two-factor authentication and shows the recovery codes once", async () => {
    let enabled = false;
    server.use(
      ...signedIn(),
      http.get("*/api/v1/auth/sessions", () => HttpResponse.json([])),
      http.get("*/api/v1/auth/security", () =>
        HttpResponse.json({
          mfa_enabled: enabled,
          recovery_codes_left: enabled ? 2 : 0,
          email_verified: true,
          email_delivery: false,
        }),
      ),
      http.post("*/api/v1/auth/mfa/setup", () =>
        HttpResponse.json({ secret: "JBSWY3DP", otpauth_uri: "otpauth://totp/x?secret=JBSWY3DP" }),
      ),
      http.post("*/api/v1/auth/mfa/enable", () => {
        enabled = true;
        return HttpResponse.json({ recovery_codes: ["aaa-bbb-ccc", "ddd-eee-fff"] });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/settings/account`);
    await userEvent.type(await screen.findByLabelText("Your password"), "pw");
    await userEvent.click(screen.getByRole("button", { name: "Set up" }));
    expect(await screen.findByText("JBSWY3DP")).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText("Code from the app"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByText("aaa-bbb-ccc")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Turn off" })).toBeInTheDocument();
  });

  it("resets the password with the token from the link", async () => {
    let body: unknown;
    window.location.hash = "#token=the-token-from-the-email";
    server.use(
      ...signedOut,
      http.post("*/api/v1/auth/password-reset/confirm", async ({ request }) => {
        body = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderAt("/reset-password");
    await userEvent.type(await screen.findByLabelText("New password"), "a-long-password-1");
    await userEvent.type(screen.getByLabelText("Confirm password"), "a-long-password-1");
    await userEvent.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("status")).toHaveTextContent("password is changed");
    expect(body).toEqual({ token: "the-token-from-the-email", new_password: "a-long-password-1" });
    window.location.hash = "";
  });

  it("confirms the address from the emailed link, after a click", async () => {
    let body: unknown;
    window.location.hash = "#token=the-token-from-the-email";
    server.use(
      ...signedIn(),
      http.post("*/api/v1/auth/email-verification/confirm", async ({ request }) => {
        body = await request.json();
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderAt("/verify-email");
    await userEvent.click(await screen.findByRole("button", { name: "Confirm this address" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Your address is confirmed");
    expect(body).toEqual({ token: "the-token-from-the-email" });
    window.location.hash = "";
  });

  it("asks a signed-out visitor to sign in before confirming", async () => {
    window.location.hash = "#token=the-token-from-the-email";
    server.use(...signedOut);
    renderAt("/verify-email");
    expect(await screen.findByRole("link", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Confirm this address" })).not.toBeInTheDocument();
    window.location.hash = "";
  });

  it("shows only the confirmation page while the server insists on it", async () => {
    let sent = 0;
    server.use(
      http.get("*/api/v1/auth/me", () => HttpResponse.json({ ...user, must_verify_email: true })),
      http.post("*/api/v1/auth/email-verification", () => {
        sent += 1;
        return HttpResponse.json(null, { status: 202 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}`);
    await userEvent.click(await screen.findByRole("button", { name: "Send a new link" }));
    expect(await screen.findByRole("status")).toHaveTextContent("A new link is on its way");
    expect(sent).toBe(1);
  });

  it("offers a confirmation link in the account settings only when mail works", async () => {
    let delivery = false;
    server.use(
      ...signedIn(),
      http.get("*/api/v1/auth/sessions", () => HttpResponse.json([])),
      http.get("*/api/v1/auth/security", () =>
        HttpResponse.json({
          mfa_enabled: false,
          recovery_codes_left: 0,
          email_verified: false,
          email_delivery: delivery,
        }),
      ),
    );
    const first = renderAt(`/orgs/${ORG_ID}/settings/account`);
    expect(await screen.findByText(/cannot send email/)).toBeInTheDocument();
    first.unmount();
    delivery = true;
    renderAt(`/orgs/${ORG_ID}/settings/account`);
    expect(await screen.findByRole("button", { name: "Send confirmation link" })).toBeInTheDocument();
  });
});
