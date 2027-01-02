import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, Input, PageHeader, Spinner, Textarea } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import { isActive } from "../schemas/hooks";
import {
  useComparison,
  useContractActions,
  useContracts,
  useRun,
  useRunJob,
  useRuns,
  useStartRun,
  type Contract,
  type Run,
  type VersionIn,
} from "./hooks";
import { buildRule, INPUTS, RULE_LABELS, type Fields, type RuleType } from "./rules";

// Adapters that execute data contracts.
const ENGINES = [
  "postgresql",
  "mysql",
  "mariadb",
  "cockroachdb",
  "yugabytedb",
  "timescaledb",
  "tidb",
  "trino",
  "sqlite",
  "mongodb",
  "duckdb",
  "clickhouse",
];
const SEVERITIES = ["critical", "high", "medium", "low"] as const;
type Severity = (typeof SEVERITIES)[number];

const TONE: Record<string, string> = {
  pass: "border-emerald-500/40 text-emerald-300",
  passed: "border-emerald-500/40 text-emerald-300",
  measured: "border-sky-500/40 text-sky-300",
  warning: "border-amber-500/60 text-amber-300",
  inconclusive: "border-amber-500 border-dashed text-amber-200",
  error: "border-amber-500 border-dashed text-amber-200",
  block: "border-rose-500 bg-rose-500/20 text-rose-200",
  violated: "border-rose-500/60 text-rose-300",
};

function Tag({ value }: { value: string }) {
  return (
    <span className={`inline-flex rounded border px-1.5 py-0.5 text-[11px] font-semibold uppercase ${TONE[value] ?? "border-slate-700 text-slate-400"}`}>
      {value.replaceAll("_", " ")}
    </span>
  );
}

export function ContractsPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  const runId = params.get("run") ?? "";

  return (
    <div className="space-y-6">
      <PageHeader
        title="Data Contracts"
        description="Rules the data must satisfy, checked with read-only queries. Run them before and after a change and compare."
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
          <Definitions key={`d-${projectId}`} orgId={orgId} projectId={projectId} />
          <Runs
            key={`r-${projectId}`}
            orgId={orgId}
            projectId={projectId}
            selected={runId}
            onOpen={(id) => setParams({ project: projectId, run: id })}
          />
        </>
      )}
    </div>
  );
}

function Definitions({ orgId, projectId }: { orgId: string; projectId: string }) {
  const canWrite = useCan(orgId, "contract.write");
  const contracts = useContracts(orgId, projectId);
  const actions = useContractActions(orgId, projectId);
  const [editing, setEditing] = useState<string | null>(null);

  if (contracts.isPending) return <Spinner />;
  if (contracts.isError) return <ErrorBanner message={errorMessage(contracts.error)} />;
  return (
    <Card className="space-y-3 p-4">
      <h2 className="text-sm font-semibold text-slate-100">Contracts ({contracts.data.length})</h2>
      {contracts.data.length === 0 ? <p className="text-sm text-slate-500">No contracts yet.</p> : null}
      <ul className="divide-y divide-slate-800">
        {contracts.data.map((c) => (
          <li key={c.id} className="space-y-2 py-2 text-sm">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium text-slate-100">{c.name}</span>
              <span className="font-mono text-xs text-slate-400">{c.table}</span>
              <Badge>{c.current.severity}</Badge>
              <span className="text-xs text-slate-500">
                {RULE_LABELS[c.current.rule.type as RuleType]} · v{c.current.version}
              </span>
              {canWrite ? (
                <span className="ml-auto flex gap-2">
                  <Button variant="secondary" onClick={() => setEditing(editing === c.id ? null : c.id)}>
                    Revise
                  </Button>
                  <Button variant="secondary" onClick={() => actions.archive.mutate(c.id)}>
                    Archive
                  </Button>
                </span>
              ) : null}
            </div>
            {editing === c.id ? (
              <Revise
                contract={c}
                error={actions.revise.error}
                onSave={(body) =>
                  actions.revise.mutate({ id: c.id, body }, { onSuccess: () => setEditing(null) })
                }
              />
            ) : null}
          </li>
        ))}
      </ul>
      {actions.archive.isError ? <ErrorBanner message={errorMessage(actions.archive.error)} /> : null}
      {canWrite ? <NewContract orgId={orgId} projectId={projectId} /> : null}
    </Card>
  );
}

function Revise({ contract, error, onSave }: { contract: Contract; error: unknown; onSave: (body: VersionIn) => void }) {
  const [rule, setRule] = useState(JSON.stringify(contract.current.rule, null, 2));
  const [severity, setSeverity] = useState<Severity>(contract.current.severity);
  const [invalid, setInvalid] = useState(false);

  function submit(event: FormEvent) {
    event.preventDefault();
    try {
      const parsed = JSON.parse(rule) as VersionIn["rule"];
      setInvalid(false);
      onSave({ rule: parsed, severity, description: contract.current.description });
    } catch {
      setInvalid(true);
    }
  }

  return (
    <form className="space-y-2" onSubmit={submit}>
      <Textarea aria-label={`Rule of ${contract.name}`} rows={8} className="font-mono" value={rule} onChange={(e) => setRule(e.target.value)} />
      <select aria-label="New severity" className={selectClass} value={severity} onChange={(e) => setSeverity(e.target.value as Severity)}>
        {SEVERITIES.map((s) => (
          <option key={s}>{s}</option>
        ))}
      </select>
      {invalid ? <ErrorBanner message="The rule is not valid JSON." /> : null}
      {error ? <ErrorBanner message={errorMessage(error)} /> : null}
      <Button type="submit">Save as version {contract.current.version + 1}</Button>
    </form>
  );
}

function NewContract({ orgId, projectId }: { orgId: string; projectId: string }) {
  const { create } = useContractActions(orgId, projectId);
  const [name, setName] = useState("");
  const [table, setTable] = useState("");
  const [type, setType] = useState<RuleType>("not_null");
  const [severity, setSeverity] = useState<Severity>("high");
  const [fields, setFields] = useState<Fields>({});

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate(
      { name, table, severity, description: "", rule: buildRule(type, fields) },
      {
        onSuccess: () => {
          setName("");
          setFields({});
        },
      },
    );
  }

  return (
    <form className="space-y-2 border-t border-slate-800 pt-3" onSubmit={submit}>
      <h3 className="text-xs font-semibold text-slate-400">New contract</h3>
      <div className="flex flex-wrap gap-2">
        <Input aria-label="Name" placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} required />
        <Input aria-label="Table" placeholder="table or schema.table" value={table} onChange={(e) => setTable(e.target.value)} required />
        <select aria-label="Rule type" className={selectClass} value={type} onChange={(e) => setType(e.target.value as RuleType)}>
          {Object.entries(RULE_LABELS).map(([k, label]) => (
            <option key={k} value={k}>
              {label}
            </option>
          ))}
        </select>
        <select aria-label="Severity" className={selectClass} value={severity} onChange={(e) => setSeverity(e.target.value as Severity)}>
          {SEVERITIES.map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
      </div>
      <div className="flex flex-wrap gap-2">
        {INPUTS[type].map(([field, label]) => (
          <Input
            key={`${type}-${field}`}
            aria-label={label}
            placeholder={label}
            value={fields[field] ?? ""}
            onChange={(e) => setFields((f) => ({ ...f, [field]: e.target.value }))}
          />
        ))}
      </div>
      {create.isError ? <ErrorBanner message={errorMessage(create.error)} /> : null}
      <Button type="submit" disabled={create.isPending}>
        Add contract
      </Button>
    </form>
  );
}

function Runs({ orgId, projectId, selected, onOpen }: { orgId: string; projectId: string; selected: string; onOpen: (id: string) => void }) {
  const canRun = useCan(orgId, "contract.run");
  const connections = useConnections(orgId, projectId);
  const runs = useRuns(orgId, projectId);
  const start = useStartRun(orgId, projectId);
  const job = useRunJob(orgId, projectId, start.data?.id);
  const [connectionId, setConnectionId] = useState("");
  const [label, setLabel] = useState("");
  const [base, setBase] = useState("");

  if (connections.isPending || runs.isPending) return <Spinner />;
  if (connections.isError) return <ErrorBanner message={errorMessage(connections.error)} />;
  if (runs.isError) return <ErrorBanner message={errorMessage(runs.error)} />;
  const usable = connections.data.items.filter((c) => ENGINES.includes(c.adapter_id));
  const chosen = connectionId || usable[0]?.id || "";
  const running = start.isPending || isActive(job.data);

  return (
    <>
      <Card className="space-y-3 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Runs</h2>
        {!canRun ? (
          <p className="text-sm text-slate-400">Your role can read results but not run contracts.</p>
        ) : usable.length === 0 ? (
          <p className="text-sm text-slate-400">Contracts run on PostgreSQL, MySQL and SQLite connections. Add one first.</p>
        ) : (
          <form
            className="flex flex-wrap items-center gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              start.mutate({ connection_id: chosen, label, contract_ids: [], samples: true });
            }}
          >
            <select aria-label="Connection" className={selectClass} value={chosen} onChange={(e) => setConnectionId(e.target.value)}>
              {usable.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({c.adapter_id}, {c.environment})
                </option>
              ))}
            </select>
            <Input aria-label="Label" placeholder="Label, e.g. before migration" value={label} onChange={(e) => setLabel(e.target.value)} />
            <Button type="submit" disabled={running}>
              {running ? "Running…" : "Run all contracts"}
            </Button>
          </form>
        )}
        {start.isError ? <ErrorBanner message={errorMessage(start.error)} /> : null}
        {job.data?.status === "failed" ? (
          <ErrorBanner message={`The run failed: ${String(job.data.error?.message ?? "unknown error")}`} />
        ) : null}
        <ul className="space-y-1 text-sm">
          {runs.data.items.map((r) => (
            <li key={r.id} className="flex flex-wrap items-center gap-2">
              <Tag value={r.verdict} />
              <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(r.id)}>
                {r.label || "Unlabelled run"}
              </button>
              <span className="text-xs text-slate-500">
                {r.engine} {r.server_version} · {new Date(r.created_at).toLocaleString()}
              </span>
            </li>
          ))}
        </ul>
      </Card>
      {selected ? (
        <>
          <RunView orgId={orgId} projectId={projectId} runId={selected} />
          {runs.data.items.length > 1 ? (
            <Card className="space-y-2 p-4">
              <label className="flex items-center gap-2 text-sm text-slate-300">
                Compare with an earlier run
                <select className={selectClass} value={base} onChange={(e) => setBase(e.target.value)}>
                  <option value="">choose…</option>
                  {runs.data.items
                    .filter((r) => r.id !== selected)
                    .map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.label || "Unlabelled run"} ({new Date(r.created_at).toLocaleString()})
                      </option>
                    ))}
                </select>
              </label>
              <Compare orgId={orgId} projectId={projectId} base={base} head={selected} />
            </Card>
          ) : null}
        </>
      ) : null}
    </>
  );
}

function RunView({ orgId, projectId, runId }: { orgId: string; projectId: string; runId: string }) {
  const run = useRun(orgId, projectId, runId);
  if (run.isPending) return <Spinner />;
  if (run.isError) return <ErrorBanner message={errorMessage(run.error)} />;
  const r: Run = run.data;
  return (
    <section aria-label="Run result">
      <Card className="space-y-2 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-100">{r.label || "Unlabelled run"}</h2>
          <Tag value={r.verdict} />
          <a
            className="ml-auto text-xs text-sky-400 hover:underline"
            href={`/api/v1/organizations/${orgId}/projects/${projectId}/contract-runs/${r.id}/report`}
            download={`contract-run-${r.id}.md`}
          >
            Download evidence report
          </a>
        </div>
        <ul className="divide-y divide-slate-800">
          {r.results.map((x) => (
            <li key={x.contract_id} className="space-y-1 py-2 text-sm">
              <p className="flex flex-wrap items-center gap-2">
                <Tag value={x.outcome} />
                <span className="text-slate-100">{x.name}</span>
                <span className="text-xs text-slate-500">
                  {x.table} · v{x.version} · {x.severity}
                </span>
              </p>
              <p className="text-xs text-slate-400">
                {x.error ??
                  (x.outcome === "measured"
                    ? `Value ${x.value ?? "none"} over ${x.total} row(s)`
                    : `${x.violations} violation(s) in ${x.total} row(s)`)}
                {x.total === 0 ? " — no rows were in scope, so nothing was actually tested." : ""}
              </p>
              {x.samples.length > 0 ? (
                <ul className="font-mono text-[11px] text-slate-500">
                  {x.samples.map((s, i) => (
                    <li key={i}>{JSON.stringify(s)}</li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      </Card>
    </section>
  );
}

function Compare({ orgId, projectId, base, head }: { orgId: string; projectId: string; base: string; head: string }) {
  const comparison = useComparison(orgId, projectId, base, head);
  if (!base) return null;
  if (comparison.isPending) return <Spinner />;
  if (comparison.isError) return <ErrorBanner message={errorMessage(comparison.error)} />;
  return (
    <ul aria-label="Comparison" className="space-y-1 text-sm">
      {comparison.data.items.map((i) => (
        <li key={i.contract_id} className="flex flex-wrap items-center gap-2">
          <Tag value={i.change} />
          <span className="text-slate-100">{i.name}</span>
          <span className="text-xs text-slate-500">
            {i.base?.violations ?? i.base?.value ?? "—"} → {i.head?.violations ?? i.head?.value ?? "—"}
            {i.note ? ` · ${i.note}` : ""}
          </span>
        </li>
      ))}
    </ul>
  );
}
