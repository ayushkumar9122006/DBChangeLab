import { Fragment, useState, type FormEvent, type ReactNode } from "react";
import { Link, useSearchParams } from "react-router";
import { Button, Card, EmptyState, ErrorBanner, Input, PageHeader, Spinner, Textarea } from "../../components/ui";
import { errorMessage, type Schemas } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import { isActive } from "../schemas/hooks";
import {
  useExperiment,
  useExperimentJob,
  useExperiments,
  useStartExperiment,
  type Experiment,
} from "./hooks";

const ENGINES = ["postgresql", "mysql", "mariadb", "sqlite"];
const ENVIRONMENTS = ["development", "test"];
const ms = (v: number | null | undefined) => (v == null ? "—" : `${v.toFixed(2)} ms`);
const BAD = ["change_failed", "queries_broke", "broke", "failed", "refused", "migration_fails", "left_partial", "not_recovered", "recovery_failed", "violated", "partially_applied", "block", "critical", "high", "fail"];
const WARN = ["slower", "inconclusive", "error_before", "cancelled", "not_reproduced", "warning", "medium", "unknown"];

export function Tag({ value }: { value: string }) {
  const tone = BAD.includes(value)
    ? "border-rose-500/60 text-rose-300"
    : WARN.includes(value)
      ? "border-amber-500/60 text-amber-300"
      : ["faster", "recovered", "rolled_back", "passed", "pass"].includes(value)
        ? "border-emerald-500/40 text-emerald-300"
        : "border-slate-700 text-slate-300";
  return (
    <span className={`inline-flex rounded border px-1.5 py-0.5 text-[11px] font-semibold uppercase ${tone}`}>
      {value.replaceAll("_", " ")}
    </span>
  );
}

export function ExperimentsPage() {
  return (
    <ProjectPage
      title="Experiments & Benchmarks"
      description="Try a change on a disposable copy of a development or test database and measure your queries before and after."
      param="experiment"
    >
      {(props) => <Experiments {...props} />}
    </ProjectPage>
  );
}

export interface ProjectViewProps {
  orgId: string;
  projectId: string;
  selected: string;
  onOpen: (id: string) => void;
}

export function ProjectPage({
  title,
  description,
  param,
  children,
}: {
  title: string;
  description: string;
  param: string;
  children: (props: ProjectViewProps) => ReactNode;
}) {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";

  return (
    <div className="space-y-6">
      <PageHeader title={title} description={description} />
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
          <Fragment key={projectId}>
            {children({
              orgId,
              projectId,
              selected: params.get(param) ?? "",
              onOpen: (id) => setParams({ project: projectId, [param]: id }),
            })}
          </Fragment>
        </>
      )}
    </div>
  );
}

function Experiments({ orgId, projectId, selected, onOpen }: ProjectViewProps) {
  const canRun = useCan(orgId, "experiment.run");
  const connections = useConnections(orgId, projectId);
  const experiments = useExperiments(orgId, projectId);

  if (connections.isPending || experiments.isPending) return <Spinner />;
  if (connections.isError) return <ErrorBanner message={errorMessage(connections.error)} />;
  if (experiments.isError) return <ErrorBanner message={errorMessage(experiments.error)} />;
  const usable = connections.data.items.filter(isUsable);

  return (
    <>
      {!canRun ? (
        <p className="text-sm text-slate-400">Your role can read experiments but not run them.</p>
      ) : usable.length === 0 ? (
        <p className="text-sm text-slate-400">
          Experiments need a PostgreSQL, MySQL, MariaDB or SQLite connection marked development or test.
        </p>
      ) : (
        <NewExperiment orgId={orgId} projectId={projectId} connections={usable} />
      )}
      <Recent title="Recent experiments" items={experiments.data.items} onOpen={onOpen} />
      {selected ? <Result orgId={orgId} projectId={projectId} id={selected} /> : null}
    </>
  );
}

function NewExperiment({ orgId, projectId, connections }: { orgId: string; projectId: string; connections: { id: string; name: string; adapter_id: string; environment: string }[] }) {
  const start = useStartExperiment(orgId, projectId);
  const job = useExperimentJob(orgId, projectId, start.data?.id);
  const [connectionId, setConnectionId] = useState("");
  const [label, setLabel] = useState("");
  const [change, setChange] = useState("");
  const [queries, setQueries] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const [fill, setFill] = useState("");
  const [rows, setRows] = useState("");
  const chosen = connectionId || connections[0]?.id || "";
  const running = start.isPending || isActive(job.data);

  function submit(event: FormEvent) {
    event.preventDefault();
    start.mutate({
      connection_id: chosen,
      label,
      change,
      queries: queries.split(";").map((q) => q.trim()).filter(Boolean),
      iterations: 20,
      generate: fill.trim() && rows ? [{ table: fill.trim(), rows: Number(rows) }] : [],
      authorized,
    });
  }

  return (
    <Card className="p-4">
      <form className="space-y-2" onSubmit={submit}>
        <h2 className="text-sm font-semibold text-slate-100">New experiment</h2>
        <div className="flex flex-wrap gap-2">
          <select aria-label="Connection" className={selectClass} value={chosen} onChange={(e) => setConnectionId(e.target.value)}>
            {connections.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.adapter_id}, {c.environment})
              </option>
            ))}
          </select>
          <Input aria-label="Label" placeholder="Label" value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>
        <Textarea aria-label="Change (SQL)" placeholder="Change to try, e.g. CREATE INDEX …" rows={4} className="font-mono" value={change} onChange={(e) => setChange(e.target.value)} required />
        <Textarea aria-label="Workload queries" placeholder="SELECT statements to measure, separated by ;" rows={4} className="font-mono" value={queries} onChange={(e) => setQueries(e.target.value)} required />
        <div className="flex flex-wrap gap-2">
          <Input aria-label="Table to fill with made-up rows" placeholder="Table to fill in the copy (optional)" value={fill} onChange={(e) => setFill(e.target.value)} />
          <Input aria-label="Made-up rows" placeholder="Made-up rows" type="number" min={1} max={1000000} value={rows} onChange={(e) => setRows(e.target.value)} />
        </div>
        <label className="flex items-start gap-2 text-sm text-slate-300">
          <input type="checkbox" className="mt-1" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
          I authorise a disposable copy of this database: the change is applied to the copy, which is then deleted.
        </label>
        {start.isError ? <ErrorBanner message={errorMessage(start.error)} /> : null}
        <Button type="submit" disabled={!authorized || running}>
          {running ? (job.data?.progress_message ?? "Running…") : "Run experiment"}
        </Button>
      </form>
    </Card>
  );
}

function Result({ orgId, projectId, id }: { orgId: string; projectId: string; id: string }) {
  const experiment = useExperiment(orgId, projectId, id);
  if (experiment.isPending) return <Spinner />;
  if (experiment.isError) return <ErrorBanner message={errorMessage(experiment.error)} />;
  const e: Experiment = experiment.data;
  const r = e.result;
  return (
    <section aria-label="Experiment result">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-100">{e.label || "Unlabelled experiment"}</h2>
          <Tag value={r ? r.outcome : e.status} />
          <a
            className="ml-auto text-xs text-sky-400 hover:underline"
            href={`/api/v1/organizations/${orgId}/projects/${projectId}/experiments/${e.id}/report`}
            download={`experiment-${e.id}.md`}
          >
            Download report
          </a>
        </div>
        {e.error ? <ErrorBanner message={e.error} /> : null}
        <pre className="overflow-x-auto rounded bg-slate-950 p-2 text-xs text-slate-300">{e.spec.change}</pre>
        {r ? (
          <>
            <p className="text-xs text-slate-500">
              {r.engine} {r.version} · {r.isolation} · {r.cleaned ? "copy deleted" : "COPY NOT DELETED"}
            </p>
            <ul className="text-xs text-slate-400">
              {r.steps.map((s, i) => (
                <li key={i} className={s.error ? "text-rose-300" : undefined}>
                  {s.statement} — {s.error ?? ms(s.duration_ms)}
                </li>
              ))}
            </ul>
            <table className="w-full text-left text-xs">
              <caption className="sr-only">Queries before and after</caption>
              <thead className="text-slate-500">
                <tr>
                  <th className="py-1">Query</th>
                  <th>Median before</th>
                  <th>Median after</th>
                  <th>Result</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800">
                {r.queries.map((q) => (
                  <tr key={q.query}>
                    <td className="max-w-md break-words py-1 pr-2 font-mono text-slate-300">
                      {q.query}
                      {q.after?.error || q.before.error ? (
                        <p className="text-rose-300">{q.after?.error ?? q.before.error}</p>
                      ) : null}
                      {q.rows_changed ? <p className="text-amber-300">The number of rows changed.</p> : null}
                    </td>
                    <td>{ms(q.before.p50_ms)}</td>
                    <td>{ms(q.after?.p50_ms)}</td>
                    <td>
                      <Tag value={q.outcome} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <ul className="text-xs text-slate-500">
              {r.notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </>
        ) : null}
      </Card>
    </section>
  );
}

export function isUsable(c: { adapter_id: string; environment: string }) {
  return ENGINES.includes(c.adapter_id) && ENVIRONMENTS.includes(c.environment);
}

export function Recent({
  title,
  items,
  onOpen,
}: {
  title: string;
  items: Schemas["ExperimentSummaryOut"][];
  onOpen: (id: string) => void;
}) {
  return (
    <Card className="space-y-2 p-4">
      <h2 className="text-sm font-semibold text-slate-100">{title}</h2>
      {items.length === 0 ? <p className="text-sm text-slate-500">None yet.</p> : null}
      <ul className="space-y-1 text-sm">
        {items.map((e) => (
          <li key={e.id} className="flex flex-wrap items-center gap-2">
            <Tag value={e.status} />
            <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(e.id)}>
              {e.label || "Unlabelled"}
            </button>
            <span className="text-xs text-slate-500">{new Date(e.created_at).toLocaleString()}</span>
            {!e.cleaned && e.status !== "pending" ? (
              <span className="text-xs text-rose-300">A disposable copy may still exist.</span>
            ) : null}
          </li>
        ))}
      </ul>
    </Card>
  );
}
