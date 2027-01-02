import { useState, type FormEvent } from "react";
import { Button, Card, ErrorBanner, Input, Spinner, Textarea } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan } from "../organizations/hooks";
import { selectClass } from "../schemas/components";
import { isActive } from "../schemas/hooks";
import { isUsable, ProjectPage, Recent, Tag, type ProjectViewProps } from "./ExperimentsPage";
import {
  useExperimentJob,
  useRehearsal,
  useRehearsals,
  useStartRehearsal,
  type Rehearsal,
  type RehearsalRequest,
} from "./hooks";

export function RehearsalPage() {
  return (
    <ProjectPage
      title="Failure Rehearsal"
      description="Interrupt a change or block it with a lock, on disposable copies, and check that your recovery works."
      param="rehearsal"
    >
      {(props) => <Rehearsals {...props} />}
    </ProjectPage>
  );
}

function Rehearsals({ orgId, projectId, selected, onOpen }: ProjectViewProps) {
  const canRun = useCan(orgId, "experiment.run");
  const connections = useConnections(orgId, projectId);
  const rehearsals = useRehearsals(orgId, projectId);

  if (connections.isPending || rehearsals.isPending) return <Spinner />;
  if (connections.isError) return <ErrorBanner message={errorMessage(connections.error)} />;
  if (rehearsals.isError) return <ErrorBanner message={errorMessage(rehearsals.error)} />;
  const usable = connections.data.items.filter(isUsable);

  return (
    <>
      {!canRun ? (
        <p className="text-sm text-slate-400">Your role can read rehearsals but not run them.</p>
      ) : usable.length === 0 ? (
        <p className="text-sm text-slate-400">
          Rehearsals need a PostgreSQL, MySQL, MariaDB or SQLite connection marked development or test.
        </p>
      ) : (
        <NewRehearsal orgId={orgId} projectId={projectId} connections={usable} />
      )}
      <Recent title="Recent rehearsals" items={rehearsals.data.items} onOpen={onOpen} />
      {selected ? <Result orgId={orgId} projectId={projectId} id={selected} /> : null}
    </>
  );
}

function NewRehearsal({ orgId, projectId, connections }: { orgId: string; projectId: string; connections: { id: string; name: string; adapter_id: string; environment: string }[] }) {
  const start = useStartRehearsal(orgId, projectId);
  const job = useExperimentJob(orgId, projectId, start.data?.id);
  const [connectionId, setConnectionId] = useState("");
  const [label, setLabel] = useState("");
  const [change, setChange] = useState("");
  const [failure, setFailure] = useState<RehearsalRequest["failure"]>("interruption");
  const [after, setAfter] = useState("1");
  const [lockTable, setLockTable] = useState("");
  const [transactional, setTransactional] = useState(true);
  const [recovery, setRecovery] = useState<NonNullable<RehearsalRequest["recovery"]>>("rerun");
  const [recoverySql, setRecoverySql] = useState("");
  const [authorized, setAuthorized] = useState(false);
  const chosen = connectionId || connections[0]?.id || "";
  const running = start.isPending || isActive(job.data);

  function submit(event: FormEvent) {
    event.preventDefault();
    start.mutate({
      connection_id: chosen,
      label,
      change,
      failure,
      after_statement: Number(after) || 1,
      lock_table: failure === "lock_timeout" && lockTable ? lockTable : null,
      transactional,
      recovery,
      recovery_sql: recovery === "sql" ? recoverySql : null,
      authorized,
    });
  }

  return (
    <Card className="p-4">
      <form className="space-y-2" onSubmit={submit}>
        <h2 className="text-sm font-semibold text-slate-100">New rehearsal</h2>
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
        <Textarea aria-label="Change (SQL)" placeholder="The change to rehearse" rows={4} className="font-mono" value={change} onChange={(e) => setChange(e.target.value)} required />
        <div className="flex flex-wrap items-center gap-3 text-sm text-slate-300">
          <select aria-label="Failure" className={selectClass} value={failure} onChange={(e) => setFailure(e.target.value as RehearsalRequest["failure"])}>
            <option value="interruption">Connection lost part-way</option>
            <option value="lock_timeout">Another session holds a lock</option>
          </select>
          {failure === "interruption" ? (
            <label className="flex items-center gap-2">
              after statement
              <Input type="number" min={1} max={20} className="w-20" value={after} onChange={(e) => setAfter(e.target.value)} />
            </label>
          ) : (
            <Input aria-label="Locked table" placeholder="Locked table, e.g. public.orders" value={lockTable} onChange={(e) => setLockTable(e.target.value)} />
          )}
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={transactional} onChange={(e) => setTransactional(e.target.checked)} />
            One transaction
          </label>
          <select aria-label="Recovery" className={selectClass} value={recovery} onChange={(e) => setRecovery(e.target.value as NonNullable<RehearsalRequest["recovery"]>)}>
            <option value="rerun">Recover by running the change again</option>
            <option value="sql">Recover with my statements</option>
            <option value="none">No recovery</option>
          </select>
        </div>
        {recovery === "sql" ? (
          <Textarea aria-label="Recovery statements" rows={3} className="font-mono" value={recoverySql} onChange={(e) => setRecoverySql(e.target.value)} required />
        ) : null}
        <label className="flex items-start gap-2 text-sm text-slate-300">
          <input type="checkbox" className="mt-1" checked={authorized} onChange={(e) => setAuthorized(e.target.checked)} />
          I authorise disposable copies of this database: the failure is injected into a copy, and the copies are then deleted.
        </label>
        {start.isError ? <ErrorBanner message={errorMessage(start.error)} /> : null}
        <Button type="submit" disabled={!authorized || running}>
          {running ? (job.data?.progress_message ?? "Running…") : "Run rehearsal"}
        </Button>
      </form>
    </Card>
  );
}

const PHASES = { uninterrupted: "Without a failure", failure: "With the failure", recovery: "After recovery" };

function Result({ orgId, projectId, id }: { orgId: string; projectId: string; id: string }) {
  const rehearsal = useRehearsal(orgId, projectId, id);
  if (rehearsal.isPending) return <Spinner />;
  if (rehearsal.isError) return <ErrorBanner message={errorMessage(rehearsal.error)} />;
  const item: Rehearsal = rehearsal.data;
  const r = item.result;
  return (
    <section aria-label="Rehearsal result">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-100">{item.label || "Unlabelled"}</h2>
          <Tag value={r ? r.outcome : item.status} />
          <a
            className="ml-auto text-xs text-sky-400 hover:underline"
            href={`/api/v1/organizations/${orgId}/projects/${projectId}/rehearsals/${item.id}/report`}
            download={`rehearsal-${item.id}.md`}
          >
            Download report
          </a>
        </div>
        {item.error ? <ErrorBanner message={item.error} /> : null}
        <pre className="overflow-x-auto rounded bg-slate-950 p-2 text-xs text-slate-300">{item.spec.change}</pre>
        {r ? (
          <>
            <p className="text-xs text-slate-500">
              {r.engine} {r.version} · {r.isolation} · {r.cleaned ? "copies deleted" : "A COPY WAS NOT DELETED"}
            </p>
            {r.broken_contracts?.length ? (
              <p className="text-sm text-rose-300">Data contracts broken: {r.broken_contracts.join(", ")}</p>
            ) : null}
            {r.phases.map((phase) => (
              <div key={phase.name} className="space-y-1 text-xs">
                <h3 className="flex items-center gap-2 font-semibold text-slate-200">
                  {PHASES[phase.name]}
                  {phase.state ? <Tag value={phase.state} /> : null}
                </h3>
                <ul className="text-slate-400">
                  {phase.steps.map((s, i) => (
                    <li key={i} className={s.error ? "text-rose-300" : undefined}>
                      {s.statement} — {s.error ?? "ran"}
                    </li>
                  ))}
                  {(phase.differences ?? []).map((d) => (
                    <li key={d} className="text-amber-300">
                      {d}
                    </li>
                  ))}
                  {(phase.contracts ?? []).map((c) => (
                    <li key={c.name}>
                      Contract {c.name}: {c.outcome}
                    </li>
                  ))}
                </ul>
              </div>
            ))}
            <ul className="text-xs text-slate-500">
              {(r.notes ?? []).map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          </>
        ) : null}
      </Card>
    </section>
  );
}
