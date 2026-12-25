import { useState, type FormEvent } from "react";
import { Button, Card, ErrorBanner, Input, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useAnalyses } from "../changes/hooks";
import { ProjectPage, Tag, type ProjectViewProps } from "../experiments/ExperimentsPage";
import { useCan } from "../organizations/hooks";
import { selectClass } from "../schemas/components";
import { useAssess, useAssessment, useAssessments, type EvidenceName } from "./hooks";

const EVIDENCE: [EvidenceName, string][] = [
  ["application_impact", "Application impact"],
  ["workload", "Workload statistics"],
  ["compatibility", "Compatibility report"],
  ["contracts", "Data contract run"],
  ["experiment", "Experiment"],
  ["rehearsal", "Failure rehearsal"],
];
const DEFAULT: EvidenceName[] = ["application_impact", "workload", "compatibility", "contracts"];

const span = (v: number[] | null | undefined, unit: string) =>
  v ? `${v[0]}–${v[1]} ${unit}` : "unknown";
const megabytes = (v: number[] | null | undefined) =>
  v ? span(v.map((b) => Math.round(b / 1e5) / 10), "MB") : "not estimated";

export function RiskPage() {
  return (
    <ProjectPage
      title="Deployment Risk"
      description="A verdict on an analysed change, built from the evidence recorded for it. Nothing is executed."
      param="assessment"
    >
      {(props) => <Risk {...props} />}
    </ProjectPage>
  );
}

function Risk({ orgId, projectId, selected, onOpen }: ProjectViewProps) {
  const canAssess = useCan(orgId, "change.analyze");
  const analyses = useAnalyses(orgId, projectId);
  const assessments = useAssessments(orgId, projectId);

  if (analyses.isPending || assessments.isPending) return <Spinner />;
  if (analyses.isError) return <ErrorBanner message={errorMessage(analyses.error)} />;
  if (assessments.isError) return <ErrorBanner message={errorMessage(assessments.error)} />;
  const choices = analyses.data.items.map((a) => ({
    id: a.id,
    label: `${a.migration_path ?? "SQL text"} · ${a.content_sha256.slice(0, 8)} · ${new Date(a.created_at).toLocaleString()}`,
  }));

  return (
    <>
      {!canAssess ? (
        <p className="text-sm text-slate-400">Your role can read assessments but not create them.</p>
      ) : choices.length === 0 ? (
        <p className="text-sm text-slate-400">Analyse a change in the Change Impact Lab first.</p>
      ) : (
        <NewAssessment orgId={orgId} projectId={projectId} choices={choices} onOpen={onOpen} />
      )}
      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Recent assessments</h2>
        {assessments.data.items.length === 0 ? <p className="text-sm text-slate-500">None yet.</p> : null}
        <ul className="space-y-1 text-sm">
          {assessments.data.items.map((a) => (
            <li key={a.id} className="flex items-center gap-2">
              <Tag value={a.verdict} />
              <button type="button" className="text-left text-sky-400 hover:underline" onClick={() => onOpen(a.id)}>
                {new Date(a.created_at).toLocaleString()}
              </button>
              <span className="text-xs text-slate-500">
                risk {a.risk}, confidence {a.confidence}
              </span>
            </li>
          ))}
        </ul>
      </Card>
      {selected ? <Result orgId={orgId} projectId={projectId} id={selected} /> : null}
    </>
  );
}

function NewAssessment({ orgId, projectId, choices, onOpen }: { orgId: string; projectId: string; choices: { id: string; label: string }[]; onOpen: (id: string) => void }) {
  const assess = useAssess(orgId, projectId);
  const [analysisId, setAnalysisId] = useState("");
  const [limit, setLimit] = useState("");
  const [required, setRequired] = useState<EvidenceName[]>(DEFAULT);

  function submit(event: FormEvent) {
    event.preventDefault();
    assess.mutate(
      {
        analysis_id: analysisId || (choices[0]?.id ?? ""),
        required_evidence: required,
        max_write_blocking_s: limit === "" ? null : Number(limit),
      },
      { onSuccess: (a) => onOpen(a.id) },
    );
  }

  return (
    <Card className="p-4">
      <form className="space-y-2" onSubmit={submit}>
        <h2 className="text-sm font-semibold text-slate-100">New assessment</h2>
        <select aria-label="Analysed change" className={selectClass} value={analysisId} onChange={(e) => setAnalysisId(e.target.value)}>
          {choices.map((c) => (
            <option key={c.id} value={c.id}>
              {c.label}
            </option>
          ))}
        </select>
        <fieldset className="flex flex-wrap gap-3 text-sm text-slate-300">
          <legend className="mb-1 text-xs text-slate-500">Without these the verdict cannot be pass</legend>
          {EVIDENCE.map(([name, label]) => (
            <label key={name} className="flex items-center gap-1">
              <input
                type="checkbox"
                checked={required.includes(name)}
                onChange={(e) =>
                  setRequired(e.target.checked ? [...required, name] : required.filter((r) => r !== name))
                }
              />
              {label}
            </label>
          ))}
        </fieldset>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          Longest acceptable write blocking (seconds)
          <Input type="number" min={0} step="any" className="w-28" value={limit} onChange={(e) => setLimit(e.target.value)} />
        </label>
        {assess.isError ? <ErrorBanner message={errorMessage(assess.error)} /> : null}
        <Button type="submit" disabled={assess.isPending}>
          {assess.isPending ? "Assessing…" : "Assess risk"}
        </Button>
      </form>
    </Card>
  );
}

function List({ title, items }: { title: string; items: string[] }) {
  if (items.length === 0) return null;
  return (
    <div className="text-xs">
      <h3 className="font-semibold text-slate-200">{title}</h3>
      <ul className="list-disc pl-4 text-slate-400">
        {items.map((item) => (
          <li key={item}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

function Result({ orgId, projectId, id }: { orgId: string; projectId: string; id: string }) {
  const assessment = useAssessment(orgId, projectId, id);
  if (assessment.isPending) return <Spinner />;
  if (assessment.isError) return <ErrorBanner message={errorMessage(assessment.error)} />;
  const a = assessment.data;
  return (
    <section aria-label="Risk assessment">
      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center gap-2">
          <Tag value={a.verdict} />
          <span className="text-sm text-slate-300">
            Risk {a.risk} · confidence {a.confidence}
          </span>
          <a
            className="ml-auto text-xs text-sky-400 hover:underline"
            href={`/api/v1/organizations/${orgId}/projects/${projectId}/risk-assessments/${a.id}/report`}
            download={`risk-${a.id}.md`}
          >
            Download report
          </a>
        </div>
        <p className="text-sm text-slate-200">Strategy: {a.strategy}</p>
        <dl className="grid gap-2 text-sm sm:grid-cols-3">
          {[
            ["Duration, without lock waits", span(a.duration_s, "s")],
            ["Writes blocked", span(a.write_blocking_s, "s")],
            ["Extra disk", megabytes(a.extra_disk_bytes)],
          ].map(([term, value]) => (
            <div key={term}>
              <dt className="text-xs text-slate-500">{term}</dt>
              <dd className="text-slate-100">{value}</dd>
            </div>
          ))}
        </dl>
        <ul className="space-y-1 text-xs">
          {a.reasons.map((r, i) => (
            <li key={i} className="flex items-start gap-2 text-slate-300">
              <Tag value={r.level} />
              {r.detail}
            </li>
          ))}
        </ul>
        <table className="w-full text-left text-xs">
          <caption className="sr-only">Statements</caption>
          <thead className="text-slate-500">
            <tr>
              <th className="py-1">Statement</th>
              <th>Time</th>
              <th>Lock</th>
              <th>Based on</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800 text-slate-300">
            {a.operations.map((o) => (
              <tr key={o.index}>
                <td className="py-1 pr-2">{o.description}</td>
                <td className="pr-2">{span(o.duration_s, "s")}</td>
                <td className="pr-2">
                  {o.lock ?? "unknown"}
                  {o.blocks_writes ? (o.blocks_reads ? " (blocks reads and writes)" : " (blocks writes)") : ""}
                </td>
                <td>{o.basis}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <List
          title="Running queries"
          items={a.workload.map(
            (w) =>
              `${w.table}: ${w.blocked_queries} of ${w.queries} recorded queries would wait` +
              (w.statements_waiting ? `; about ${span(w.statements_waiting, "statements")} queued` : ""),
          )}
        />
        <List title="Recommendations" items={a.recommendations} />
        <List title="Why this confidence" items={a.confidence_reasons} />
        <List title="Missing evidence" items={a.missing_evidence.map((m) => m.replaceAll("_", " "))} />
        <List title="Assumptions" items={a.assumptions} />
        <List title="Not estimated" items={a.not_estimated} />
      </Card>
    </section>
  );
}
