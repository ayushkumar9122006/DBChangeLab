import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Button, Card, ErrorBanner, Input, Spinner } from "../../components/ui";
import { api, errorMessage, unwrap, type Schemas } from "../../lib/api";
import { useAnalyses } from "../changes/hooks";
import { ProjectPage, type ProjectViewProps } from "../experiments/ExperimentsPage";
import { useCan } from "../organizations/hooks";
import { selectClass } from "../schemas/components";

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const ASSISTANT = "/api/v1/organizations/{org_id}/assistant" as const;

const TOPICS: [Schemas["ChangeQuestion"]["topic"], string][] = [
  ["affects", "What will this affect?"],
  ["depends", "What depends on it?"],
  ["risk", "Why is it risky?"],
  ["compatibility", "Which compatibility checks failed?"],
  ["evidence", "What evidence is there?"],
  ["before_deploy", "What to verify before deploying?"],
  ["slower", "Why did a query get slower?"],
];

export function AssistantPage() {
  return (
    <ProjectPage
      title="AI Assistant"
      description="Questions about one change, answered from stored evidence. Every statement shows what it rests on."
      param="analysis"
    >
      {(props) => <Assistant {...props} />}
    </ProjectPage>
  );
}

function Assistant({ orgId, projectId }: ProjectViewProps) {
  const analyses = useAnalyses(orgId, projectId);
  const [chosen, setChosen] = useState("");
  const [question, setQuestion] = useState("");
  const qc = useQueryClient();
  const canAsk = useCan(orgId, "assistant.ask");
  const canManage = useCan(orgId, "org.update");
  const path = { org_id: orgId };
  const status = useQuery({
    queryKey: ["assistant", orgId],
    queryFn: () => unwrap(api.GET(ASSISTANT, { params: { path } })),
  });
  const toggle = useMutation({
    mutationFn: (enabled: boolean) =>
      unwrap(api.PATCH(ASSISTANT, { params: { path }, body: { enabled } })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["assistant", orgId] }),
  });
  const answer = useMutation({
    mutationFn: (request: { topic: (typeof TOPICS)[number][0] } | { question: string }) => {
      const params = { path: { org_id: orgId, project_id: projectId } };
      return "topic" in request
        ? unwrap(
            api.POST(`${PROJECT}/assistant/explain`, {
              params,
              body: { analysis_id: analysisId, topic: request.topic },
            }),
          )
        : unwrap(
            api.POST(`${PROJECT}/assistant/ask`, {
              params,
              body: { analysis_id: analysisId, question: request.question },
            }),
          );
    },
  });

  if (analyses.isPending || status.isPending) return <Spinner />;
  if (analyses.isError) return <ErrorBanner message={errorMessage(analyses.error)} />;
  if (status.isError) return <ErrorBanner message={errorMessage(status.error)} />;
  const changes = analyses.data.items;
  if (changes.length === 0) {
    return <p className="text-sm text-slate-400">Analyse a change in Change Impact first.</p>;
  }
  const analysisId = chosen || changes[0]?.id || "";
  const ai = status.data;

  function submit(event: FormEvent) {
    event.preventDefault();
    answer.mutate({ question });
  }

  return (
    <>
      <Card className="space-y-3 p-4">
        <select
          aria-label="Change"
          className={selectClass}
          value={analysisId}
          onChange={(e) => {
            setChosen(e.target.value);
            answer.reset();
          }}
        >
          {changes.map((a) => (
            <option key={a.id} value={a.id}>
              {a.migration_path ?? a.content_sha256.slice(0, 12)} ·{" "}
              {new Date(a.created_at).toLocaleString()}
            </option>
          ))}
        </select>
        <div className="flex flex-wrap gap-2">
          {TOPICS.map(([topic, label]) => (
            <Button key={topic} type="button" onClick={() => answer.mutate({ topic })}>
              {label}
            </Button>
          ))}
        </div>
      </Card>
      <Card className="space-y-2 p-4 text-sm text-slate-300">
        <h2 className="font-semibold text-slate-100">Ask in your own words</h2>
        {!ai.provider_configured ? (
          <p className="text-slate-500">
            No AI provider is configured on this server. The questions above work without one.
          </p>
        ) : (
          <>
            <p className="text-xs text-slate-500">
              The question and this change&apos;s evidence (object names, statements, queries) are
              sent to Anthropic ({ai.model}).
            </p>
            {canManage ? (
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={ai.enabled}
                  onChange={(e) => toggle.mutate(e.target.checked)}
                />
                Allow this organization to use it
              </label>
            ) : null}
            {toggle.isError ? <ErrorBanner message={errorMessage(toggle.error)} /> : null}
            {ai.enabled && canAsk ? (
              <form className="flex flex-wrap gap-2" onSubmit={submit}>
                <Input
                  aria-label="Question"
                  className="min-w-64 flex-1"
                  value={question}
                  minLength={3}
                  required
                  onChange={(e) => setQuestion(e.target.value)}
                />
                <Button type="submit" disabled={answer.isPending}>
                  Ask
                </Button>
              </form>
            ) : (
              <p className="text-slate-500">
                {ai.enabled ? "Your role cannot send questions." : "Turned off."}
              </p>
            )}
          </>
        )}
      </Card>
      {answer.isPending ? <Spinner /> : null}
      {answer.isError ? <ErrorBanner message={errorMessage(answer.error)} /> : null}
      {answer.data ? <Answer orgId={orgId} projectId={projectId} data={answer.data} /> : null}
    </>
  );
}

const TONE: Record<string, string> = {
  fact: "bg-sky-950 text-sky-300",
  inference: "bg-amber-950 text-amber-300",
  recommendation: "bg-emerald-950 text-emerald-300",
  unsupported: "bg-rose-950 text-rose-300",
};

function Answer({
  orgId,
  projectId,
  data,
}: {
  orgId: string;
  projectId: string;
  data: Schemas["AnswerOut"];
}) {
  const p = data.provenance;
  const href = (link: string) => {
    const [page, query] = link.split("?");
    return `/orgs/${orgId}/${page}?project=${projectId}${query ? `&${query}` : ""}`;
  };
  const byId = new Map(data.evidence.map((e) => [e.id, e]));
  return (
    <section aria-label="Answer">
      <Card className="space-y-3 p-4 text-sm text-slate-300">
        {data.statements.length === 0 ? <p>No statements.</p> : null}
        <ul className="space-y-3">
          {data.statements.map((s, index) => (
            <li key={index} className="space-y-1">
              <p>
                <span className={`mr-2 rounded px-1.5 py-0.5 text-xs ${TONE[s.kind]}`}>
                  {s.kind}
                </span>
                {s.text}
              </p>
              <ul className="space-y-0.5 pl-4 text-xs text-slate-500">
                {s.evidence.map((id) => (
                  <li key={id}>
                    <Link className="text-sky-400 hover:underline" to={href(byId.get(id)?.link ?? "")}>
                      {id}
                    </Link>{" "}
                    {byId.get(id)?.text}
                  </li>
                ))}
              </ul>
            </li>
          ))}
        </ul>
        <p className="text-xs text-slate-500">
          {p.source === "model"
            ? `Written by ${p.model}. Citations show which evidence it named, not that it supports the sentence: check them.`
            : "Built from the evidence by rules; no model was used."}{" "}
          {p.evidence_items} evidence items
          {p.evidence_omitted ? `, ${p.evidence_omitted} left out` : ""}.
        </p>
      </Card>
    </section>
  );
}
