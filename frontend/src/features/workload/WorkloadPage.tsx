import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, Input, PageHeader, Spinner, Textarea } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import { isActive } from "../schemas/hooks";
import {
  useCapture,
  useCaptureJob,
  useCaptures,
  useExplain,
  useStartCapture,
  useWorkloadComparison,
  type Capture,
  type Recommendation,
} from "./hooks";

const ENGINES = ["postgresql", "mysql", "sqlite"];
const ms = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(2)} ms`);

export function WorkloadPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Workload Intelligence"
        description="Statistics the database already keeps: costly queries, regressions, indexes and query plans. Nothing is changed or applied."
      />
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="Create a project and add a database connection first."
          action={
            <Link to={`/orgs/${orgId}/projects`}>
              <Button variant="secondary">Go to projects</Button>
            </Link>
          }
        />
      ) : (
        <>
          <label className="flex items-center gap-2 text-sm text-slate-300">
            Project
            <select className={selectClass} value={projectId} onChange={(e) => setParams({ project: e.target.value })}>
              {projects.data.items.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <Workload
            key={projectId}
            orgId={orgId}
            projectId={projectId}
            selected={params.get("capture") ?? ""}
            onOpen={(id) => setParams({ project: projectId, capture: id })}
          />
        </>
      )}
    </div>
  );
}

function Workload({ orgId, projectId, selected, onOpen }: { orgId: string; projectId: string; selected: string; onOpen: (id: string) => void }) {
  const canCapture = useCan(orgId, "workload.capture");
  const connections = useConnections(orgId, projectId);
  const captures = useCaptures(orgId, projectId);
  const start = useStartCapture(orgId, projectId);
  const job = useCaptureJob(orgId, projectId, start.data?.id);
  const [connectionId, setConnectionId] = useState("");
  const [label, setLabel] = useState("");
  const [base, setBase] = useState("");

  if (connections.isPending || captures.isPending) return <Spinner />;
  if (connections.isError) return <ErrorBanner message={errorMessage(connections.error)} />;
  if (captures.isError) return <ErrorBanner message={errorMessage(captures.error)} />;
  const usable = connections.data.items.filter((c) => ENGINES.includes(c.adapter_id));
  const chosen = connectionId || usable[0]?.id || "";
  const running = start.isPending || isActive(job.data);

  return (
    <>
      <Card className="space-y-3 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Captures</h2>
        {!canCapture ? (
          <p className="text-sm text-slate-400">Your role can read captures but not take them.</p>
        ) : usable.length === 0 ? (
          <p className="text-sm text-slate-400">Workload capture works with PostgreSQL, MySQL and SQLite connections. Add one first.</p>
        ) : (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              start.mutate({ connection_id: chosen, label });
            }}
          >
            <select aria-label="Connection" className={selectClass} value={chosen} onChange={(e) => setConnectionId(e.target.value)}>
              {usable.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({c.adapter_id}, {c.environment})
                </option>
              ))}
            </select>
            <Input aria-label="Label" placeholder="Label, e.g. before release" value={label} onChange={(e) => setLabel(e.target.value)} />
            <Button type="submit" disabled={running}>
              {running ? "Capturing…" : "Capture workload"}
            </Button>
          </form>
        )}
        {start.isError ? <ErrorBanner message={errorMessage(start.error)} /> : null}
        {job.data?.status === "failed" ? (
          <ErrorBanner message={`The capture failed: ${String(job.data.error?.message ?? "unknown error")}`} />
        ) : null}
        <ul className="space-y-1 text-sm">
          {captures.data.items.map((c) => (
            <li key={c.id} className="flex flex-wrap items-center gap-2">
              <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(c.id)}>
                {c.label || "Unlabelled capture"}
              </button>
              <span className="text-xs text-slate-500">
                {c.engine} {c.server_version} · {c.query_count} queries · {new Date(c.created_at).toLocaleString()}
              </span>
            </li>
          ))}
        </ul>
      </Card>
      {selected ? (
        <>
          <CaptureView orgId={orgId} projectId={projectId} captureId={selected} />
          {captures.data.items.length > 1 ? (
            <Card className="space-y-2 p-4">
              <label className="flex items-center gap-2 text-sm text-slate-300">
                Compare with another capture
                <select className={selectClass} value={base} onChange={(e) => setBase(e.target.value)}>
                  <option value="">choose…</option>
                  {captures.data.items
                    .filter((c) => c.id !== selected)
                    .map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.label || "Unlabelled capture"} ({new Date(c.created_at).toLocaleString()})
                      </option>
                    ))}
                </select>
              </label>
              <Compare orgId={orgId} projectId={projectId} base={base} head={selected} />
            </Card>
          ) : null}
        </>
      ) : null}
      {canCapture && chosen ? <Explain orgId={orgId} projectId={projectId} connectionId={chosen} /> : null}
    </>
  );
}

function CaptureView({ orgId, projectId, captureId }: { orgId: string; projectId: string; captureId: string }) {
  const capture = useCapture(orgId, projectId, captureId);
  if (capture.isPending) return <Spinner />;
  if (capture.isError) return <ErrorBanner message={errorMessage(capture.error)} />;
  const c: Capture = capture.data;
  return (
    <section aria-label="Capture result" className="space-y-4">
      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">{c.label || "Unlabelled capture"}</h2>
        <p className="text-xs text-slate-500">
          Counters since {c.stats_since ?? "an unknown time"} · {c.tables.length} tables · {c.indexes.length} indexes
        </p>
        {c.limitations.length > 0 ? (
          <ul aria-label="Limitations" className="rounded border border-dashed border-amber-500/60 p-2 text-xs text-amber-200">
            {c.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        ) : null}
        {c.queries.length === 0 ? (
          <p className="text-sm text-slate-400">No query statistics in this capture.</p>
        ) : (
          <table className="w-full text-left text-xs">
            <caption className="sr-only">Queries by total time</caption>
            <thead className="text-slate-500">
              <tr>
                <th className="py-1">Query (values removed)</th>
                <th>Calls</th>
                <th>Total</th>
                <th>Mean</th>
                <th>Rows</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800">
              {c.queries.slice(0, 25).map((q) => (
                <tr key={q.fingerprint}>
                  <td className="max-w-md break-words py-1 pr-2 font-mono text-slate-300">{q.text}</td>
                  <td>{q.calls}</td>
                  <td>{ms(q.total_ms)}</td>
                  <td>{ms(q.mean_ms)}</td>
                  <td>
                    {q.rows_returned}
                    {q.rows_examined != null ? ` of ${q.rows_examined} examined` : ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {c.queries.length > 25 ? (
          <p className="text-xs text-slate-500">The 25 costliest of {c.queries.length} are shown.</p>
        ) : null}
      </Card>
      <Card className="space-y-3 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Recommendations ({c.recommendations.length})</h2>
        {c.recommendations.length === 0 ? (
          <p className="text-sm text-slate-400">
            The statistics in this capture support no recommendation. That is not proof that nothing can be improved.
          </p>
        ) : (
          c.recommendations.map((r) => <Advice key={`${r.kind}-${r.change}-${r.problem}`} item={r} />)
        )}
      </Card>
    </section>
  );
}

function Advice({ item }: { item: Recommendation }) {
  return (
    <article className="space-y-1 border-t border-slate-800 pt-2 text-sm">
      <p className="flex flex-wrap items-center gap-2 text-slate-100">
        <Badge tone={item.confidence === "low" ? "amber" : "sky"}>{item.confidence} confidence</Badge>
        {item.problem}
      </p>
      <ul className="list-disc pl-5 text-xs text-slate-400">
        {item.evidence.map((e) => (
          <li key={e}>{e}</li>
        ))}
      </ul>
      <p className="font-mono text-xs text-slate-300">{item.change}</p>
      <dl className="text-xs text-slate-500">
        <div>Expected benefit: {item.benefit}</div>
        <div>Downside: {item.downside}</div>
        <div>How to verify: {item.verification}</div>
      </dl>
    </article>
  );
}

function Compare({ orgId, projectId, base, head }: { orgId: string; projectId: string; base: string; head: string }) {
  const comparison = useWorkloadComparison(orgId, projectId, base, head);
  if (!base) return null;
  if (comparison.isPending) return <Spinner />;
  if (comparison.isError) return <ErrorBanner message={errorMessage(comparison.error)} />;
  return (
    <>
      <p className="text-xs text-slate-500">
        {comparison.data.interval
          ? "Later figures cover what ran between the two captures."
          : "The counters were reset or the connections differ: each figure covers its own whole capture."}
      </p>
      <ul aria-label="Comparison" className="space-y-1 text-sm">
        {comparison.data.items.map((i) => (
          <li key={i.fingerprint} className="flex flex-wrap items-center gap-2">
            <Badge tone={i.change === "regressed" ? "amber" : i.change === "improved" ? "emerald" : "slate"}>
              {i.change.replaceAll("_", " ")}
            </Badge>
            <span className="font-mono text-xs text-slate-300">{i.text}</span>
            <span className="text-xs text-slate-500">
              {ms(i.base_mean_ms)} → {ms(i.head_mean_ms)} ({i.head_calls} calls)
            </span>
          </li>
        ))}
      </ul>
    </>
  );
}

function Explain({ orgId, projectId, connectionId }: { orgId: string; projectId: string; connectionId: string }) {
  const explain = useExplain(orgId, projectId);
  const [sql, setSql] = useState("");
  return (
    <Card className="space-y-2 p-4">
      <h2 className="text-sm font-semibold text-slate-100">Explain a query</h2>
      <p className="text-xs text-slate-500">
        One SELECT, planned on the connection chosen above. It is not executed, and neither the query nor the plan is stored.
      </p>
      <form
        className="space-y-2"
        onSubmit={(e) => {
          e.preventDefault();
          explain.mutate({ connectionId, sql });
        }}
      >
        <Textarea aria-label="SELECT statement" rows={4} className="font-mono" value={sql} onChange={(e) => setSql(e.target.value)} required />
        <Button type="submit" disabled={explain.isPending}>
          Explain
        </Button>
      </form>
      {explain.isError ? <ErrorBanner message={errorMessage(explain.error)} /> : null}
      {explain.data ? (
        <div aria-label="Query plan" role="region" className="text-xs">
          <ul className="font-mono text-slate-300">
            {explain.data.nodes.map((n, i) => (
              <li key={i} style={{ paddingLeft: n.depth * 16 }}>
                {n.operation}
                {n.relation ? ` on ${n.relation}` : ""}
                {n.index ? ` using ${n.index}` : ""}
                {n.rows != null ? ` · ~${n.rows} rows` : ""}
              </li>
            ))}
          </ul>
          <ul className="text-amber-200">
            {explain.data.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </Card>
  );
}
