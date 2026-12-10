import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import adapters from "./fixtures/adapters.json";
import { renderAt } from "./render";
import { ORG_ID, server, signedIn } from "./server";
import { fieldsFromSchema, groupFields, toPayload } from "../src/features/connections/schemaForm";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONN_ID = "0190a000-0000-7000-8000-0000000000cc";
const base = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}/connections`;
const pg = adapters.items.find((a) => a.id === "postgresql")!;
const pgSchema = pg.config_schema as Record<string, unknown>;

const project = {
  id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const connection = {
  id: CONN_ID, org_id: ORG_ID, project_id: PROJECT_ID, name: "orders-db",
  adapter_id: "postgresql", environment: "staging",
  config: { host: "db.internal", port: 5432, database: "orders", username: "ro",
            sslmode: "verify-full", ca_certificate: null, statement_timeout_s: 30,
            connect_timeout_s: 10 },
  secret_fields: ["password"], last_tested_at: null, last_test_ok: null,
  last_test_result: null, created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const okResult = {
  ok: true, adapter_id: "postgresql", duration_ms: 42.1,
  server: { engine: "postgresql", version: "16.11", details: {} },
  health: { ok: true, latency_ms: 0.8 },
  permissions: { account: "ro", can_write: false, checks: [
    { name: "pg_read_all_stats", granted: false, detail: "Needed to read workload statistics.",
      remediation: "GRANT pg_read_all_stats TO the role.", required_for: [] },
  ], warnings: [] },
  capabilities: pg.capabilities, error: null, warnings: [],
};

function common() {
  return [
    http.get("*/api/v1/adapters", () => HttpResponse.json(adapters)),
    http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
      HttpResponse.json({ items: [project], next_cursor: null })),
  ];
}

describe("schema-driven form", () => {
  it("groups fields and marks secrets as password fields", () => {
    const fields = fieldsFromSchema(pgSchema);
    const byName = Object.fromEntries(fields.map((f) => [f.name, f]));
    expect(byName.password?.kind).toBe("password");
    expect(byName.password?.secret).toBe(true);
    expect(byName.sslmode?.kind).toBe("enum");
    expect(byName.sslmode?.options).toContain("verify-full");
    expect(byName.port?.kind).toBe("integer");
    expect(byName.ca_certificate?.kind).toBe("textarea");
    expect(groupFields(pgSchema, fields).map(([g]) => g)).toEqual([
      "Connection", "Authentication", "TLS", "Advanced",
    ]);
    const { config, secrets } = toPayload(fields, {
      host: "h", port: "5433", database: "d", username: "u", password: "pw",
      sslmode: "require", ca_certificate: "", statement_timeout_s: "30", connect_timeout_s: "10",
    });
    expect(secrets).toEqual({ password: "pw" });
    expect(config).not.toHaveProperty("password");
    expect(config.port).toBe(5433);
    expect(config).not.toHaveProperty("ca_certificate");
  });
});

describe("database connections", () => {
  it("lists connections and the adapter catalogue with verified versions", async () => {
    server.use(...signedIn(), ...common(),
      http.get(base, () => HttpResponse.json({ items: [connection], next_cursor: null })));
    renderAt(`/orgs/${ORG_ID}/connections`);
    expect(await screen.findByRole("link", { name: "orders-db" })).toBeInTheDocument();
    expect(screen.getByText("Verified on 16.11")).toBeInTheDocument();
    expect(screen.getByText("No conformance evidence recorded for this build.")).toBeInTheDocument();
  });

  it("tests unsaved settings, then saves with secrets kept out of the config", async () => {
    let testBody: Record<string, unknown> | undefined;
    let createBody: Record<string, unknown> | undefined;
    server.use(...signedIn(), ...common(),
      http.post(`*/api/v1/organizations/${ORG_ID}/connections/test`, async ({ request }) => {
        testBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(okResult);
      }),
      http.post(base, async ({ request }) => {
        createBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json(connection, { status: 201 });
      }),
      http.get(`${base}/${CONN_ID}`, () => HttpResponse.json(connection)),
    );
    const userEv = userEvent.setup();
    renderAt(`/orgs/${ORG_ID}/connections/new?project=${PROJECT_ID}`);
    await userEv.click(await screen.findByRole("radio", { name: /PostgreSQL/ }));
    await userEv.type(screen.getByLabelText("Name"), "orders-db");
    await userEv.type(screen.getByLabelText("Host"), "db.internal");
    await userEv.type(screen.getByLabelText("Database"), "orders");
    await userEv.type(screen.getByLabelText("Username"), "ro");
    const password = screen.getByLabelText("Password");
    expect(password).toHaveAttribute("type", "password");
    await userEv.type(password, "s3cret-pw");
    await userEv.click(screen.getByRole("button", { name: "Test connection" }));
    expect(await screen.findByText("Connection succeeded")).toBeInTheDocument();
    expect(screen.getByText(/GRANT pg_read_all_stats/)).toBeInTheDocument();
    expect(testBody).toMatchObject({ adapter_id: "postgresql", secrets: { password: "s3cret-pw" } });
    expect((testBody?.config as Record<string, unknown>).password).toBeUndefined();

    await userEv.click(screen.getByRole("button", { name: "Save connection" }));
    await waitFor(() => expect(createBody).toBeDefined());
    expect(createBody).toMatchObject({
      name: "orders-db", environment: "development",
      config: { host: "db.internal", port: 5432, sslmode: "verify-full" },
      secrets: { password: "s3cret-pw" },
    });
    expect(await screen.findByRole("heading", { name: "orders-db" })).toBeInTheDocument();
  });

  it("shows failures with the normalised error category", async () => {
    server.use(...signedIn(), ...common(),
      http.get(`${base}/${CONN_ID}`, () => HttpResponse.json(connection)),
      http.post(`${base}/${CONN_ID}/test`, () => HttpResponse.json({
        ...okResult, ok: false, server: null, health: null, permissions: null, capabilities: null,
        error: { category: "authentication_failed", message: "password authentication failed" },
      })),
    );
    const userEv = userEvent.setup();
    renderAt(`/orgs/${ORG_ID}/connections/${PROJECT_ID}/${CONN_ID}`);
    await userEv.click(await screen.findByRole("button", { name: "Test connection" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("authentication failed");
    expect(screen.getByText("Connection failed")).toBeInTheDocument();
  });

  it("never pre-fills stored secrets and only sends changed fields", async () => {
    let patchBody: Record<string, unknown> | undefined;
    server.use(...signedIn(), ...common(),
      http.get(`${base}/${CONN_ID}`, () => HttpResponse.json(connection)),
      http.patch(`${base}/${CONN_ID}`, async ({ request }) => {
        patchBody = (await request.json()) as Record<string, unknown>;
        return HttpResponse.json({ ...connection, name: "orders" });
      }),
    );
    const userEv = userEvent.setup();
    renderAt(`/orgs/${ORG_ID}/connections/${PROJECT_ID}/${CONN_ID}`);
    const password = await screen.findByLabelText("Password");
    expect(password).toHaveValue("");
    expect(password).toHaveAttribute("placeholder", expect.stringContaining("stored"));
    const name = screen.getByLabelText("Name");
    await userEv.clear(name);
    await userEv.type(name, "orders");
    await userEv.click(screen.getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(patchBody).toBeDefined());
    expect(patchBody).toEqual({ name: "orders", environment: "staging" });
  });

  it("is read-only for viewers", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "connection.read"]), ...common(),
      http.get(`${base}/${CONN_ID}`, () => HttpResponse.json(connection)));
    renderAt(`/orgs/${ORG_ID}/connections/${PROJECT_ID}/${CONN_ID}`);
    expect(await screen.findByText("db.internal")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Test connection" })).toBeNull();
    expect(screen.queryByRole("form", { name: "Connection settings" })).toBeNull();
    const main = screen.getByRole("main");
    expect(within(main).queryByText(/Delete connection/)).toBeNull();
  });
});
