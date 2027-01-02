import { lazy, Suspense, useEffect, useState, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, Input, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { JsonView, selectClass } from "../schemas/components";
import { isActive, type Job } from "../schemas/hooks";
import {
  useBlastRadius,
  useBuildGraph,
  useDependencies,
  useEdgeDetail,
  useGraphBuildJob,
  useLatestGraph,
  useNeighbourhood,
  useNodeDetail,
  useNodeSearch,
  usePath,
  type BlastRadius,
  type GraphDetail,
  type GraphNode,
  type NodeFilters,
  type Reached,
  type Step,
  type Traversal,
} from "./hooks";

// React Flow and ELK are large: load them only when a graph is shown.
const GraphCanvas = lazy(() => import("./GraphCanvas"));

const CERTAINTY_TONE = { confirmed: "emerald", inferred: "sky", uncertain: "amber" } as const;

export function GraphCertainty({ certainty }: { certainty: string }) {
  return <Badge tone={CERTAINTY_TONE[certainty as keyof typeof CERTAINTY_TONE] ?? "slate"}>{certainty}</Badge>;
}

const CATEGORY_LABEL: Record<string, string> = {
  database_object: "Database objects",
  component: "Application components",
  code: "Code (files and functions)",
  service: "Services",
  other: "Other",
};

/**
 * Where a node lives, from its key, so that same-named nodes (the many `id` columns) can be
 * told apart: `db:{conn}:column:public/orders/id` → `public.orders.id`,
 * `code:{repo}:function:app/main.py::create` → `app/main.py`.
 */
export function nodeContext(node: GraphNode): string | null {
  const parts = node.key.split(":");
  let where: string | null = null;
  if (parts[0] === "db" && parts.length > 3) where = parts.slice(3).join(":").replaceAll("/", ".");
  else if (parts[0] === "code" && (parts[2] === "function" || parts[2] === "file")) {
    where = parts.slice(3).join(":").split("::")[0] ?? null;
  }
  if (where) {
    try {
      where = decodeURIComponent(where); // object keys escape ':' and '*' (Redis key patterns)
    } catch {
      // keep the raw key
    }
  }
  return where && where !== node.label ? where : null;
}

function NodeTitle({ node, showWhere = false }: { node: GraphNode; showWhere?: boolean }) {
  const where = showWhere ? nodeContext(node) : null;
  return (
    <span className="inline-flex flex-wrap items-baseline gap-x-1.5">
      <span className="font-medium text-slate-100">{node.label}</span>
      <span className="text-xs text-slate-500">{node.kind.replaceAll("_", " ")}</span>
      {node.status !== "present" ? <Badge tone="amber">{node.status.replace("_", " ")}</Badge> : null}
      {where ? <span className="basis-full truncate font-mono text-[10px] text-slate-500">{where}</span> : null}
    </span>
  );
}

// ---------------------------------------------------------------- build status

function BuildJobStatus({ job }: { job: Job }) {
  if (isActive(job)) {
    return (
      <p className="text-sm text-slate-300">
        <Spinner label={`Building graph · ${job.progress_message ?? job.status}`} />
      </p>
    );
  }
  if (job.status === "failed") {
    const error = job.error as { category?: string; message?: string } | null;
    return (
      <p className="text-sm text-slate-300">
        <Badge tone="amber">failed</Badge> Last build failed: {error?.category ?? "error"} — {error?.message ?? ""}
      </p>
    );
  }
  if (job.status === "cancelled") {
    return (
      <p className="text-sm text-slate-300">
        <Badge tone="amber">cancelled</Badge> The last build was cancelled.
      </p>
    );
  }
  return null;
}

function GraphSummary({ graph }: { graph: GraphDetail }) {
  return (
    <div className="space-y-3 text-sm text-slate-300">
      <p>
        <span className="font-medium text-slate-100">Version {graph.version}</span> · {graph.node_count} nodes ·{" "}
        {graph.edge_count} edges · built {new Date(graph.created_at).toLocaleString()} in{" "}
        {Math.round(graph.duration_ms)} ms{" "}
        {graph.stale ? (
          <Badge tone="amber">stale: newer scans or snapshots exist</Badge>
        ) : (
          <Badge tone="emerald">up to date</Badge>
        )}
      </p>
      <div>
        <p className="text-xs uppercase tracking-wide text-slate-500">Built from</p>
        {graph.inputs.length === 0 ? (
          <p className="text-slate-400">No scans or snapshots: the graph is empty.</p>
        ) : (
          <ul className="mt-1 space-y-0.5">
            {graph.inputs.map((i) => (
              <li key={`${i.kind}:${i.id}`}>
                <Badge>{i.kind}</Badge> {i.label} <span className="text-slate-500">{i.detail}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
      {graph.warnings.length > 0 ? (
        <div>
          <p className="text-xs uppercase tracking-wide text-amber-400">Warnings</p>
          <ul className="mt-1 list-disc pl-5 text-amber-200/90">
            {graph.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <details>
        <summary className="cursor-pointer text-xs text-slate-400">Limitations of this graph</summary>
        <ul className="mt-1 list-disc pl-5 text-xs text-slate-400">
          {graph.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </details>
    </div>
  );
}

function BuildPanel({ orgId, projectId, graph }: { orgId: string; projectId: string; graph: GraphDetail | null }) {
  const job = useGraphBuildJob(orgId, projectId);
  const build = useBuildGraph(orgId, projectId);
  const canBuild = useCan(orgId, "graph.build");
  const current = job.data ?? undefined;
  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 flex-1">
          {graph ? (
            <GraphSummary graph={graph} />
          ) : (
            <p className="text-sm text-slate-400">
              No graph has been built for this project. A graph is built from the latest source scan of each
              repository and the latest schema snapshot of each connection.
            </p>
          )}
        </div>
        {canBuild ? (
          <Button onClick={() => build.mutate()} disabled={build.isPending || isActive(current)}>
            {isActive(current) ? "Building…" : graph ? "Rebuild graph" : "Build graph"}
          </Button>
        ) : null}
      </div>
      {current && current.kind === "graph.build" ? <BuildJobStatus job={current} /> : null}
      {build.isError ? <ErrorBanner message={errorMessage(build.error)} /> : null}
    </Card>
  );
}

// ---------------------------------------------------------------- search

function NodeSearch({
  orgId,
  projectId,
  graphId,
  selected,
  onSelect,
}: {
  orgId: string;
  projectId: string;
  graphId: string;
  selected: number | null;
  onSelect: (id: number) => void;
}) {
  const [filters, setFilters] = useState<NodeFilters>({ q: "" });
  const [text, setText] = useState("");
  useEffect(() => {
    const t = setTimeout(() => setFilters((f) => ({ ...f, q: text.trim() })), 250);
    return () => clearTimeout(t);
  }, [text]);
  const nodes = useNodeSearch(orgId, projectId, graphId, filters);
  return (
    <Card className="flex max-h-[680px] flex-col gap-2 p-3">
      <Input
        placeholder="Search tables, endpoints, jobs…"
        aria-label="Search nodes"
        value={text}
        onChange={(e) => setText(e.target.value)}
      />
      <div className="flex gap-2">
        <select
          aria-label="Layer"
          className={selectClass}
          value={filters.layer ?? ""}
          onChange={(e) => setFilters((f) => ({ ...f, layer: (e.target.value || undefined) as NodeFilters["layer"] }))}
        >
          <option value="">All layers</option>
          <option value="application">Application</option>
          <option value="database">Database</option>
        </select>
        <select
          aria-label="Status"
          className={selectClass}
          value={filters.status ?? ""}
          onChange={(e) =>
            setFilters((f) => ({ ...f, status: (e.target.value || undefined) as NodeFilters["status"] }))
          }
        >
          <option value="">Any status</option>
          <option value="present">Present</option>
          <option value="not_found">Not found</option>
          <option value="unresolved">Unresolved</option>
        </select>
      </div>
      {nodes.isPending ? (
        <Spinner />
      ) : nodes.isError ? (
        <ErrorBanner message={errorMessage(nodes.error)} />
      ) : (
        <>
          <p className="text-xs text-slate-500">
            {nodes.data.total} node{nodes.data.total === 1 ? "" : "s"}
            {nodes.data.total > nodes.data.items.length ? `, showing ${nodes.data.items.length}` : ""}
          </p>
          <ul className="-mx-1 flex-1 overflow-y-auto text-sm" aria-label="Nodes">
            {nodes.data.items.map((n) => (
              <li key={n.id}>
                <button
                  type="button"
                  onClick={() => onSelect(n.id)}
                  aria-current={n.id === selected ? "true" : undefined}
                  className={`w-full rounded px-1.5 py-1 text-left hover:bg-slate-800 ${n.id === selected ? "bg-slate-800" : ""}`}
                >
                  <NodeTitle node={n} showWhere />
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- traversals

function PathSteps({ path, nodes, onEdge }: { path: Step[]; nodes: Map<number, string>; onEdge: (id: number) => void }) {
  if (path.length === 0) return null;
  return (
    <ol className="mt-1 flex flex-wrap items-center gap-1 text-[11px] text-slate-400">
      {path.map((s, i) => (
        <li key={`${s.edge_id}-${i}`} className="inline-flex items-center gap-1">
          <button
            type="button"
            className="rounded border border-slate-700 px-1 hover:border-slate-400 hover:text-slate-200"
            onClick={() => onEdge(s.edge_id)}
            title={`Edge ${s.kind} (${s.edge_certainty}); this hop counts as ${s.certainty}`}
          >
            {s.relation}
            {s.certainty !== "confirmed" ? ` · ${s.certainty}` : ""}
          </button>
          <span>→ {nodes.get(s.dst) ?? `#${s.dst}`}</span>
        </li>
      ))}
    </ol>
  );
}

function CountsTable({ counts }: { counts: Record<string, Record<string, number>> }) {
  const categories = Object.keys(counts);
  if (categories.length === 0) return null;
  return (
    <table className="text-xs text-slate-300">
      <thead>
        <tr className="text-slate-500">
          <th className="pr-4 text-left font-normal">Category</th>
          {(["confirmed", "inferred", "uncertain"] as const).map((c) => (
            <th key={c} className="px-2 font-normal">
              {c}
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {categories.map((cat) => (
          <tr key={cat}>
            <td className="pr-4">{CATEGORY_LABEL[cat] ?? cat}</td>
            {(["confirmed", "inferred", "uncertain"] as const).map((c) => (
              <td key={c} className="px-2 text-center">
                {counts[cat]?.[c] ?? 0}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function ReachedList({
  data,
  onNode,
  onEdge,
  empty,
}: {
  data: Traversal | BlastRadius;
  onNode: (id: number) => void;
  onEdge: (id: number) => void;
  empty: string;
}) {
  const labels = new Map<number, string>([[data.start.id, data.start.label]]);
  for (const r of data.items) labels.set(r.node.id, r.node.label);
  const groups = new Map<string, Reached[]>();
  for (const r of data.items) groups.set(r.category, [...(groups.get(r.category) ?? []), r]);
  return (
    <div className="space-y-4">
      <CountsTable counts={data.counts as Record<string, Record<string, number>>} />
      {data.notes.length > 0 ? (
        <ul className="list-disc pl-5 text-xs text-amber-200/90">
          {data.notes.map((n) => (
            <li key={n}>{n}</li>
          ))}
        </ul>
      ) : null}
      {data.items.length === 0 ? <p className="text-sm text-slate-400">{empty}</p> : null}
      {[...groups.entries()].map(([category, items]) => (
        <section key={category}>
          <h3 className="mb-1 text-xs uppercase tracking-wide text-slate-500">{CATEGORY_LABEL[category] ?? category}</h3>
          <ul className="space-y-1.5">
            {items.map((r) => (
              <li key={r.node.id} className="rounded border border-slate-800 px-2 py-1.5">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <GraphCertainty certainty={r.certainty} />
                  <button type="button" className="hover:underline" onClick={() => onNode(r.node.id)}>
                    <NodeTitle node={r.node} />
                  </button>
                  <span className="text-xs text-slate-500">
                    {r.direct ? "direct" : "indirect"} · {r.depth} hop{r.depth === 1 ? "" : "s"}
                  </span>
                </div>
                <PathSteps path={r.path} nodes={labels} onEdge={onEdge} />
              </li>
            ))}
          </ul>
        </section>
      ))}
      {data.truncated ? (
        <p className="text-xs text-amber-300">
          Showing {data.items.length} of {data.total} reached nodes.
        </p>
      ) : null}
    </div>
  );
}

function BlastRadiusView(props: {
  orgId: string;
  projectId: string;
  graphId: string;
  nodeId: number;
  onNode: (id: number) => void;
  onEdge: (id: number) => void;
}) {
  const blast = useBlastRadius(props.orgId, props.projectId, props.graphId, props.nodeId, true);
  if (blast.isPending) return <Spinner />;
  if (blast.isError) return <ErrorBanner message={errorMessage(blast.error)} />;
  const data = blast.data;
  return (
    <div className="space-y-4">
      <p className="text-xs text-slate-400">
        What may break if <span className="text-slate-200">{data.start.label}</span> changes. A path is only as
        certain as its weakest hop: an <GraphCertainty certainty="uncertain" /> item depends on code whose
        exact field use is not known.
      </p>
      <ReachedList data={data} onNode={props.onNode} onEdge={props.onEdge} empty="Nothing depends on this node." />
      <section>
        <h3 className="mb-1 text-xs uppercase tracking-wide text-slate-500">
          Potentially affected queries and data access ({data.queries_total})
        </h3>
        {data.queries.length === 0 ? (
          <p className="text-sm text-slate-400">No recorded queries touch this node.</p>
        ) : (
          <ul className="space-y-1 text-xs">
            {data.queries.map((q) => (
              <li key={`${q.edge_id}-${q.path}-${q.line}`} className="flex flex-wrap items-center gap-2">
                <GraphCertainty certainty={q.certainty} />
                <span className="font-mono text-slate-300">{q.operation}</span>
                <span className="text-slate-300">{q.target}</span>
                {q.url ? (
                  <a className="text-sky-300 hover:underline" href={q.url} target="_blank" rel="noreferrer">
                    {q.path}:{q.line}
                  </a>
                ) : (
                  <span className="text-slate-400">
                    {q.path}:{q.line}
                  </span>
                )}
                <span className="text-slate-500">{q.reason}</span>
              </li>
            ))}
            {data.queries_total > data.queries.length ? (
              <li className="text-amber-300">Showing {data.queries.length} of {data.queries_total}.</li>
            ) : null}
          </ul>
        )}
      </section>
    </div>
  );
}

function DependenciesView(props: {
  orgId: string;
  projectId: string;
  graphId: string;
  nodeId: number;
  onNode: (id: number) => void;
  onEdge: (id: number) => void;
}) {
  const deps = useDependencies(props.orgId, props.projectId, props.graphId, props.nodeId, true);
  if (deps.isPending) return <Spinner />;
  if (deps.isError) return <ErrorBanner message={errorMessage(deps.error)} />;
  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-400">
        What <span className="text-slate-200">{deps.data.start.label}</span> uses, directly or through the code it
        calls.
      </p>
      <ReachedList data={deps.data} onNode={props.onNode} onEdge={props.onEdge} empty="This node uses nothing in the graph." />
    </div>
  );
}

/** The dependency path from the selected node to another one. */
function PathView(props: {
  orgId: string;
  projectId: string;
  graphId: string;
  nodeId: number;
  onNode: (id: number) => void;
  onEdge: (id: number) => void;
}) {
  const [target, setTarget] = useState<number | null>(null);
  const path = usePath(props.orgId, props.projectId, props.graphId, props.nodeId, target);
  return (
    <div className="space-y-3">
      <p className="text-xs text-slate-400">
        How the selected node depends on another one: the most certain path, then the shortest.
        Choose where it should lead.
      </p>
      <NodeSearch
        orgId={props.orgId}
        projectId={props.projectId}
        graphId={props.graphId}
        selected={target}
        onSelect={setTarget}
      />
      {target === null ? null : target === props.nodeId ? (
        <p className="text-sm text-slate-400">Choose a node other than the selected one.</p>
      ) : path.isPending ? (
        <Spinner />
      ) : path.isError ? (
        <ErrorBanner message={errorMessage(path.error)} />
      ) : !path.data.found ? (
        <p className="text-sm text-slate-400">
          No path: the selected node does not depend on that one. Try the other direction.
        </p>
      ) : (
        <section aria-label="Path" className="rounded border border-slate-800 p-3">
          {path.data.certainty ? <GraphCertainty certainty={path.data.certainty} /> : null}
          <PathSteps
            path={path.data.steps}
            nodes={new Map(path.data.nodes.map((n) => [n.id, n.label]))}
            onEdge={props.onEdge}
          />
        </section>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- evidence

function EdgePanel(props: { orgId: string; projectId: string; graphId: string; edgeId: number; onClose: () => void; onNode: (id: number) => void }) {
  const edge = useEdgeDetail(props.orgId, props.projectId, props.graphId, props.edgeId);
  return (
    <Card className="space-y-3 p-4">
      <div className="flex items-start justify-between gap-2">
        <h2 className="text-sm font-semibold text-slate-100">Edge evidence</h2>
        <Button variant="secondary" onClick={props.onClose}>
          Close
        </Button>
      </div>
      {edge.isPending ? (
        <Spinner />
      ) : edge.isError ? (
        <ErrorBanner message={errorMessage(edge.error)} />
      ) : (
        <div className="space-y-3 text-sm" aria-label="Edge evidence">
          <p className="flex flex-wrap items-center gap-1.5">
            <button type="button" className="hover:underline" onClick={() => props.onNode(edge.data.source.id)}>
              <NodeTitle node={edge.data.source} />
            </button>
            <span className="font-mono text-xs text-slate-400">—{edge.data.kind}→</span>
            <button type="button" className="hover:underline" onClick={() => props.onNode(edge.data.target.id)}>
              <NodeTitle node={edge.data.target} />
            </button>
          </p>
          <p className="flex items-center gap-2">
            <GraphCertainty certainty={edge.data.certainty} />
            <span className="text-xs text-slate-400">confidence {edge.data.confidence.toFixed(2)}</span>
          </p>
          {Object.keys(edge.data.attributes).length > 0 ? <JsonView value={edge.data.attributes} /> : null}
          <h3 className="text-xs uppercase tracking-wide text-slate-500">
            Evidence ({edge.data.evidence.length}
            {edge.data.evidence_total > edge.data.evidence.length ? ` of ${edge.data.evidence_total}` : ""})
          </h3>
          {edge.data.evidence.length === 0 ? (
            <p className="text-slate-400">This edge is derived from other edges and carries no evidence of its own.</p>
          ) : (
            <ul className="space-y-2">
              {edge.data.evidence.map((ev, i) => (
                <li key={i} className="rounded border border-slate-800 p-2">
                  <div className="flex flex-wrap items-center gap-2 text-xs">
                    <Badge>{ev.type}</Badge>
                    <GraphCertainty certainty={ev.certainty} />
                    {ev.url ? (
                      <a className="text-sky-300 hover:underline" href={ev.url} target="_blank" rel="noreferrer">
                        view source
                      </a>
                    ) : null}
                  </div>
                  {ev.detail ? <p className="mt-1 text-xs text-slate-300">{ev.detail}</p> : null}
                  <details className="mt-1">
                    <summary className="cursor-pointer text-[11px] text-slate-500">Raw evidence</summary>
                    <JsonView value={ev.data} />
                  </details>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </Card>
  );
}

function NodePanel(props: { orgId: string; projectId: string; graphId: string; nodeId: number; onNode: (id: number) => void }) {
  const node = useNodeDetail(props.orgId, props.projectId, props.graphId, props.nodeId);
  if (node.isPending) return <Spinner />;
  if (node.isError) return <ErrorBanner message={errorMessage(node.error)} />;
  const n = node.data;
  return (
    <Card className="space-y-2 p-4 text-sm">
      <h2 className="text-sm font-semibold text-slate-100">
        <NodeTitle node={n} showWhere />
      </h2>
      <p className="break-all font-mono text-[11px] text-slate-500">{n.key}</p>
      {n.parent ? (
        <p className="text-xs text-slate-400">
          Inside{" "}
          <button type="button" className="text-slate-200 hover:underline" onClick={() => props.onNode(n.parent!.id)}>
            {n.parent.label}
          </button>
        </p>
      ) : null}
      <p className="text-xs text-slate-400">
        {n.incoming.length} incoming · {n.outgoing.length} outgoing{n.edges_truncated ? " (truncated)" : ""}
      </p>
      {n.status === "not_found" ? (
        <p className="text-xs text-amber-200">
          The code refers to this object, but no captured snapshot contains it.
        </p>
      ) : n.status === "unresolved" ? (
        <p className="text-xs text-amber-200">The code refers to this object, but its database could not be determined.</p>
      ) : null}
      {Object.keys(n.attributes).length > 0 ? (
        <details>
          <summary className="cursor-pointer text-xs text-slate-500">Attributes</summary>
          <JsonView value={n.attributes} />
        </details>
      ) : null}
    </Card>
  );
}

// ---------------------------------------------------------------- explorer

const TABS = [
  { id: "graph", label: "Neighbourhood" },
  { id: "blast", label: "Blast radius" },
  { id: "deps", label: "Dependencies" },
  { id: "path", label: "Path to…" },
] as const;
type Tab = (typeof TABS)[number]["id"];

function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs text-slate-400">
      <span className="inline-flex items-center gap-1.5">
        <svg width="28" height="6" aria-hidden><line x1="0" y1="3" x2="28" y2="3" stroke="#34d399" strokeWidth="2" /></svg>
        confirmed
      </span>
      <span className="inline-flex items-center gap-1.5">
        <svg width="28" height="6" aria-hidden><line x1="0" y1="3" x2="28" y2="3" stroke="#38bdf8" strokeWidth="2" strokeDasharray="6 4" /></svg>
        inferred
      </span>
      <span className="inline-flex items-center gap-1.5">
        <svg width="28" height="6" aria-hidden><line x1="0" y1="3" x2="28" y2="3" stroke="#fbbf24" strokeWidth="2" strokeDasharray="2 4" /></svg>
        uncertain
      </span>
      <span className="inline-flex items-center gap-1.5">
        <span className="inline-block h-3 w-5 rounded-sm border border-dashed border-rose-400/70" /> not found / unresolved
      </span>
    </div>
  );
}

function NeighbourhoodView(props: {
  orgId: string;
  projectId: string;
  graphId: string;
  nodeId: number;
  selectedEdge: number | null;
  onNode: (id: number) => void;
  onEdge: (id: number) => void;
}) {
  const [depth, setDepth] = useState(1);
  const sub = useNeighbourhood(props.orgId, props.projectId, props.graphId, props.nodeId, depth);
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Legend />
        <label className="flex items-center gap-2 text-xs text-slate-400">
          Depth
          <select className={selectClass} value={depth} onChange={(e) => setDepth(Number(e.target.value))}>
            <option value={1}>1</option>
            <option value={2}>2</option>
            <option value={3}>3</option>
          </select>
        </label>
      </div>
      {sub.isPending ? (
        <Spinner />
      ) : sub.isError ? (
        <ErrorBanner message={errorMessage(sub.error)} />
      ) : (
        <>
          {sub.data.truncated ? (
            <p className="text-xs text-amber-300">
              The neighbourhood is larger than {sub.data.nodes.length} nodes; only the nearest are shown.
            </p>
          ) : null}
          <Suspense fallback={<Spinner label="Loading graph view" />}>
            <GraphCanvas
              subgraph={sub.data}
              selectedEdge={props.selectedEdge}
              onSelectNode={props.onNode}
              onSelectEdge={props.onEdge}
            />
          </Suspense>
          <p className="text-xs text-slate-500">Click a node to centre on it, or an edge to inspect its evidence.</p>
        </>
      )}
    </div>
  );
}

function Explorer({ orgId, projectId, graph }: { orgId: string; projectId: string; graph: GraphDetail }) {
  const [nodeId, setNodeId] = useState<number | null>(null);
  const [edgeId, setEdgeId] = useState<number | null>(null);
  const [tab, setTab] = useState<Tab>("graph");

  const selectNode = (id: number) => {
    setNodeId(id);
    setEdgeId(null);
  };
  const common = { orgId, projectId, graphId: graph.id, onNode: selectNode, onEdge: setEdgeId };
  let body: ReactNode = null;
  if (nodeId !== null) {
    body =
      tab === "graph" ? (
        <NeighbourhoodView {...common} nodeId={nodeId} selectedEdge={edgeId} />
      ) : tab === "blast" ? (
        <BlastRadiusView {...common} nodeId={nodeId} />
      ) : tab === "deps" ? (
        <DependenciesView {...common} nodeId={nodeId} />
      ) : (
        <PathView {...common} nodeId={nodeId} />
      );
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[18rem_minmax(0,1fr)]">
      <NodeSearch orgId={orgId} projectId={projectId} graphId={graph.id} selected={nodeId} onSelect={selectNode} />
      {nodeId === null ? (
        <EmptyState
          title="Select a node"
          description="Search for a table, collection, key pattern, endpoint or job to see its neighbourhood, blast radius and dependencies."
        />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-4 xl:grid-cols-[minmax(0,1fr)_22rem]">
            <div className="space-y-3">
              <div role="tablist" className="flex gap-1 border-b border-slate-800">
                {TABS.map((t) => (
                  <button
                    key={t.id}
                    role="tab"
                    type="button"
                    aria-selected={tab === t.id}
                    onClick={() => setTab(t.id)}
                    className={`-mb-px border-b-2 px-3 py-1.5 text-sm ${tab === t.id ? "border-sky-400 text-slate-100" : "border-transparent text-slate-400 hover:text-slate-200"}`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
              {body}
            </div>
            <div className="space-y-4">
              {edgeId !== null ? (
                <EdgePanel {...common} edgeId={edgeId} onClose={() => setEdgeId(null)} />
              ) : null}
              <NodePanel {...common} nodeId={nodeId} />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- page

function ProjectGraph({ orgId, projectId }: { orgId: string; projectId: string }) {
  const graph = useLatestGraph(orgId, projectId);
  if (graph.isPending) return <Spinner />;
  if (graph.isError) return <ErrorBanner message={errorMessage(graph.error)} />;
  return (
    <div className="space-y-4">
      <BuildPanel orgId={orgId} projectId={projectId} graph={graph.data} />
      {/* Node and edge ids are per graph version: a new graph resets the explorer. */}
      {graph.data ? <Explorer key={graph.data.id} orgId={orgId} projectId={projectId} graph={graph.data} /> : null}
    </div>
  );
}

export function GraphPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  return (
    <div className="space-y-6">
      <PageHeader
        title="Dependency Graph"
        description="How application endpoints, jobs and code depend on database objects, with the evidence behind every edge."
      />
      <p className="text-xs text-slate-500">
        Edges are <GraphCertainty certainty="confirmed" /> when the code names the object exactly and a captured
        snapshot contains it, <GraphCertainty certainty="inferred" /> when a step was derived (an ORM model&apos;s
        table name, a call between functions, a key pattern match), and <GraphCertainty certainty="uncertain" /> when
        the code is dynamic or the match is ambiguous. Nothing here is confirmed by running the application.
      </p>
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="A graph belongs to a project. Create a project, add connections and repositories, then build its graph."
          action={
            <Link to={`/orgs/${orgId}/projects`}>
              <Button variant="secondary">Go to projects</Button>
            </Link>
          }
        />
      ) : (
        <>
          <label className="flex items-center gap-2 text-sm text-slate-400">
            Project
            <select className={selectClass} value={projectId} onChange={(e) => setParams({ project: e.target.value })}>
              {projects.data.items.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <ProjectGraph key={projectId} orgId={orgId} projectId={projectId} />
        </>
      )}
    </div>
  );
}
