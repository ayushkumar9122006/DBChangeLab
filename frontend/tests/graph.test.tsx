import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";
import { nodeContext } from "../src/features/graph/GraphPage";
import type { GraphNode } from "../src/features/graph/hooks";
import { renderAt } from "./render";
import { ORG_ID, problem, server, signedIn } from "./server";

const PROJECT_ID = "0190a000-0000-7000-8000-0000000000bb";
const GRAPH_ID = "0190a000-0000-7000-8000-0000000000d1";
const JOB_ID = "0190a000-0000-7000-8000-0000000000d2";
const SCAN_ID = "0190a000-0000-7000-8000-0000000000d3";
const ORGS = `*/api/v1/organizations/${ORG_ID}`;
const PROJECT = `${ORGS}/projects/${PROJECT_ID}`;
const GRAPH = `${PROJECT}/graphs/${GRAPH_ID}`;
const SHA = "3f2a9c1d0b7e4a5f8c6d2e1b0a9f8e7d6c5b4a39";
// API limits (backend/app/graph/router.py); the mocks enforce them too.
const MAX_NODES = 100;
const MAX_NEIGHBOURHOOD = 300;

const project = {
  id: PROJECT_ID, org_id: ORG_ID, name: "Shop", slug: "shop", description: "",
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
};
const graph = {
  id: GRAPH_ID, project_id: PROJECT_ID, version: 3, builder_version: "1.0.0", job_id: JOB_ID,
  node_count: 4, edge_count: 3, duration_ms: 41.7, created_at: "2026-01-04T00:00:00Z",
  stats: {}, warnings: ["Code refers to collection product_reviews, but no snapshot of a document database exists."],
  limitations: ["Static analysis only: dynamic SQL is not followed."],
  inputs: [{ kind: "scan", id: SCAN_ID, label: "acme/shop", detail: "commit 3f2a9c1" }],
  stale: false,
};
const node = (
  id: number, kind: string, label: string,
  layer: GraphNode["layer"] = "application", status: GraphNode["status"] = "present",
): GraphNode => ({ id, key: `${kind}:${label}`, kind, label, layer, status, parent_id: null, attributes: {} });
const orders = node(1, "table", "public.orders", "database");
const status = { ...node(2, "column", "status", "database"), parent_id: 1 };
const cancel = node(3, "endpoint", "POST /orders/{order_id}/cancel");
const getOrder = node(4, "endpoint", "GET /orders/{order_id}");
const reviews = node(5, "collection", "product_reviews", "database", "not_found");

const writeEdge = { id: 10, src: 3, dst: 1, kind: "writes", certainty: "confirmed", confidence: 1, attributes: { columns_known: ["status"] } };
const readEdge = { id: 11, src: 4, dst: 1, kind: "reads", certainty: "confirmed", confidence: 1, attributes: { columns_unknown: true } };

function job(status: string) {
  return {
    id: JOB_ID, org_id: ORG_ID, project_id: PROJECT_ID, kind: "graph.build", status,
    resource_type: "project", resource_id: PROJECT_ID, params: {}, progress: 0.3,
    progress_message: "Resolving references", attempts: 1, max_attempts: 2, cancel_requested: false,
    error: null, result: null, created_by: null, created_at: "2026-01-04T00:00:00Z",
    started_at: null, finished_at: null, heartbeat_at: null,
  };
}

const page = (items: unknown[]) => ({ items, total: items.length, limit: 50, offset: 0 });

function baseHandlers({ latest = graph as typeof graph | null, jobs = [] as unknown[] } = {}) {
  return [
    http.get(`${ORGS}/projects`, () => HttpResponse.json(page([project]))),
    http.get(`${ORGS}/jobs`, () => HttpResponse.json(page(jobs))),
    http.get(`${PROJECT}/graphs/latest`, () =>
      latest ? HttpResponse.json(latest) : problem(404, "not_found", "No graph has been built"),
    ),
    http.get(`${GRAPH}/nodes`, ({ request }) => {
      const url = new URL(request.url);
      if (Number(url.searchParams.get("limit")) > MAX_NODES) {
        return problem(422, "validation_error", "limit: Input should be less than or equal to 100");
      }
      const q = (url.searchParams.get("q") ?? "").toLowerCase();
      const all = [orders, status, cancel, getOrder, reviews];
      const items = all.filter((n) => n.label.toLowerCase().includes(q));
      return HttpResponse.json({ items, total: items.length });
    }),
    http.get(`${GRAPH}/nodes/:nodeId`, ({ params }) => {
      const id = Number(params.nodeId);
      const n = [orders, status, cancel, getOrder, reviews].find((x) => x.id === id);
      return HttpResponse.json({
        ...n, parent: id === 2 ? orders : null, incoming: id === 1 ? [writeEdge, readEdge] : [],
        outgoing: [], neighbours: [], edges_truncated: false,
      });
    }),
    http.get(`${GRAPH}/nodes/:nodeId/neighbourhood`, ({ request }) => {
      const url = new URL(request.url);
      if (Number(url.searchParams.get("limit")) > MAX_NEIGHBOURHOOD) {
        return problem(422, "validation_error", "limit: Input should be less than or equal to 300");
      }
      return HttpResponse.json({ centre: 1, nodes: [orders, cancel, getOrder], edges: [writeEdge, readEdge], truncated: false });
    }),
    http.get(`${GRAPH}/nodes/:nodeId/blast-radius`, () =>
      HttpResponse.json({
        graph_id: GRAPH_ID, start: status, total: 2, truncated: false,
        counts: { component: { confirmed: 1, uncertain: 1 } },
        notes: ["Code that reads the whole table without naming columns is marked uncertain."],
        items: [
          {
            node: cancel, category: "component", certainty: "confirmed", depth: 1, direct: true,
            path: [{ edge_id: 10, src: 2, dst: 3, relation: "written by", kind: "writes", certainty: "confirmed", edge_certainty: "confirmed" }],
          },
          {
            node: getOrder, category: "component", certainty: "uncertain", depth: 1, direct: true,
            path: [{ edge_id: 11, src: 2, dst: 4, relation: "read by", kind: "reads", certainty: "uncertain", edge_certainty: "confirmed" }],
          },
        ],
        queries_total: 1,
        queries: [{
          edge_id: 10, node_id: 3, target_id: 1, target: "orders", operation: "write", certainty: "exact",
          reason: "SQL string passed to execute()", path: "app/main.py", line: 61, query_sha256: "c".repeat(64),
          url: `https://github.com/acme/shop/blob/${SHA}/app/main.py#L61`,
        }],
      }),
    ),
    http.get(`${GRAPH}/edges/10`, () =>
      HttpResponse.json({
        ...writeEdge, source: cancel, target: orders, evidence_total: 1,
        evidence: [{
          type: "source_fact", certainty: "confirmed", detail: "UPDATE orders SET status = … (app/main.py:61)",
          url: `https://github.com/acme/shop/blob/${SHA}/app/main.py#L61`,
          data: { resolution: "exact", detector: "python.sql" },
        }],
      }),
    ),
  ];
}

describe("dependency graph", () => {
  it("builds a graph when none exists and shows it when the job succeeds", async () => {
    let latest: typeof graph | null = null;
    let jobs: unknown[] = [];
    server.use(...signedIn(), ...baseHandlers({ latest: null }));
    server.use(
      http.get(`${PROJECT}/graphs/latest`, () =>
        latest ? HttpResponse.json(latest) : problem(404, "not_found", "No graph has been built"),
      ),
      http.get(`${ORGS}/jobs`, () => HttpResponse.json(page(jobs))),
      http.post(`${PROJECT}/graphs/build`, () => {
        jobs = [job("running")];
        setTimeout(() => {
          jobs = [{ ...job("succeeded"), finished_at: "2026-01-04T00:00:01Z" }];
          latest = graph;
        }, 50);
        return HttpResponse.json(job("queued"), { status: 202 });
      }),
    );
    renderAt(`/orgs/${ORG_ID}/graph`);
    expect(await screen.findByText(/No graph has been built for this project/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Build graph" }));
    expect(await screen.findByText(/Version 3/, {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText("up to date")).toBeInTheDocument();
    expect(screen.getByText(/no snapshot of a document database exists/)).toBeInTheDocument();
    expect(screen.getByText("acme/shop")).toBeInTheDocument();
  });

  it("hides the build button from members without graph.build and flags stale graphs", async () => {
    server.use(
      ...signedIn("viewer", ["org.read", "project.read", "graph.read"]),
      ...baseHandlers({ latest: { ...graph, stale: true } }),
    );
    renderAt(`/orgs/${ORG_ID}/graph`);
    expect(await screen.findByText(/stale: newer scans or snapshots exist/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Rebuild graph/ })).toBeNull();
  });

  it("searches nodes, marks missing ones, and shows a blast radius with evidence per edge", async () => {
    server.use(...signedIn(), ...baseHandlers());
    renderAt(`/orgs/${ORG_ID}/graph`);
    const list = await screen.findByRole("list", { name: "Nodes" });
    expect(within(list).getByText("product_reviews").closest("button")).toHaveTextContent("not found");

    await userEvent.type(screen.getByLabelText("Search nodes"), "stat");
    await waitFor(() => expect(within(list).queryByText("public.orders")).toBeNull());
    await userEvent.click(within(list).getByText("status"));
    expect(await screen.findByText(/Inside/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Blast radius" }));
    expect(await screen.findByText(/without naming columns is marked uncertain/)).toBeInTheDocument();
    const cancelItem = screen.getByRole("button", { name: /POST \/orders\/\{order_id\}\/cancel/ }).closest("li")!;
    expect(within(cancelItem).getByText("confirmed")).toBeInTheDocument();
    const getItem = screen.getByRole("button", { name: /GET \/orders\/\{order_id\}/ }).closest("li")!;
    expect(within(getItem).getByText("uncertain")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "app/main.py:61" })).toHaveAttribute(
      "href", `https://github.com/acme/shop/blob/${SHA}/app/main.py#L61`,
    );

    await userEvent.click(within(cancelItem).getByRole("button", { name: "written by" }));
    const evidence = await screen.findByLabelText("Edge evidence");
    expect(within(evidence).getByText(/UPDATE orders SET status/)).toBeInTheDocument();
    expect(within(evidence).getByRole("link", { name: "view source" })).toHaveAttribute(
      "href", `https://github.com/acme/shop/blob/${SHA}/app/main.py#L61`,
    );
    expect(within(evidence).getByText("confidence 1.00")).toBeInTheDocument();
  });

  it("finds the path between two nodes", async () => {
    const asked: string[] = [];
    server.use(...signedIn(), ...baseHandlers(),
      http.get(`${GRAPH}/path`, ({ request }) => {
        const url = new URL(request.url);
        asked.push(`${url.searchParams.get("from")}>${url.searchParams.get("to")}`);
        return HttpResponse.json(
          url.searchParams.get("to") === "1"
            ? { found: true, certainty: "confirmed", nodes: [cancel, orders], steps: [
                { src: cancel.id, dst: 1, edge_id: 10, kind: "writes", relation: "writes",
                  certainty: "confirmed", edge_certainty: "confirmed" }] }
            : { found: false, certainty: null, nodes: [], steps: [] },
        );
      }),
    );
    renderAt(`/orgs/${ORG_ID}/graph`);
    const list = await screen.findByRole("list", { name: "Nodes" });
    await userEvent.click(within(list).getByText(cancel.label));
    await userEvent.click(await screen.findByRole("tab", { name: "Path to…" }));
    const lists = await screen.findAllByRole("list", { name: "Nodes" });
    await userEvent.click(await within(lists[1]!).findByText("public.orders"));
    const path = await screen.findByRole("region", { name: "Path" });
    expect(within(path).getByText("writes")).toBeInTheDocument();
    expect(path).toHaveTextContent("→ public.orders");
    await userEvent.click(within(lists[1]!).getByText("product_reviews"));
    expect(await screen.findByText(/No path/)).toBeInTheDocument();
    expect(asked[0]).toBe(`${cancel.id}>1`);
  });

  it("draws the neighbourhood of a node", async () => {
    server.use(...signedIn(), ...baseHandlers());
    renderAt(`/orgs/${ORG_ID}/graph`);
    const list = await screen.findByRole("list", { name: "Nodes" });
    await userEvent.click(within(list).getByText("public.orders"));
    const canvas = await screen.findByTestId("graph-canvas");
    await waitFor(() => expect(within(canvas).getByText("POST /orders/{order_id}/cancel")).toBeInTheDocument(), {
      timeout: 4000,
    });
    expect(within(canvas).getByText("GET /orders/{order_id}")).toBeInTheDocument();
  });

  it("tells same-named nodes apart by where they live", () => {
    const n = (key: string, label: string) => ({ ...node(9, "column", label), key });
    expect(nodeContext(n("db:c1:column:public/orders/id", "id"))).toBe("public.orders.id");
    expect(nodeContext(n("db:c2:key_pattern:db5/order%3A%2A", "order:*"))).toBe("db5.order:*");
    expect(nodeContext(n("code:r:function:app/main.py::create_order", "create_order"))).toBe("app/main.py");
    expect(nodeContext(n("code:r:component:a1", "GET /orders"))).toBeNull();
    expect(nodeContext(n("db:c1", "demo-shop-postgres"))).toBeNull();
  });
});
