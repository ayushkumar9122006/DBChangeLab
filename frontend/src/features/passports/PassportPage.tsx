import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Button, Card, ErrorBanner, Spinner } from "../../components/ui";
import { api, errorMessage, unwrap } from "../../lib/api";
import { useAnalyses } from "../changes/hooks";
import { ProjectPage, Tag, type ProjectViewProps } from "../experiments/ExperimentsPage";
import { useCan } from "../organizations/hooks";
import { selectClass } from "../schemas/components";

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const FORMATS = [
  ["json", "JSON"],
  ["md", "Markdown"],
  ["html", "HTML"],
] as const;

export function PassportPage() {
  return (
    <ProjectPage
      title="Change Passports"
      description="A sealed record of the evidence about one change. Passwords and sampled rows are left out."
      param="passport"
    >
      {(props) => <Passports {...props} />}
    </ProjectPage>
  );
}

function Passports({ orgId, projectId, selected, onOpen }: ProjectViewProps) {
  const path = { org_id: orgId, project_id: projectId };
  const key = ["passports", orgId, projectId] as const;
  const canCreate = useCan(orgId, "passport.create");
  const list = useQuery({
    queryKey: [...key, "list"],
    queryFn: () =>
      unwrap(api.GET(`${PROJECT}/passports`, { params: { path, query: { limit: 20 } } })),
  });
  const analyses = useAnalyses(orgId, projectId);
  const qc = useQueryClient();
  const create = useMutation({
    mutationFn: (analysis_id: string) =>
      unwrap(api.POST(`${PROJECT}/passports`, { params: { path }, body: { analysis_id } })),
    onSuccess: async (passport) => {
      await qc.invalidateQueries({ queryKey: key });
      onOpen(passport.id);
    },
  });
  const [chosen, setChosen] = useState("");

  if (list.isPending || analyses.isPending) return <Spinner />;
  if (list.isError) return <ErrorBanner message={errorMessage(list.error)} />;
  if (analyses.isError) return <ErrorBanner message={errorMessage(analyses.error)} />;
  const changes = analyses.data.items;
  const analysisId = chosen || changes[0]?.id || "";

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate(analysisId);
  }

  return (
    <>
      {!canCreate ? (
        <p className="text-sm text-slate-400">Your role can read passports but not create them.</p>
      ) : changes.length === 0 ? (
        <p className="text-sm text-slate-400">Analyse a change in Change Impact first.</p>
      ) : (
        <Card className="p-4">
          <form className="flex flex-wrap items-center gap-2" onSubmit={submit}>
            <select
              aria-label="Change"
              className={selectClass}
              value={analysisId}
              onChange={(e) => setChosen(e.target.value)}
            >
              {changes.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.migration_path ?? a.content_sha256.slice(0, 12)} ·{" "}
                  {new Date(a.created_at).toLocaleString()}
                </option>
              ))}
            </select>
            <Button type="submit" disabled={create.isPending}>
              {create.isPending ? "Creating…" : "Create passport"}
            </Button>
          </form>
          {create.isError ? <ErrorBanner message={errorMessage(create.error)} /> : null}
        </Card>
      )}
      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Passports</h2>
        {list.data.items.length === 0 ? <p className="text-sm text-slate-500">None yet.</p> : null}
        <ul className="space-y-1 text-sm">
          {list.data.items.map((p) => (
            <li key={p.id} className="flex items-center gap-2">
              <Tag value={p.verdict ?? "not assessed"} />
              <button
                type="button"
                className="font-mono text-sky-400 hover:underline"
                onClick={() => onOpen(p.id)}
              >
                {p.sha256.slice(0, 12)}
              </button>
              <span className="text-xs text-slate-500">
                {new Date(p.created_at).toLocaleString()}
              </span>
            </li>
          ))}
        </ul>
      </Card>
      {selected ? <Detail orgId={orgId} projectId={projectId} id={selected} /> : null}
    </>
  );
}

function Detail({ orgId, projectId, id }: { orgId: string; projectId: string; id: string }) {
  const passport = useQuery({
    queryKey: ["passports", orgId, projectId, "one", id],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/passports/{passport_id}`, {
          params: { path: { org_id: orgId, project_id: projectId, passport_id: id } },
        }),
      ),
  });
  if (passport.isPending) return <Spinner />;
  if (passport.isError) return <ErrorBanner message={errorMessage(passport.error)} />;
  const p = passport.data;
  const base = `/api/v1/organizations/${orgId}/projects/${projectId}/passports/${p.id}/export`;
  return (
    <section aria-label="Passport">
      <Card className="space-y-2 p-4 text-sm text-slate-300">
        <p className="break-all text-xs text-slate-500">SHA-256 {p.sha256}</p>
        <p>
          Risk verdict: {p.verdict ?? "not assessed"}. Verification: {p.outcome ?? "none"}.
        </p>
        <p>
          {p.unavailable.length === 0
            ? "Every section has evidence."
            : `No evidence for: ${p.unavailable.map((n) => n.replaceAll("_", " ")).join(", ")}.`}
        </p>
        <p className="flex gap-3">
          {FORMATS.map(([format, label]) => (
            <a
              key={format}
              className="text-sky-400 hover:underline"
              href={`${base}/${format}`}
              download={`passport-${p.id}.${format}`}
            >
              Download {label}
            </a>
          ))}
        </p>
        <p className="text-xs text-slate-500">For a PDF, open the HTML file and print it.</p>
      </Card>
    </section>
  );
}
