import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, PageHeader, Spinner, Textarea } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import {
  useAnalyse,
  useAnalyses,
  useAnalysis,
  useMigrations,
  type Analysis,
  type AnalysisRequest,
  type Finding,
  type RepositoryMigrations,
} from "./hooks";

const ENGINES = ["postgresql", "mysql", "mariadb", "sqlite"];

const RISK_STYLE: Record<string, string> = {
  critical: "border-rose-500 bg-rose-500/20 text-rose-200",
  high: "border-rose-500/40 text-rose-300",
  medium: "border-amber-500/40 text-amber-300",
  low: "border-sky-500/40 text-sky-300",
  info: "border-slate-700 text-slate-400",
  none: "border-emerald-500/40 text-emerald-300",
  unknown: "border-amber-500 border-dashed text-amber-200",
};

export function Risk({ level }: { level: string }) {
  return (
    <span className={`inline-flex rounded border px-1.5 py-0.5 text-[11px] font-semibold uppercase ${RISK_STYLE[level] ?? ""}`}>
      {level}
    </span>
  );
}

const CERTAINTY_TONE = { confirmed: "emerald", inferred: "sky", uncertain: "amber" } as const;

export function ChangeImpactPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  const analysisId = params.get("analysis") ?? "";
  const open = (id: string) => setParams({ project: projectId, analysis: id });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Change Impact Lab"
        description="Analyse a migration against the latest schema snapshot and the dependency graph before it runs. Nothing is executed."
      />
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="Create a project, add a database connection and take a snapshot first."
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
          <NewAnalysis key={projectId} orgId={orgId} projectId={projectId} onDone={open} />
          {analysisId ? <Result orgId={orgId} projectId={projectId} analysisId={analysisId} /> : null}
          <History orgId={orgId} projectId={projectId} selected={analysisId} onOpen={open} />
        </>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- request

export function migrationOptions(found: RepositoryMigrations[]) {
  return found.flatMap((repo) =>
    repo.chains.flatMap((chain) =>
      // Newest first: the migration under review is usually the last one.
      [...chain.migrations].reverse().map((m) => ({
        value: `${repo.repository_id}\n${m.path}`,
        label: `${repo.repository} · ${m.path}${m.head ? " (head)" : ""}${
          m.operation_count === null ? " — format not analysed" : ""
        }`,
        disabled: m.operation_count === null,
      })),
    ),
  );
}

function NewAnalysis({ orgId, projectId, onDone }: { orgId: string; projectId: string; onDone: (id: string) => void }) {
  const canAnalyse = useCan(orgId, "change.analyze");
  const connections = useConnections(orgId, projectId);
  const migrations = useMigrations(orgId, projectId);
  const analyse = useAnalyse(orgId, projectId);
  const [connectionId, setConnectionId] = useState("");
  const [source, setSource] = useState<"repository" | "sql">("repository");
  const [migration, setMigration] = useState("");
  const [sql, setSql] = useState("");

  if (!canAnalyse) return <p className="text-sm text-slate-400">Your role can read analyses but not run them.</p>;
  if (connections.isPending || migrations.isPending) return <Spinner />;
  if (connections.isError) return <ErrorBanner message={errorMessage(connections.error)} />;
  if (migrations.isError) return <ErrorBanner message={errorMessage(migrations.error)} />;

  const usable = connections.data.items.filter((c) => ENGINES.includes(c.adapter_id));
  if (usable.length === 0) {
    return (
      <EmptyState
        title="No PostgreSQL, MySQL or SQLite connection"
        description="Migration analysis covers these three engines. Add a connection to the project and take a snapshot."
      />
    );
  }
  const options = migrationOptions(migrations.data);
  const selectedConnection = connectionId || usable[0]!.id;
  const selectedMigration = migration || options.find((o) => !o.disabled)?.value || "";
  const problems = migrations.data.flatMap((r) => r.chains.flatMap((c) => c.problems.map((p) => `${r.repository}: ${p}`)));
  const ready = source === "sql" ? sql.trim().length > 0 : selectedMigration.length > 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    const [repositoryId, path] = selectedMigration.split("\n");
    const body: AnalysisRequest =
      source === "sql"
        ? { connection_id: selectedConnection, sql }
        : { connection_id: selectedConnection, repository_id: repositoryId, path };
    analyse.mutate(body, { onSuccess: (a) => onDone(a.id) });
  }

  return (
    <Card className="p-4">
      <form className="space-y-4" onSubmit={submit}>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          Target database
          <select className={selectClass} value={selectedConnection} onChange={(e) => setConnectionId(e.target.value)}>
            {usable.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.adapter_id}, {c.environment})
              </option>
            ))}
          </select>
        </label>
        <fieldset className="flex gap-4 text-sm text-slate-300">
          <legend className="sr-only">Change to analyse</legend>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={source === "repository"} onChange={() => setSource("repository")} />
            Migration from a repository
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={source === "sql"} onChange={() => setSource("sql")} />
            Proposed SQL
          </label>
        </fieldset>
        {source === "sql" ? (
          <div className="space-y-1">
            <Textarea
              aria-label="SQL"
              rows={6}
              className="font-mono"
              placeholder="ALTER TABLE orders DROP COLUMN status;"
              value={sql}
              onChange={(e) => setSql(e.target.value)}
            />
            <p className="text-xs text-slate-500">
              The text is not stored: only its hash and the object names and types read from it.
            </p>
          </div>
        ) : options.length === 0 ? (
          <p className="text-sm text-slate-400">No migrations found. Scan a repository, or analyse proposed SQL.</p>
        ) : (
          <select
            aria-label="Migration"
            className={`${selectClass} w-full`}
            value={selectedMigration}
            onChange={(e) => setMigration(e.target.value)}
          >
            {options.map((o) => (
              <option key={o.value} value={o.value} disabled={o.disabled}>
                {o.label}
              </option>
            ))}
          </select>
        )}
        {migrations.data.some((r) => r.needs_rescan) ? (
          <p className="text-xs text-amber-300">A scan predates migration analysis. Scan that repository again.</p>
        ) : null}
        {problems.length > 0 ? (
          <ul className="text-xs text-amber-300">
            {problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        ) : null}
        {analyse.isError ? <ErrorBanner message={errorMessage(analyse.error)} /> : null}
        <Button type="submit" disabled={!ready || analyse.isPending}>
          {analyse.isPending ? "Analysing…" : "Analyse"}
        </Button>
      </form>
    </Card>
  );
}

// ---------------------------------------------------------------- result

function Result({ orgId, projectId, analysisId }: { orgId: string; projectId: string; analysisId: string }) {
  const analysis = useAnalysis(orgId, projectId, analysisId);
  if (analysis.isPending) return <Spinner />;
  if (analysis.isError) return <ErrorBanner message={errorMessage(analysis.error)} />;
  return <AnalysisView a={analysis.data} />;
}

function AnalysisView({ a }: { a: Analysis }) {
  return (
    <section aria-label="Analysis result" className="space-y-4">
      <Card className="space-y-2 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-100">{a.migration_path ?? "Proposed SQL"}</h2>
          <Risk level={a.risk_level} />
        </div>
        <p className="text-xs text-slate-500">
          {a.engine} {a.server_version ?? ""}
          {a.snapshot_version ? ` · snapshot v${a.snapshot_version}` : " · no snapshot"}
          {a.graph_version ? ` · graph v${a.graph_version}` : ""} · {a.content_sha256.slice(0, 12)}
        </p>
        {a.conclusive ? null : (
          <p className="text-sm text-amber-300">
            Inconclusive: not every check ran completely, so the absence of a finding proves nothing.
          </p>
        )}
        <ul className="space-y-1 text-xs">
          {a.checks.map((c) => (
            <li key={c.name} className="flex gap-2">
              <Badge tone={c.status === "ran" ? "emerald" : "amber"}>{c.status}</Badge>
              <span className="text-slate-300">{c.name.replaceAll("_", " ")}:</span>
              <span className="text-slate-400">{c.reason}</span>
            </li>
          ))}
        </ul>
      </Card>

      <Card className="p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-100">Findings ({a.findings.length})</h3>
        {a.findings.length === 0 ? (
          <p className="text-sm text-slate-400">No findings from the checks that ran.</p>
        ) : (
          <ul className="divide-y divide-slate-800">
            {a.findings.map((f, i) => (
              <FindingRow key={i} f={f} line={f.operation === null ? null : a.operations[f.operation]?.line} />
            ))}
          </ul>
        )}
      </Card>

      {a.impact.length > 0 ? (
        <Card className="space-y-3 p-4">
          <h3 className="text-sm font-semibold text-slate-100">Affected application code</h3>
          {a.impact.map((impact) => (
            <div key={impact.operation}>
              <p className="text-xs text-slate-400">
                {a.operations[impact.operation]?.description} — {impact.total} component(s)
              </p>
              <ul className="mt-1 space-y-1 text-sm">
                {impact.items.map((item) => (
                  <li key={item.node_id} className="flex flex-wrap items-baseline gap-2">
                    <Badge tone={CERTAINTY_TONE[item.certainty]}>{item.certainty}</Badge>
                    <span className="text-slate-100">{item.label}</span>
                    <span className="text-xs text-slate-500">
                      {item.kind.replaceAll("_", " ")}
                      {item.direct ? "" : " (through a call)"}
                    </span>
                    {item.url ? (
                      <a href={item.url} target="_blank" rel="noreferrer" className="font-mono text-xs text-sky-400 hover:underline">
                        {item.path}:{item.line}
                      </a>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </Card>
      ) : null}

      <Card className="overflow-x-auto p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-100">Operations</h3>
        <table className="w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr>
              <th className="py-1 pr-3 font-medium">Line</th>
              <th className="pr-3 font-medium">Operation</th>
              <th className="pr-3 font-medium">Against snapshot</th>
              <th className="pr-3 font-medium">Lock</th>
              <th className="font-medium">Work</th>
            </tr>
          </thead>
          <tbody className="text-slate-300">
            {a.operations.map((o) => (
              <tr key={o.index} className="border-t border-slate-800 align-top">
                <td className="py-1 pr-3 text-slate-500">{o.line}</td>
                <td className="pr-3 font-mono">{o.description}</td>
                <td className="pr-3" title={o.status_detail ?? undefined}>
                  {o.status.replaceAll("_", " ")}
                </td>
                <td className="pr-3">{o.behaviour?.lock ?? "—"}</td>
                <td>
                  {o.behaviour ? o.behaviour.work.replaceAll("_", " ") : "—"}
                  {o.behaviour?.algorithm ? ` (${o.behaviour.algorithm})` : ""}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      <details className="text-xs text-slate-500">
        <summary className="cursor-pointer">Limitations of this analysis</summary>
        <ul className="mt-1 list-disc pl-5">
          {a.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </details>
    </section>
  );
}

function FindingRow({ f, line }: { f: Finding; line: number | null | undefined }) {
  return (
    <li className="space-y-1 py-2">
      <div className="flex flex-wrap items-center gap-2">
        <Risk level={f.severity} />
        <span className="text-sm font-medium text-slate-100">{f.title}</span>
        <span className="text-xs text-slate-500">
          {line ? `line ${line} · ` : ""}
          {f.confidence} confidence
        </span>
      </div>
      <p className="text-sm text-slate-400">{f.detail}</p>
      {f.recommendation ? <p className="text-sm text-slate-300">→ {f.recommendation}</p> : null}
      {f.evidence.length > 0 ? (
        <ul className="font-mono text-[11px] text-slate-500">
          {f.evidence.map((e) => (
            <li key={e}>{e}</li>
          ))}
        </ul>
      ) : null}
    </li>
  );
}

// ---------------------------------------------------------------- history

function History({
  orgId,
  projectId,
  selected,
  onOpen,
}: {
  orgId: string;
  projectId: string;
  selected: string;
  onOpen: (id: string) => void;
}) {
  const analyses = useAnalyses(orgId, projectId);
  if (analyses.isPending) return <Spinner />;
  if (analyses.isError) return <ErrorBanner message={errorMessage(analyses.error)} />;
  if (analyses.data.items.length === 0) return <p className="text-sm text-slate-500">No analyses yet.</p>;
  return (
    <Card className="p-4">
      <h3 className="mb-2 text-sm font-semibold text-slate-100">Recent analyses</h3>
      <ul className="space-y-1 text-sm">
        {analyses.data.items.map((a) => (
          <li key={a.id} className="flex flex-wrap items-center gap-2">
            <Risk level={a.risk_level} />
            <button
              type="button"
              aria-current={a.id === selected}
              className="text-left text-sky-400 hover:underline aria-[current=true]:text-slate-100"
              onClick={() => onOpen(a.id)}
            >
              {a.migration_path ?? `Proposed SQL ${a.content_sha256.slice(0, 8)}`}
            </button>
            <span className="text-xs text-slate-500">{new Date(a.created_at).toLocaleString()}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}
