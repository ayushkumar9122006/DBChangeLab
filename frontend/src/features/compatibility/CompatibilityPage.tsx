import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { Button, Card, EmptyState, ErrorBanner, PageHeader, Spinner, Textarea } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { migrationOptions } from "../changes/ChangeImpactPage";
import { useMigrations } from "../changes/hooks";
import { useConnections } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import {
  useApplications,
  useCreateReport,
  useReport,
  useReports,
  type Report,
  type ReportRequest,
  type Status,
} from "./hooks";

const ENGINES = ["postgresql", "mysql", "mariadb", "sqlite"];

// A cell is never labelled "compatible": static analysis can only fail to find a problem.
const STATUS: Record<Status, [string, string]> = {
  breaks: ["Breaks", "border-rose-500 bg-rose-500/20 text-rose-200"],
  risk: ["At risk", "border-amber-500/60 text-amber-300"],
  unknown: ["Unknown", "border-amber-500 border-dashed text-amber-200"],
  no_issue_found: ["No issue found", "border-emerald-500/40 text-emerald-300"],
  not_evaluated: ["Not evaluated", "border-slate-700 text-slate-400"],
};

function StatusBadge({ status }: { status: Status }) {
  const [label, style] = STATUS[status];
  return <span className={`inline-flex rounded border px-1.5 py-0.5 text-[11px] font-semibold ${style}`}>{label}</span>;
}

const SCHEMA_LABEL = { old: "Current schema", transitional: "Expanded (proposed)", new: "After migration" } as const;
const SCHEMAS = ["old", "transitional", "new"] as const;

export function CompatibilityPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  const reportId = params.get("report") ?? "";
  const open = (id: string) => setParams({ project: projectId, report: id });

  return (
    <div className="space-y-6">
      <PageHeader
        title="Compatibility Simulator"
        description="Which application version works with which schema version, and in what order can they be rolled out? Static analysis; nothing is executed."
      />
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="Create a project, take a schema snapshot and scan a repository first."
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
          <NewReport key={projectId} orgId={orgId} projectId={projectId} onDone={open} />
          {reportId ? <Result orgId={orgId} projectId={projectId} reportId={reportId} /> : null}
          <History orgId={orgId} projectId={projectId} onOpen={open} />
        </>
      )}
    </div>
  );
}

function NewReport({ orgId, projectId, onDone }: { orgId: string; projectId: string; onDone: (id: string) => void }) {
  const canAnalyse = useCan(orgId, "change.analyze");
  const connections = useConnections(orgId, projectId);
  const migrations = useMigrations(orgId, projectId);
  const applications = useApplications(orgId, projectId);
  const create = useCreateReport(orgId, projectId);
  const [connectionId, setConnectionId] = useState("");
  const [source, setSource] = useState<"repository" | "sql">("sql");
  const [migration, setMigration] = useState("");
  const [sql, setSql] = useState("");
  const [versions, setVersions] = useState<Record<string, { old?: string; new?: string }>>({});

  if (!canAnalyse) return <p className="text-sm text-slate-400">Your role can read reports but not create them.</p>;
  if (connections.isPending || migrations.isPending || applications.isPending) return <Spinner />;
  const failed = connections.error ?? migrations.error ?? applications.error;
  if (failed || !connections.data || !migrations.data || !applications.data) {
    return <ErrorBanner message={errorMessage(failed)} />;
  }

  const usable = connections.data.items.filter((c) => ENGINES.includes(c.adapter_id));
  const scanned = applications.data.filter((a) => a.scans.length > 0);
  if (usable.length === 0 || scanned.length === 0) {
    return (
      <EmptyState
        title={usable.length === 0 ? "No PostgreSQL, MySQL or SQLite connection" : "No scanned repository"}
        description="A compatibility report needs a schema snapshot of a relational connection and at least one source scan."
      />
    );
  }
  const options = migrationOptions(migrations.data);
  const selectedConnection = connectionId || usable[0]!.id;
  const selectedMigration = migration || options.find((o) => !o.disabled)?.value || "";
  const ready = source === "sql" ? sql.trim().length > 0 : selectedMigration.length > 0;

  function submit(event: FormEvent) {
    event.preventDefault();
    const [repositoryId, path] = selectedMigration.split("\n");
    const body: ReportRequest = {
      connection_id: selectedConnection,
      applications: scanned.map(({ repository, scans }) => ({
        repository_id: repository.id,
        old_scan_id: versions[repository.id]?.old || scans[0]!.id,
        new_scan_id: versions[repository.id]?.new || null,
      })),
      ...(source === "sql" ? { sql } : { repository_id: repositoryId, path }),
    };
    create.mutate(body, { onSuccess: (r) => onDone(r.id) });
  }

  const choose = (id: string, which: "old" | "new", value: string) =>
    setVersions((v) => ({ ...v, [id]: { ...v[id], [which]: value } }));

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

        <fieldset className="space-y-2 text-sm text-slate-300">
          <legend className="mb-1 text-xs text-slate-500">Application versions (source scans)</legend>
          {scanned.map(({ repository, scans }) => (
            <div key={repository.id} className="flex flex-wrap items-center gap-2">
              <span className="font-mono text-xs">{repository.full_name}</span>
              {(["old", "new"] as const).map((which) => (
                <label key={which} className="flex items-center gap-1.5">
                  {which === "old" ? "Running" : "New"}
                  <select
                    aria-label={`${which === "old" ? "Running" : "New"} version of ${repository.full_name}`}
                    className={selectClass}
                    value={versions[repository.id]?.[which] ?? (which === "old" ? scans[0]!.id : "")}
                    onChange={(e) => choose(repository.id, which, e.target.value)}
                  >
                    {which === "new" ? <option value="">not provided</option> : null}
                    {scans.map((s) => (
                      <option key={s.id} value={s.id}>
                        {s.ref} @ {s.commit_sha.slice(0, 7)} ({new Date(s.created_at).toLocaleString()})
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          ))}
          <p className="text-xs text-slate-500">
            To compare a release branch, scan it in Source Analysis, then choose that scan as the new version.
          </p>
        </fieldset>

        <fieldset className="flex gap-4 text-sm text-slate-300">
          <legend className="sr-only">Change</legend>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={source === "sql"} onChange={() => setSource("sql")} />
            Proposed SQL
          </label>
          <label className="flex items-center gap-1.5">
            <input type="radio" checked={source === "repository"} onChange={() => setSource("repository")} />
            Migration from a repository
          </label>
        </fieldset>
        {source === "sql" ? (
          <Textarea
            aria-label="SQL"
            rows={5}
            className="font-mono"
            placeholder="ALTER TABLE orders RENAME COLUMN status TO state;"
            value={sql}
            onChange={(e) => setSql(e.target.value)}
          />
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
        {create.isError ? <ErrorBanner message={errorMessage(create.error)} /> : null}
        <Button type="submit" disabled={!ready || create.isPending}>
          {create.isPending ? "Comparing…" : "Compare versions"}
        </Button>
      </form>
    </Card>
  );
}

function Result({ orgId, projectId, reportId }: { orgId: string; projectId: string; reportId: string }) {
  const report = useReport(orgId, projectId, reportId);
  if (report.isPending) return <Spinner />;
  if (report.isError) return <ErrorBanner message={errorMessage(report.error)} />;
  return <ReportView r={report.data} />;
}

function ReportView({ r }: { r: Report }) {
  const recommended = r.scenarios.find((s) => s.code === r.recommended);
  return (
    <section aria-label="Compatibility report" className="space-y-4">
      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">
          {recommended ? `Recommended: ${recommended.title}` : "No rollout order is free of findings"}
        </h2>
        <p className="text-xs text-slate-500">
          {r.engine} · snapshot v{r.snapshot_version} · {r.migration_path ?? "proposed SQL"}
        </p>
        {r.applications.some((a) => a.unresolved_models > 0) ? (
          <p className="text-xs text-amber-300">
            Not checked:{" "}
            {r.applications
              .filter((a) => a.unresolved_models > 0)
              .map((a) => `${a.unresolved_models} use(s) in ${a.service} whose table is not known from the code`)
              .join("; ")}
            .
          </p>
        ) : null}
        {r.problems.length > 0 ? (
          <ul className="text-sm text-amber-300">
            {r.problems.map((p) => (
              <li key={p}>{p}</li>
            ))}
          </ul>
        ) : null}
      </Card>

      <Card className="overflow-x-auto p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-100">Compatibility matrix</h3>
        <table className="w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr>
              <th className="py-1 pr-3 font-medium">Application</th>
              {SCHEMAS.map((s) => (
                <th key={s} className="pr-3 font-medium">
                  {SCHEMA_LABEL[s]}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {r.matrix.map((row) => (
              <tr key={`${row.service}:${row.app_version}`} className="border-t border-slate-800">
                <th className="py-1.5 pr-3 font-normal text-slate-300">
                  {row.service} · {row.app_version === "old" ? "running" : "new"}
                </th>
                {SCHEMAS.map((s) => (
                  <td key={s} className="pr-3">
                    <StatusBadge status={row.cells[s]!.status} />
                    {row.cells[s]!.issues > 0 ? (
                      <span className="ml-1 text-slate-500">{row.cells[s]!.issues}</span>
                    ) : null}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </Card>

      <Card className="space-y-3 p-4">
        <h3 className="text-sm font-semibold text-slate-100">Rollout scenarios</h3>
        {r.scenarios.map((s) => (
          <div key={s.code}>
            <p className="flex items-center gap-2 text-sm text-slate-100">
              <StatusBadge status={s.verdict} /> {s.title}
            </p>
            <ol className="mt-1 space-y-0.5 pl-4 text-xs text-slate-400">
              {s.steps.map((step, i) => (
                <li key={i} className="flex items-center gap-2">
                  <StatusBadge status={step.status} />
                  {step.app_version === "old" ? "running" : "new"} application,{" "}
                  {SCHEMA_LABEL[step.schema_version].toLowerCase()} — {step.label}
                </li>
              ))}
            </ol>
            {s.background_jobs_at_risk.length > 0 ? (
              <p className="mt-1 text-xs text-amber-300">
                Background workers on the running version are affected: {s.background_jobs_at_risk.join(", ")}
              </p>
            ) : null}
          </div>
        ))}
      </Card>

      {r.sequence.length > 0 ? (
        <Card className="p-4">
          <h3 className="mb-2 text-sm font-semibold text-slate-100">Expand-and-contract sequence</h3>
          <ol className="list-decimal pl-5 text-sm text-slate-300">
            {r.sequence.map((step, i) => (
              <li key={i}>{step}</li>
            ))}
          </ol>
          <p className="mt-2 text-xs text-slate-500">
            A proposal from the operations in the migration. Deploy the new application between the expand and
            contract steps. No SQL is generated or run.
          </p>
        </Card>
      ) : null}

      <Card className="p-4">
        <h3 className="mb-2 text-sm font-semibold text-slate-100">Failure scenarios ({r.issue_count})</h3>
        <ul className="divide-y divide-slate-800">
          {r.issues.map((issue, i) => (
            <li key={i} className="space-y-0.5 py-2 text-sm">
              <p className="flex flex-wrap items-center gap-2">
                <StatusBadge status={issue.severity} />
                <span className="text-slate-200">{issue.message}</span>
              </p>
              <p className="text-xs text-slate-500">
                {issue.app_version === "old" ? "running" : "new"} {issue.component ?? "code"} on{" "}
                {SCHEMA_LABEL[issue.schema_version].toLowerCase()} ·{" "}
                {issue.url ? (
                  <a href={issue.url} target="_blank" rel="noreferrer" className="font-mono text-sky-400 hover:underline">
                    {issue.path}:{issue.line}
                  </a>
                ) : (
                  `${issue.path}:${issue.line}`
                )}{" "}
                · {issue.certainty}
              </p>
            </li>
          ))}
        </ul>
      </Card>

      {r.existing_mismatches.length > 0 ? (
        <Card className="p-4">
          <h3 className="mb-1 text-sm font-semibold text-slate-100">Code and database already disagree</h3>
          <p className="mb-1 text-xs text-slate-500">Not caused by this change.</p>
          <ul className="text-xs text-slate-400">
            {r.existing_mismatches.map((m) => (
              <li key={m}>{m}</li>
            ))}
          </ul>
        </Card>
      ) : null}

      <details className="text-xs text-slate-500">
        <summary className="cursor-pointer">Limitations of this report</summary>
        <ul className="mt-1 list-disc pl-5">
          {r.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
      </details>
    </section>
  );
}

function History({ orgId, projectId, onOpen }: { orgId: string; projectId: string; onOpen: (id: string) => void }) {
  const reports = useReports(orgId, projectId);
  if (reports.isPending) return <Spinner />;
  if (reports.isError) return <ErrorBanner message={errorMessage(reports.error)} />;
  if (reports.data.items.length === 0) return <p className="text-sm text-slate-500">No compatibility reports yet.</p>;
  return (
    <Card className="p-4">
      <h3 className="mb-2 text-sm font-semibold text-slate-100">Recent reports</h3>
      <ul className="space-y-1 text-sm">
        {reports.data.items.map((r) => (
          <li key={r.id} className="flex flex-wrap items-center gap-2">
            <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(r.id)}>
              {r.migration_path ?? `Proposed SQL ${r.content_sha256.slice(0, 8)}`}
            </button>
            <span className="text-xs text-slate-500">
              {r.issue_count} finding(s) · {new Date(r.created_at).toLocaleString()}
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}
