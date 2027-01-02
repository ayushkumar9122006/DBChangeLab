import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderAt } from "./render";
import { ORG_ID, problem, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const REPO_ID = "0190a000-0000-7000-8000-0000000000c1";
const SCAN_ID = "0190a000-0000-7000-8000-0000000000c2";
const JOB_ID = "0190a000-0000-7000-8000-0000000000c3";
const COMP_ID = "0190a000-0000-7000-8000-0000000000c4";
const INST_ID = "0190a000-0000-7000-8000-0000000000c5";
const COMP2_ID = "0190a000-0000-7000-8000-0000000000c6";
// The API's page-size limit (backend/app/core/pagination.py); the mock enforces it too.
const MAX_PAGE = 100;
const tooLarge = () => problem(422, "validation_error", "limit: Input should be less than or equal to 100");
const USER_ID = "0190a000-0000-7000-8000-000000000001";
const ORGS = `*/api/v1/organizations/${ORG_ID}`;
const PROJECT = `${ORGS}/projects/${PROJECT_ID}`;
const SHA = "3f2a9c1d0b7e4a5f8c6d2e1b0a9f8e7d6c5b4a39";
const BLOB = `https://github.com/acme/shop/blob/${SHA}`;

const project = {
  id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const repo = {
  id: REPO_ID, org_id: ORG_ID, project_id: PROJECT_ID, provider: "github", full_name: "acme/shop",
  default_branch: "main", private: false, access: "public", installation_id: null,
  store_query_text: false, html_url: "https://github.com/acme/shop",
  push_webhook: false, webhook_received_at: null,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const scan = {
  id: SCAN_ID, repository_id: REPO_ID, project_id: PROJECT_ID, job_id: JOB_ID, ref: "main",
  commit_sha: SHA, analyzer_version: "0.4.0", detectors: { python: "1" }, complete: true,
  stats: {
    files: 4, analyzed_files: 3, facts: 2, facts_by_certainty: { exact: 1, inferred: 1 },
    components: { endpoint: 1, orm_model: 1 },
  },
  languages: { python: 3, yaml: 1 }, query_text_stored: false, archive_sha256: "a".repeat(64),
  duration_ms: 812, created_at: "2026-01-03T00:00:00Z",
};
const scanDetail = {
  ...scan,
  dependencies: [{
    name: "psycopg", ecosystem: "pypi", category: "driver", engine: "postgresql",
    family: "relational", version: ">=3.2", source: "manifest",
    location: { path: "pyproject.toml", line: 7, end_line: 7, symbol: null },
  }],
  migrations: [],
  diagnostics: [{ path: "app/legacy.py", level: "warning", message: "Recovered from 2 syntax errors" }],
  limitations: ["Static analysis only: code paths built at run time are not followed."],
};
const loc = (path: string, line: number, end = line, symbol: string | null = null) => ({
  path, line, end_line: end, symbol, url: `${BLOB}/${path}#L${line}-L${end}`,
});
const endpoint = {
  id: COMP_ID, kind: "endpoint", name: "GET /orders/{order_id}", language: "python",
  framework: "fastapi", certainty: "exact", location: loc("app/api.py", 12, 20, "get_order"),
  attributes: { method: "GET", path: "/orders/{order_id}" }, fact_count: 2,
};
const facts = [
  {
    id: "0190a000-0000-7000-8000-0000000000f1", component_id: COMP_ID, detector: "python.sql",
    target: { kind: "table", name: "orders", family: "relational", engine: "postgresql", fields: ["id", "status"] },
    operation: "read", certainty: "exact", reason: "SQL string passed to execute()",
    location: loc("app/api.py", 15, 15, "get_order"), query: null,
    query_sha256: "b".repeat(64), dialect: "postgres",
  },
  {
    id: "0190a000-0000-7000-8000-0000000000f2", component_id: COMP_ID, detector: "python.sqlalchemy",
    target: { kind: "table", name: "orders", family: "relational", engine: null, fields: [] },
    operation: "read", certainty: "inferred", reason: "ORM model Order maps to table orders",
    location: loc("app/api.py", 18, 18, "get_order"), query: null, query_sha256: null, dialect: null,
  },
];
const target = {
  kind: "table", name: "orders", family: "relational", engine: "postgresql",
  operations: { read: 2 }, certainty: { exact: 1, inferred: 1 }, components: 1,
};

function job(status: string, extra: Record<string, unknown> = {}) {
  return {
    id: JOB_ID, org_id: ORG_ID, project_id: PROJECT_ID, kind: "source.scan", status,
    resource_type: "source_repository", resource_id: REPO_ID, params: { ref: null }, progress: 0.5,
    progress_message: "Analysing 3 files", attempts: 1, max_attempts: 3, cancel_requested: false,
    error: null, result: null, created_by: null, created_at: "2026-01-03T00:00:00Z",
    started_at: null, finished_at: null, heartbeat_at: null, ...extra,
  };
}

function github(configured: boolean, installations: unknown[] = []) {
  return [
    http.get(`${ORGS}/github`, () =>
      HttpResponse.json({ public_repositories: true, app_configured: configured, app_slug: configured ? "dbcl-test" : null })),
    http.get(`${ORGS}/github/installations`, () => HttpResponse.json(installations)),
  ];
}

function common(repos: unknown[], scans: unknown[] = [], jobs: unknown[] = []) {
  return [
    http.get(`${ORGS}/projects`, () => HttpResponse.json({ items: [project], next_cursor: null })),
    http.get(`${PROJECT}/repositories`, () => HttpResponse.json(repos)),
    http.get(`${PROJECT}/repositories/${REPO_ID}/scans`, () => HttpResponse.json({ items: scans, next_cursor: null })),
    http.get(`${ORGS}/jobs`, () => HttpResponse.json({ items: jobs, next_cursor: null })),
    ...github(false),
  ];
}

afterEach(() => vi.restoreAllMocks());

describe("source analysis", () => {
  it("turns on scanning on push and shows the secret once", async () => {
    const repos: Record<string, unknown>[] = [{ ...repo }];
    server.use(
      ...signedIn(),
      ...common(repos),
      http.post(`${PROJECT}/repositories/${REPO_ID}/webhook`, () => {
        repos[0] = { ...repo, push_webhook: true };
        return HttpResponse.json({ url: "/api/v1/webhooks/push/o/r", secret: "made-up-secret" });
      }),
      http.delete(`${PROJECT}/repositories/${REPO_ID}/webhook`, () => {
        repos[0] = { ...repo };
        return new HttpResponse(null, { status: 204 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/source`);
    const user = userEvent.setup();
    await user.click(await screen.findByText("Scan on push"));
    await user.click(screen.getByRole("button", { name: "Turn on" }));
    expect(await screen.findByText("made-up-secret")).toBeInTheDocument();
    expect(screen.getByText(/^http.*\/api\/v1\/webhooks\/push\/o\/r$/)).toBeInTheDocument();
    await user.click(await screen.findByRole("button", { name: "Turn off" }));
    await waitFor(() => expect(screen.queryByText("made-up-secret")).toBeNull());
    expect(await screen.findByRole("button", { name: "Turn on" })).toBeInTheDocument();
  });

  it("adds a public repository without storing query text by default", async () => {
    let body: Record<string, unknown> | undefined;
    const repos: unknown[] = [];
    server.use(
      ...signedIn(),
      ...common(repos),
      http.post(`${PROJECT}/repositories`, async ({ request }) => {
        body = (await request.json()) as Record<string, unknown>;
        repos.push(repo);
        return HttpResponse.json(repo, { status: 201 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/source`);
    expect(await screen.findByText("No repositories in this project")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Repository"), "acme/shop");
    await user.click(screen.getByRole("button", { name: "Add repository" }));
    expect(await screen.findByRole("link", { name: "acme/shop" })).toBeInTheDocument();
    expect(body).toEqual({ repository: "acme/shop", access: "public", installation_id: null, store_query_text: false });
    // The GitHub App option is unavailable while no app is configured.
    expect(screen.getByRole("option", { name: /GitHub App \(not configured\)/ })).toBeDisabled();
  });

  it("starts a scan at a ref, shows progress, and lists the finished scan", async () => {
    let scanBody: unknown;
    let current: ReturnType<typeof job> | null = null;
    const scans: unknown[] = [];
    server.use(
      ...signedIn(),
      http.get(`${ORGS}/jobs`, () => HttpResponse.json({ items: current ? [current] : [], next_cursor: null })),
      ...common([repo], scans),
      http.post(`${PROJECT}/repositories/${REPO_ID}/scans`, async ({ request }) => {
        scanBody = await request.json();
        current = job("running");
        return HttpResponse.json(current, { status: 202 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/source`);
    expect(await screen.findByText("Not scanned yet.")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Ref to scan in acme/shop"), "release/1.2");
    await user.click(screen.getByRole("button", { name: "Scan" }));
    expect(await screen.findByRole("progressbar")).toHaveAttribute("aria-valuenow", "50");
    expect(scanBody).toEqual({ ref: "release/1.2" });
    expect(screen.getByRole("button", { name: "Scan" })).toBeDisabled();

    current = job("succeeded", { progress: 1, result: { commit_sha: SHA, facts: 2 }, finished_at: "2026-01-03T00:01:00Z" });
    scans.push(scan);
    const link = await screen.findByRole("link", { name: SHA.slice(0, 10) }, { timeout: 4000 });
    expect(link).toHaveAttribute("href", `/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}`);
    expect(screen.getByText(/2 findings/)).toBeInTheDocument();
  });

  it("reports a failed scan with its reason", async () => {
    server.use(
      ...signedIn(),
      ...common([repo], [], [job("failed", {
        attempts: 1, error: { category: "invalid_input", message: "GitHub rejected the request for Ref 'nope' (HTTP 422).", retryable: false },
      })]),
    );
    renderAt(`/orgs/${ORG_ID}/source`);
    expect(await screen.findByText(/Last scan failed after 1 attempt\(s\): invalid_input — GitHub rejected/)).toBeInTheDocument();
  });

  it("hides scan and management controls from viewers", async () => {
    server.use(...signedIn("viewer", ["org.read", "project.read", "source.read"]), ...common([repo]));
    renderAt(`/orgs/${ORG_ID}/source`);
    expect(await screen.findByRole("link", { name: "acme/shop" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Scan" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Add repository" })).not.toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: "Store SQL text" })).toBeDisabled();
  });
});

describe("scan results", () => {
  function scanHandlers(onFacts?: (url: URL) => void) {
    return [
      http.get(`${PROJECT}/scans/${SCAN_ID}`, () => HttpResponse.json(scanDetail)),
      http.get(`${PROJECT}/scans/${SCAN_ID}/targets`, () => HttpResponse.json([target])),
      http.get(`${PROJECT}/scans/${SCAN_ID}/components`, ({ request }) => {
        const url = new URL(request.url);
        if (Number(url.searchParams.get("limit")) > MAX_PAGE) return tooLarge();
        const kind = url.searchParams.get("kind");
        if (kind !== "endpoint") return HttpResponse.json({ items: [], next_cursor: null });
        // Two pages of endpoints, to exercise paging.
        return url.searchParams.get("cursor") === "page-2"
          ? HttpResponse.json({ items: [{ ...endpoint, id: COMP2_ID, name: "POST /orders", attributes: {} }], next_cursor: null })
          : HttpResponse.json({ items: [endpoint], next_cursor: "page-2" });
      }),
      http.get(`${PROJECT}/scans/${SCAN_ID}/facts`, ({ request }) => {
        const url = new URL(request.url);
        if (Number(url.searchParams.get("limit")) > MAX_PAGE) return tooLarge();
        onFacts?.(url);
        const certainty = url.searchParams.get("certainty");
        return HttpResponse.json({ items: facts.filter((f) => !certainty || f.certainty === certainty), next_cursor: null });
      }),
      http.get(`${PROJECT}/scans/${SCAN_ID}/files`, () =>
        HttpResponse.json([
          { path: "app/api.py", language: "python", size: 1200, sha256: "c".repeat(64), status: "analyzed", error_nodes: 0 },
          { path: ".env", language: "unknown", size: 80, sha256: null, status: "skipped_sensitive", error_nodes: 0 },
        ])),
    ];
  }

  it("shows the summary, limitations and the database objects the code uses", async () => {
    server.use(...signedIn(), ...scanHandlers());
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}`);
    expect(await screen.findByRole("heading", { name: `Scan ${SHA.slice(0, 10)}` })).toBeInTheDocument();
    expect(screen.getByText(SHA)).toBeInTheDocument();
    expect(screen.getByText("Static analysis only: code paths built at run time are not followed.")).toBeInTheDocument();
    expect(screen.getByText("SQL text not stored (hashes only)", { exact: false })).toBeInTheDocument();
    const row = (await screen.findByRole("button", { name: "orders" })).closest("tr");
    expect(row).not.toBeNull();
    expect(within(row as HTMLElement).getByText("read 2")).toBeInTheDocument();
    expect(within(row as HTMLElement).getByText("postgresql")).toBeInTheDocument();
  });

  it("drills from a database object into its findings with source links", async () => {
    const requests: URL[] = [];
    server.use(...signedIn(), ...scanHandlers((u) => requests.push(u)));
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}`);
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "orders" }));
    expect(await screen.findByText(/SQL string passed to execute\(\)/)).toBeInTheDocument();
    expect(requests.at(-1)?.searchParams.get("target")).toBe("orders");
    expect(requests.at(-1)?.searchParams.get("target_kind")).toBe("table");
    const link = screen.getByRole("link", { name: "app/api.py:15" });
    expect(link).toHaveAttribute("href", `${BLOB}/app/api.py#L15-L15`);
    // Query text is not stored: only its hash is shown.
    expect(screen.getByText(/query sha256 bbbbbbbbbbbbbbbb… \(text not stored\)/)).toBeInTheDocument();
    expect(screen.getByText("Fields: id, status")).toBeInTheDocument();
    expect(screen.getAllByText("inferred").length).toBeGreaterThan(0);

    await user.selectOptions(screen.getByRole("combobox", { name: "certainty" }), "exact");
    await waitFor(() => expect(requests.at(-1)?.searchParams.get("certainty")).toBe("exact"));
    await waitFor(() => expect(screen.queryByText(/ORM model Order maps to table orders/)).not.toBeInTheDocument());
  });

  it("lists endpoints and filters findings by component", async () => {
    const requests: URL[] = [];
    server.use(...signedIn(), ...scanHandlers((u) => requests.push(u)));
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}?tab=endpoint`);
    expect(await screen.findByText("GET /orders/{order_id}")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "app/api.py:12–20" })).toHaveAttribute("href", `${BLOB}/app/api.py#L12-L20`);
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "2" }));
    expect(await screen.findByText(/SQL string passed to execute\(\)/)).toBeInTheDocument();
    expect(requests.at(-1)?.searchParams.get("component_id")).toBe(COMP_ID);
  });

  it("pages through components", async () => {
    server.use(...signedIn(), ...scanHandlers());
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}?tab=endpoint`);
    expect(await screen.findByText("GET /orders/{order_id}")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Next page →" }));
    expect(await screen.findByText("POST /orders")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next page →" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "← First page" }));
    expect(await screen.findByText("GET /orders/{order_id}")).toBeInTheDocument();
  });

  it("shows skipped sensitive files and detected libraries", async () => {
    server.use(...signedIn(), ...scanHandlers());
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}?tab=files`);
    expect(await screen.findByText(".env")).toBeInTheDocument();
    const envRow = screen.getByText(".env").closest("tr") as HTMLElement;
    expect(within(envRow).getByText("skipped sensitive")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Dependencies" }));
    expect(await screen.findByText(">=3.2")).toBeInTheDocument();
    expect(screen.getByText("pyproject.toml:7 (manifest)")).toBeInTheDocument();
  });

  it("shows a not-found scan as an error", async () => {
    server.use(...signedIn(), http.get(`${PROJECT}/scans/${SCAN_ID}`, () => problem(404, "not_found", "Scan not found")));
    renderAt(`/orgs/${ORG_ID}/source/${PROJECT_ID}/scans/${SCAN_ID}`);
    expect(await screen.findByRole("alert")).toHaveTextContent("Scan not found");
  });
});

describe("github integration", () => {
  const installation = {
    id: INST_ID, installation_id: 4242, account_login: "acme", account_type: "Organization",
    repository_selection: "selected", permissions: { contents: "read", metadata: "read" },
    created_at: "2026-01-01T00:00:00Z",
  };

  it("explains that private repositories need a GitHub App when none is configured", async () => {
    server.use(...signedIn(), ...github(false));
    renderAt(`/orgs/${ORG_ID}/github`);
    expect(await screen.findByText("No GitHub App is configured on this server")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install on GitHub" })).not.toBeInTheDocument();
  });

  it("lists installations and starts an installation on GitHub", async () => {
    const assign = vi.fn();
    vi.spyOn(window, "location", "get").mockReturnValue({ ...window.location, assign });
    server.use(
      ...signedIn(),
      ...github(true, [installation]),
      http.post(`${ORGS}/github/install`, () =>
        HttpResponse.json({ url: "https://github.com/apps/dbcl-test/installations/new?state=s" })),
      http.get(`${ORGS}/github/installations/${INST_ID}/repositories`, () =>
        HttpResponse.json([{ full_name: "acme/private-api", private: true, default_branch: "main" }])),
    );
    renderAt(`/orgs/${ORG_ID}/github`);
    const item = (await screen.findByText(/installation #4242/)).closest("li") as HTMLElement;
    expect(within(item).getByText("contents: read")).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Show repositories" }));
    expect(await screen.findByText("acme/private-api")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Install on GitHub" }));
    await waitFor(() => expect(assign).toHaveBeenCalledWith("https://github.com/apps/dbcl-test/installations/new?state=s"));
  });

  it("links an installation from GitHub's setup callback", async () => {
    let body: unknown;
    const state = `${btoa(`${ORG_ID}.${USER_ID}.9999999999`).replace(/=+$/, "")}.c2ln`;
    server.use(
      ...signedIn(),
      ...github(true, [installation]),
      http.post(`${ORGS}/github/installations`, async ({ request }) => {
        body = await request.json();
        return HttpResponse.json(installation, { status: 201 });
      }),
    );
    renderAt(`/github/setup?installation_id=4242&setup_action=install&code=abc&state=${encodeURIComponent(state)}`);
    expect(await screen.findByText("The GitHub installation was linked to this organization.")).toBeInTheDocument();
    expect(body).toEqual({ installation_id: 4242, code: "abc", state });
  });

  it("rejects a setup callback without a valid state", async () => {
    server.use(...signedIn());
    renderAt("/github/setup?installation_id=4242&code=abc&state=garbage");
    expect(await screen.findByRole("alert")).toHaveTextContent("without a valid GitHub installation response");
  });
});
