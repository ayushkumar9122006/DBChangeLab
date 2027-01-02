import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";

export const server = setupServer(
  http.get("*/api/v1/auth/options", () => HttpResponse.json({ sso_label: null })),
);

export const user = {
  id: "0190a000-0000-7000-8000-000000000001",
  email: "alice@example.com",
  display_name: "Alice",
  created_at: "2026-01-01T00:00:00Z",
  email_verified_at: null as string | null,
  must_verify_email: false,
};

export const ORG_ID = "0190a000-0000-7000-8000-0000000000aa";

const allPermissions = [
  "audit.read", "members.manage", "members.read", "org.read", "org.update",
  "project.create", "project.delete", "project.read", "project.update",
  "connection.read", "connection.test", "connection.manage", "connection.manage_production",
  "schema.snapshot", "schema.delete",
  "source.read", "source.scan", "repository.manage", "github.manage",
  "graph.read", "graph.build", "change.read", "change.analyze", "verification.read", "verification.manage", "passport.read", "passport.create", "assistant.use", "assistant.ask", "contract.read", "contract.write", "contract.run", "workload.read", "workload.capture", "experiment.read", "experiment.run", "change.read", "change.analyze",
];

export function org(role: string, permissions: string[] = allPermissions) {
  return {
    id: ORG_ID,
    name: "Acme",
    slug: "acme",
    created_at: "2026-01-01T00:00:00Z",
    require_mfa: false,
    role,
    permissions,
  };
}

export function problem(status: number, code: string, detail: string) {
  return HttpResponse.json(
    { type: `https://dbchangelab.dev/problems/${code}`, title: detail, status, detail, code },
    { status, headers: { "content-type": "application/problem+json" } },
  );
}

/** Handlers for a signed-in user who belongs to one organization with ``role``. */
export function signedIn(role = "owner", permissions?: string[]) {
  const o = org(role, permissions);
  return [
    http.get("*/api/v1/auth/me", () => HttpResponse.json(user)),
    http.get("*/api/v1/organizations", () => HttpResponse.json([o])),
    http.get(`*/api/v1/organizations/${ORG_ID}`, () => HttpResponse.json(o)),
  ];
}

export const signedOut = [
  http.get("*/api/v1/auth/me", () => problem(401, "authentication_required", "Authentication required")),
];
