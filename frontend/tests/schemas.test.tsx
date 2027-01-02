import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import adapters from "./fixtures/adapters.json";
import { renderAt } from "./render";
import { ORG_ID, problem, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const CONN_ID = "0190a000-0000-7000-8000-0000000000cc";
const SNAP1 = "0190a000-0000-7000-8000-0000000000d1";
const SNAP2 = "0190a000-0000-7000-8000-0000000000d2";
const JOB_ID = "0190a000-0000-7000-8000-0000000000e1";
const PROJECT = `*/api/v1/organizations/${ORG_ID}/projects/${PROJECT_ID}`;

const project = {
  id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const connection = {
  id: CONN_ID, org_id: ORG_ID, project_id: PROJECT_ID, name: "orders-db",
  adapter_id: "postgresql", environment: "staging", config: {}, secret_fields: ["password"],
  last_tested_at: null, last_test_ok: null, last_test_result: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};

function snapshot(id: string, version: number, fingerprint: string) {
  return {
    id, org_id: ORG_ID, project_id: PROJECT_ID, connection_id: CONN_ID, job_id: null, version,
    adapter_id: "postgresql", engine: "postgresql", server_version: "16.11", fingerprint,
    fingerprint_algorithm: "sha256/dbcl-canonical-v1", format_version: 1, complete: true,
    object_count: 6, kinds: { database: 1, schema: 1, table: 1, column: 2, primary_key: 1 },
    server: {}, scope: {}, options: {}, canonicalization: [], warnings: [],
    limitations: ["Event triggers are only visible to superusers."],
    adapter_version: "0.2.0", sdk_version: "1.1", started_at: "2026-01-02T00:00:00Z",
    duration_ms: 120, created_by: null, created_at: `2026-01-0${version + 1}T00:00:00Z`,
  };
}

function obj(key: string, kind: string, path: string[], parent: string | null, children = 0) {
  return {
    key, kind, name: path[path.length - 1] ?? "", path, parent_key: parent, origin: "catalog",
    fingerprint: "f", definition: kind === "column" ? { data_type: "text", nullable: true } : {},
    details: {}, statistics: kind === "table" ? { estimated_rows: 5 } : {}, children,
  };
}

const objects = {
  root: [obj("schema:public", "schema", ["public"], null, 1)],
  "schema:public": [obj("table:public/customers", "table", ["public", "customers"], "schema:public", 1)],
  "table:public/customers": [
    obj("column:public/customers/email", "column", ["public", "customers", "email"], "table:public/customers"),
  ],
};

function job(status: string, extra: Record<string, unknown> = {}) {
  return {
    id: JOB_ID, org_id: ORG_ID, project_id: PROJECT_ID, kind: "schema.snapshot", status,
    resource_type: "connection", resource_id: CONN_ID, params: {}, progress: 0.4,
    progress_message: "Reading columns", attempts: 1, max_attempts: 3, cancel_requested: false,
    error: null, result: null, created_by: null, created_at: "2026-01-01T00:00:00Z",
    started_at: null, finished_at: null, heartbeat_at: null, ...extra,
  };
}

function common(snapshots: unknown[], jobs: unknown[] = []) {
  return [
    http.get("*/api/v1/adapters", () => HttpResponse.json(adapters)),
    http.get(`*/api/v1/organizations/${ORG_ID}/projects`, () =>
      HttpResponse.json({ items: [project], next_cursor: null })),
    http.get(`${PROJECT}/connections`, () =>
      HttpResponse.json({ items: [connection], next_cursor: null })),
    http.get(`${PROJECT}/snapshots`, () => HttpResponse.json({ items: snapshots, next_cursor: null })),
    http.get(`${PROJECT}/connections/${CONN_ID}/schedule`, () => HttpResponse.json(null)),
    http.get(`*/api/v1/organizations/${ORG_ID}/jobs`, () =>
      HttpResponse.json({ items: jobs, next_cursor: null })),
  ];
}

describe("database explorer", () => {
  it("browses a snapshot tree lazily and shows object details", async () => {
    server.use(
      ...signedIn(),
      ...common([snapshot(SNAP1, 1, "a".repeat(64))]),
      http.get(`${PROJECT}/snapshots/${SNAP1}/objects`, ({ request }) => {
        const url = new URL(request.url);
        const parent = url.searchParams.get("parent_key") ?? "root";
        const q = url.searchParams.get("q");
        const items = q
          ? Object.values(objects).flat().filter((o) => (o.name ?? "").includes(q))
          : (objects[parent as keyof typeof objects] ?? []);
        return HttpResponse.json({ items, next_cursor: null });
      }),
      http.get(`${PROJECT}/snapshots/${SNAP1}/object`, ({ request }) => {
        const key = new URL(request.url).searchParams.get("key");
        const found = Object.values(objects).flat().find((o) => o.key === key);
        return found ? HttpResponse.json(found) : problem(404, "not_found", "Not found");
      }),
    );
    renderAt(`/orgs/${ORG_ID}/explorer`);
    expect(await screen.findByText("Event triggers are only visible to superusers.")).toBeInTheDocument();
    expect(screen.getByText(/aaaaaaaaaaaa…/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Expand public" }));
    await user.click(await screen.findByRole("button", { name: "Expand customers" }));
    await user.click(await screen.findByRole("button", { name: /email/ }));
    expect(await screen.findByRole("heading", { name: "public.customers.email" })).toBeInTheDocument();
    expect(screen.getByText(/"data_type": "text"/)).toBeInTheDocument();

    await user.type(screen.getByRole("searchbox", { name: "Search objects" }), "cust");
    expect(await screen.findByRole("button", { name: /public\.customers/ })).toBeInTheDocument();
  });

  it("turns automatic snapshots on and off", async () => {
    const calls: unknown[] = [];
    const url = `${PROJECT}/connections/${CONN_ID}/schedule`;
    server.use(
      ...signedIn(),
      ...common([]),
      http.put(url, async ({ request }) => {
        calls.push(await request.json());
        return HttpResponse.json({
          connection_id: CONN_ID, interval_hours: 24,
          next_run_at: "2026-01-01T00:00:00Z", last_run_at: null, alert_email: false,
          email_available: false, webhook_host: null, keep_versions: null,
          last_alert_at: null, last_alert_error: null,
        });
      }),
      http.delete(url, () => {
        calls.push("off");
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/explorer`);
    const user = userEvent.setup();
    const picker = await screen.findByRole("combobox", { name: /Automatic snapshots/ });
    await waitFor(() => expect(picker).toBeEnabled());
    await user.selectOptions(picker, "24");
    await waitFor(() => expect(picker).toHaveValue("24"));
    await waitFor(() => expect(picker).toBeEnabled());
    await user.click(screen.getByText("Alerts and retention"));
    await user.type(screen.getByLabelText(/Webhook address/), "https://chat.example.com/hook");
    await user.type(screen.getByLabelText(/Versions to keep/), "5");
    expect(screen.getByLabelText(/Email me/)).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Save alerts" }));
    await waitFor(() => expect(calls).toHaveLength(2));
    await waitFor(() => expect(picker).toBeEnabled());
    await user.selectOptions(picker, "");
    await waitFor(() =>
      expect(calls).toEqual([
        { interval_hours: 24, alert_email: false, keep_versions: null },
        {
          interval_hours: 24, alert_email: false, keep_versions: 5,
          webhook_url: "https://chat.example.com/hook",
        },
        "off",
      ]));
  });

  it("captures a snapshot and shows job progress with cancel", async () => {
    let captured = false;
    let cancelled = false;
    server.use(
      ...signedIn(),
      ...common([]),
      http.get(`*/api/v1/organizations/${ORG_ID}/jobs`, () =>
        HttpResponse.json({
          items: captured ? [job("running", { cancel_requested: cancelled })] : [],
          next_cursor: null,
        })),
      http.post(`${PROJECT}/connections/${CONN_ID}/snapshots`, () => {
        captured = true;
        return HttpResponse.json(job("queued", { progress: 0, progress_message: null }), { status: 202 });
      }),
      http.post(`*/api/v1/organizations/${ORG_ID}/jobs/${JOB_ID}/cancel`, () => {
        cancelled = true;
        return HttpResponse.json(job("running", { cancel_requested: true }));
      }),
    );
    renderAt(`/orgs/${ORG_ID}/explorer`);
    expect(await screen.findByText("No snapshots yet")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Capture snapshot" }));
    expect(await screen.findByRole("progressbar")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Capture snapshot" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(await screen.findByRole("button", { name: "Cancelling…" })).toBeDisabled();
  });

  it("reports a failed capture with its error category", async () => {
    server.use(
      ...signedIn(),
      ...common([], [
        job("failed", {
          attempts: 3,
          finished_at: "2026-01-01T00:00:00Z",
          error: { category: "connection_failed", message: "Connection refused." },
        }),
      ]),
    );
    renderAt(`/orgs/${ORG_ID}/explorer`);
    expect(await screen.findByText(/failed after 3 attempt\(s\): connection_failed/)).toBeInTheDocument();
  });

  it("hides capture for users without the permission", async () => {
    server.use(
      ...signedIn("viewer", ["org.read", "project.read", "connection.read"]),
      ...common([snapshot(SNAP1, 1, "a".repeat(64))]),
      http.get(`${PROJECT}/snapshots/${SNAP1}/objects`, () =>
        HttpResponse.json({ items: [], next_cursor: null })),
    );
    renderAt(`/orgs/${ORG_ID}/explorer`);
    expect(await screen.findByText(/aaaaaaaaaaaa…/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Capture snapshot" })).toBeNull();
  });
});

describe("schema intelligence", () => {
  const diff = {
    base: { id: SNAP1, connection_id: CONN_ID, version: 1, fingerprint: "a".repeat(64) },
    target: { id: SNAP2, connection_id: CONN_ID, version: 2, fingerprint: "b".repeat(64) },
    same_fingerprint: false, comparable: true, total_changes: 2, truncated: false,
    possible_renames: [{
      kind: "column", before_key: "a", after_key: "b",
      before_path: ["public", "customers", "fax"], after_path: ["public", "customers", "facsimile"],
    }],
    summary: { added: 1, removed: 0, modified: 1, structural: 2,
               by_kind: { column: { added: 1, modified: 1 } } },
    changes: [
      { key: "column:public/customers/note", kind: "column", path: ["public", "customers", "note"],
        parent_key: "table:public/customers", origin: "catalog", change: "added",
        structural: true, attributes: [] },
      { key: "column:public/customers/email", kind: "column", path: ["public", "customers", "email"],
        parent_key: "table:public/customers", origin: "catalog", change: "modified",
        structural: true, attributes: [
          { section: "definition", attribute: "nullable", before: true, after: false,
            before_present: true, after_present: true },
        ] },
    ],
  };

  it("lists history and diffs the latest snapshot against the previous one", async () => {
    let requestedBase: string | null = null;
    server.use(
      ...signedIn(),
      ...common([snapshot(SNAP2, 2, "b".repeat(64)), snapshot(SNAP1, 1, "a".repeat(64))]),
      http.get(`${PROJECT}/snapshots/${SNAP2}/diff`, ({ request }) => {
        requestedBase = new URL(request.url).searchParams.get("base");
        return HttpResponse.json(diff);
      }),
    );
    renderAt(`/orgs/${ORG_ID}/schemas`);
    const rows = await screen.findAllByRole("row");
    expect(within(rows[1]!).getByText("v2")).toBeInTheDocument();
    expect(within(rows[1]!).getByText("changed")).toBeInTheDocument();
    expect(within(rows[2]!).getByText("first")).toBeInTheDocument();
    expect(await screen.findByText("1 added")).toBeInTheDocument();
    expect(requestedBase).toBe(SNAP1);
    const changes = screen.getByRole("list", { name: "Changes" });
    expect(within(changes).getByText("public.customers.note")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(within(changes).getByRole("button", { name: /public\.customers\.email/ }));
    expect(screen.getByText("definition.nullable")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "added" }));
    await waitFor(() =>
      expect(within(changes).queryByText("public.customers.email")).toBeNull());
  });

  it("explains that two snapshots are needed", async () => {
    server.use(...signedIn(), ...common([snapshot(SNAP1, 1, "a".repeat(64))]));
    renderAt(`/orgs/${ORG_ID}/schemas`);
    expect(await screen.findByText(/Two snapshots are needed/)).toBeInTheDocument();
  });
});

describe("capability matrix", () => {
  it("shows declared levels, unimplemented features and proven versions", async () => {
    server.use(...signedIn(), http.get("*/api/v1/adapters", () => HttpResponse.json(adapters)));
    renderAt(`/orgs/${ORG_ID}/capabilities`);
    const table = await screen.findByRole("table");
    const row = within(table).getByRole("row", { name: /SSH tunnel/ });
    expect(within(row).getAllByText(/^Not implemented/).length).toBeGreaterThan(0);
    const discovery = within(table).getByRole("row", { name: /metadata\.discovery/ });
    const user = userEvent.setup();
    await user.click(within(discovery).getAllByRole("button")[1]!);
    expect(await screen.findByText("Level confirmed by conformance tests on")).toBeInTheDocument();
  });
});
