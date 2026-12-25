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
        HttpResponse.json({ mfa_enabled: enabled, recovery_codes_left: enabled ? 2 : 0 }),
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
});
