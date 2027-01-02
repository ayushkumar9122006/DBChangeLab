import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { renderAt } from "./render";
import { problem, server, signedIn, signedOut, user } from "./server";

describe("authentication", () => {
  it("redirects unauthenticated users to the login page", async () => {
    server.use(...signedOut);
    const { router } = renderAt("/orgs/whatever/projects");
    expect(await screen.findByRole("heading", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/login");
  });

  it("validates the login form without calling the API", async () => {
    let called = false;
    server.use(
      ...signedOut,
      http.post("*/api/v1/auth/login", () => {
        called = true;
        return HttpResponse.json(user);
      }),
    );
    renderAt("/login");
    await userEvent.click(await screen.findByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Enter a valid email address.")).toBeInTheDocument();
    expect(screen.getByText("Enter your password.")).toBeInTheDocument();
    expect(called).toBe(false);
  });

  it("shows the server's error for bad credentials", async () => {
    server.use(
      ...signedOut,
      http.post("*/api/v1/auth/login", () =>
        problem(401, "invalid_credentials", "Invalid email or password"),
      ),
    );
    renderAt("/login");
    await userEvent.type(await screen.findByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "wrong");
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password");
  });

  it("offers single sign-on, explains its errors and asks for the code", async () => {
    server.use(
      ...signedOut,
      http.get("*/api/v1/auth/options", () => HttpResponse.json({ sso_label: "Example ID" })),
    );
    renderAt("/login?sso_error=link_unverified");
    expect(await screen.findByRole("link", { name: "Continue with Example ID" })).toHaveAttribute(
      "href", "/api/v1/auth/oidc/start",
    );
    expect(screen.getByText(/the address was never confirmed here/)).toBeInTheDocument();
    cleanup();

    const sent: unknown[] = [];
    server.use(
      http.post("*/api/v1/auth/oidc/code", async ({ request }) => {
        sent.push(await request.json());
        return HttpResponse.json(user);
      }),
    );
    const { router } = renderAt("/login?sso=code");
    await userEvent.type(await screen.findByLabelText("Authentication code"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Continue" }));
    await waitFor(() => expect(router.state.location.pathname).not.toBe("/login"));
    expect(sent).toEqual([{ code: "123456" }]);
  });

  it("signs in and lands in the user's organization", async () => {
    server.use(...signedOut, http.post("*/api/v1/auth/login", () => HttpResponse.json(user)));
    const { router } = renderAt("/login");
    await userEvent.type(await screen.findByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "correct-horse-battery");
    server.use(...signedIn("owner"));
    await userEvent.click(screen.getByRole("button", { name: "Sign in" }));
    await waitFor(() => expect(router.state.location.pathname).toMatch(/^\/orgs\//));
  });

  it("requires matching passwords on registration", async () => {
    server.use(...signedOut);
    renderAt("/register");
    await userEvent.type(await screen.findByLabelText("Name"), "Alice");
    await userEvent.type(screen.getByLabelText("Email"), "alice@example.com");
    await userEvent.type(screen.getByLabelText("Password"), "a-long-password-1");
    await userEvent.type(screen.getByLabelText("Confirm password"), "different-password");
    await userEvent.click(screen.getByRole("button", { name: "Create account" }));
    expect(await screen.findByText("Passwords do not match.")).toBeInTheDocument();
  });
});
