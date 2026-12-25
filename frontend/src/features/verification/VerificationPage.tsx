import { useState, type FormEvent } from "react";
import { Button, Card, ErrorBanner, Input, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { ProjectPage, Tag, type ProjectViewProps } from "../experiments/ExperimentsPage";
import { useCan } from "../organizations/hooks";
import { useAssessments } from "../risk/hooks";
import { selectClass } from "../schemas/components";
import {
  useApprove,
  useVerification,
  useVerifications,
  useVerify,
  type Verification,
} from "./hooks";

export function VerificationPage() {
  return (
    <ProjectPage
      title="Post-Deployment Verification"
      description="Compare what happened after deploying a change with the baseline and the prediction. Nothing is changed or rolled back."
      param="verification"
    >
      {(props) => <Verifications {...props} />}
    </ProjectPage>
  );
}

function Verifications({ orgId, projectId, selected, onOpen }: ProjectViewProps) {
  const canManage = useCan(orgId, "verification.manage");
  const list = useVerifications(orgId, projectId);
  const assessments = useAssessments(orgId, projectId);

  if (list.isPending || assessments.isPending) return <Spinner />;
  if (list.isError) return <ErrorBanner message={errorMessage(list.error)} />;
  if (assessments.isError) return <ErrorBanner message={errorMessage(assessments.error)} />;

  return (
    <>
      {!canManage ? (
        <p className="text-sm text-slate-400">Your role can read verifications but not record them.</p>
      ) : assessments.data.items.length === 0 ? (
        <p className="text-sm text-slate-400">Assess a change in Deployment Risk first.</p>
      ) : (
        <Approve orgId={orgId} projectId={projectId} assessments={assessments.data.items} onOpen={onOpen} />
      )}
      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Approved changes</h2>
        {list.data.items.length === 0 ? <p className="text-sm text-slate-500">None yet.</p> : null}
        <ul className="space-y-1 text-sm">
          {list.data.items.map((v) => (
            <li key={v.id} className="flex items-center gap-2">
              <Tag value={v.outcome ?? "awaiting deployment"} />
              <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(v.id)}>
                {v.label || "Unlabelled change"}
              </button>
              <span className="text-xs text-slate-500">{new Date(v.created_at).toLocaleString()}</span>
            </li>
          ))}
        </ul>
      </Card>
      {selected ? <Detail key={selected} orgId={orgId} projectId={projectId} id={selected} canManage={canManage} /> : null}
    </>
  );
}

function Approve({ orgId, projectId, assessments, onOpen }: { orgId: string; projectId: string; assessments: { id: string; verdict: string; risk: string; created_at: string }[]; onOpen: (id: string) => void }) {
  const approve = useApprove(orgId, projectId);
  const [assessmentId, setAssessmentId] = useState("");
  const [label, setLabel] = useState("");
  const [approved, setApproved] = useState(false);
  const [override, setOverride] = useState(false);
  const chosen = assessments.find((a) => a.id === assessmentId) ?? assessments[0];
  const blocked = chosen?.verdict === "block";

  function submit(event: FormEvent) {
    event.preventDefault();
    approve.mutate(
      { assessment_id: chosen?.id ?? "", label, approved, override_block: blocked && override },
      { onSuccess: (v) => onOpen(v.id) },
    );
  }

  return (
    <Card className="p-4">
      <form className="space-y-2" onSubmit={submit}>
        <h2 className="text-sm font-semibold text-slate-100">Before deploying</h2>
        <p className="text-xs text-slate-500">
          Take a schema snapshot, a workload capture and a data contract run first: the latest ones become the baseline.
        </p>
        <div className="flex flex-wrap gap-2">
          <select aria-label="Risk assessment" className={selectClass} value={chosen?.id ?? ""} onChange={(e) => setAssessmentId(e.target.value)}>
            {assessments.map((a) => (
              <option key={a.id} value={a.id}>
                {a.verdict} · risk {a.risk} · {new Date(a.created_at).toLocaleString()}
              </option>
            ))}
          </select>
          <Input aria-label="Label" placeholder="Label" value={label} onChange={(e) => setLabel(e.target.value)} />
        </div>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" checked={approved} onChange={(e) => setApproved(e.target.checked)} />
          I approve deploying this change.
        </label>
        {blocked ? (
          <label className="flex items-center gap-2 text-sm text-rose-300">
            <input type="checkbox" checked={override} onChange={(e) => setOverride(e.target.checked)} />
            The assessment says block. Approve anyway.
          </label>
        ) : null}
        {approve.isError ? <ErrorBanner message={errorMessage(approve.error)} /> : null}
        <Button type="submit" disabled={!approved || (blocked && !override) || approve.isPending}>
          Record approval and baseline
        </Button>
      </form>
    </Card>
  );
}

function Detail({ orgId, projectId, id, canManage }: { orgId: string; projectId: string; id: string; canManage: boolean }) {
  const verification = useVerification(orgId, projectId, id);
  if (verification.isPending) return <Spinner />;
  if (verification.isError) return <ErrorBanner message={errorMessage(verification.error)} />;
  const v = verification.data;
  const latest = v.runs[v.runs.length - 1];
  return (
    <section aria-label="Verification">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-sm font-semibold text-slate-100">{v.label || "Unlabelled change"}</h2>
          <Tag value={v.outcome ?? "awaiting deployment"} />
          <a
            className="ml-auto text-xs text-sky-400 hover:underline"
            href={`/api/v1/organizations/${orgId}/projects/${projectId}/verifications/${v.id}/report`}
            download={`verification-${v.id}.md`}
          >
            Download report
          </a>
        </div>
        <p className="text-xs text-slate-500">
          Baseline snapshot {new Date(v.baseline.snapshot.created_at).toLocaleString()}
          {v.baseline.workload ? "" : " · no workload capture"}
          {v.baseline.contracts ? "" : " · no contract run"}
          {" · "}
          {v.runs.length} check(s)
        </p>
        {canManage ? <Check orgId={orgId} projectId={projectId} id={id} /> : null}
        {latest ? <Run run={latest} /> : null}
      </Card>
    </section>
  );
}

const optional = (value: string) => (value === "" ? null : Number(value));

function Check({ orgId, projectId, id }: { orgId: string; projectId: string; id: string }) {
  const verify = useVerify(orgId, projectId, id);
  const [deployedAt, setDeployedAt] = useState("");
  const [duration, setDuration] = useState("");
  const [before, setBefore] = useState("");
  const [after, setAfter] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    verify.mutate({
      deployed_at: new Date(deployedAt).toISOString(),
      actual_duration_s: optional(duration),
      error_rate_before_pct: optional(before),
      error_rate_after_pct: optional(after),
    });
  }

  const numbers: [string, string, (v: string) => void][] = [
    ["Duration (seconds)", duration, setDuration],
    ["Error rate before (%)", before, setBefore],
    ["Error rate after (%)", after, setAfter],
  ];
  return (
    <form className="space-y-2 border-t border-slate-800 pt-3" onSubmit={submit}>
      <p className="text-xs text-slate-500">
        After deploying, take a new snapshot, workload capture and contract run, then check.
      </p>
      <div className="flex flex-wrap gap-3 text-xs text-slate-400">
        <label className="flex flex-col gap-1">
          Deployed at
          <Input type="datetime-local" step={1} value={deployedAt} onChange={(e) => setDeployedAt(e.target.value)} required />
        </label>
        {numbers.map(([label, value, set]) => (
          <label key={label} className="flex flex-col gap-1">
            {label}
            <Input type="number" min={0} step="any" className="w-36" value={value} onChange={(e) => set(e.target.value)} />
          </label>
        ))}
      </div>
      {verify.isError ? <ErrorBanner message={errorMessage(verify.error)} /> : null}
      <Button type="submit" disabled={verify.isPending}>
        {verify.isPending ? "Checking…" : "Check deployment"}
      </Button>
    </form>
  );
}

function Run({ run }: { run: Verification["runs"][number] }) {
  const p = run.prediction;
  return (
    <div className="space-y-2 border-t border-slate-800 pt-3 text-xs text-slate-300">
      <ul className="space-y-1">
        {run.reasons.map((r) => (
          <li key={r.detail} className="flex items-start gap-2">
            <Tag value={r.level} />
            {r.detail}
          </li>
        ))}
      </ul>
      <p>
        Predicted: {p.verdict},{" "}
        {p.duration_s ? `${p.duration_s[0]}–${p.duration_s[1]} s` : "duration unknown"}. Actual:{" "}
        {p.actual_duration_s == null ? "not reported" : `${p.actual_duration_s} s`}
        {p.duration_result ? ` (${p.duration_result} the range)` : ""}.
      </p>
      <ul>
        {run.operations.map((o, i) => (
          <li key={i}>
            {o.operation}: {o.state.replaceAll("_", " ")}
          </li>
        ))}
      </ul>
      {run.queries ? (
        <ul>
          {run.queries.compared.map((q) => (
            <li key={q.text} className={q.state === "regressed" ? "text-rose-300" : "text-slate-400"}>
              {q.state}: {q.before_ms} → {q.after_ms} ms over {q.calls} calls — <code>{q.text}</code>
            </li>
          ))}
        </ul>
      ) : null}
      <p className="text-slate-500">Not checked: {run.not_checked.join("; ")}.</p>
    </div>
  );
}
