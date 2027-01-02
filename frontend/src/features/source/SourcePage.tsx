import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, Field, Input, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { selectClass } from "../schemas/components";
import { isActive, useCancelJob, type Job } from "../schemas/hooks";
import {
  shortSha,
  useAddRepository,
  useDeleteRepository,
  useGithubStatus,
  useInstallations,
  useLatestScanJob,
  useRepositories,
  useScans,
  useStartScan,
  useUpdateRepository,
  useWebhook,
  type Repository,
} from "./hooks";

function ScanJobStatus({ job }: { job: Job }) {
  if (isActive(job)) {
    const pct = Math.round(job.progress * 100);
    return (
      <div className="space-y-1.5">
        <p>
          Scanning · {job.progress_message ?? job.status} ({pct}%)
        </p>
        <div
          className="h-1.5 w-64 overflow-hidden rounded bg-slate-800"
          role="progressbar"
          aria-valuenow={pct}
          aria-valuemin={0}
          aria-valuemax={100}
        >
          <div className="h-full bg-sky-500" style={{ width: `${pct}%` }} />
        </div>
      </div>
    );
  }
  const when = job.finished_at ? new Date(job.finished_at).toLocaleString() : "";
  if (job.status === "succeeded") {
    const r = job.result as { commit_sha?: string; facts?: number } | null;
    return (
      <p>
        <Badge tone="emerald">succeeded</Badge> Scanned commit {shortSha(r?.commit_sha ?? "")}:{" "}
        {r?.facts ?? 0} findings, {when}.
      </p>
    );
  }
  const error = job.error as { category?: string; message?: string } | null;
  return (
    <p>
      <Badge tone="amber">{job.status}</Badge>{" "}
      {job.status === "failed"
        ? `Last scan failed after ${job.attempts} attempt(s): ${error?.category ?? "error"} — ${error?.message ?? ""}`
        : `Last scan was cancelled ${when}.`}
    </p>
  );
}

function ScanPanel({ orgId, projectId, repo }: { orgId: string; projectId: string; repo: Repository }) {
  const job = useLatestScanJob(orgId, repo.id);
  const start = useStartScan(orgId, projectId, repo.id);
  const cancel = useCancelJob(orgId);
  const canScan = useCan(orgId, "source.scan");
  const [ref, setRef] = useState("");
  const current = job.data ?? undefined;
  const running = isActive(current);

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3 text-sm text-slate-300">
        <div>{current ? <ScanJobStatus job={current} /> : <p className="text-slate-400">Not scanned yet.</p>}</div>
        {canScan ? (
          <form
            className="flex items-center gap-2"
            onSubmit={(e: FormEvent) => {
              e.preventDefault();
              start.mutate(ref.trim() || undefined);
            }}
          >
            <Input
              aria-label={`Ref to scan in ${repo.full_name}`}
              placeholder={repo.default_branch}
              value={ref}
              onChange={(e) => setRef(e.target.value)}
              className="w-44"
            />
            {running && current ? (
              <Button
                type="button"
                variant="secondary"
                disabled={cancel.isPending || current.cancel_requested}
                onClick={() =>
                  cancel.mutate(current.id, { onSuccess: () => void job.refetch() })
                }
              >
                {current.cancel_requested ? "Cancelling…" : "Cancel"}
              </Button>
            ) : null}
            <Button type="submit" disabled={running || start.isPending}>
              Scan
            </Button>
          </form>
        ) : null}
      </div>
      {start.error ? <ErrorBanner message={errorMessage(start.error)} /> : null}
    </div>
  );
}

function ScanHistory({ orgId, projectId, repo }: { orgId: string; projectId: string; repo: Repository }) {
  const scans = useScans(orgId, projectId, repo.id);
  if (scans.isPending) return <Spinner label="Loading scans" />;
  if (scans.isError) return <ErrorBanner message={errorMessage(scans.error)} />;
  if (scans.data.items.length === 0) return null;
  return (
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-slate-500">
        <tr>
          <th className="py-1 font-medium">Commit</th>
          <th className="py-1 font-medium">Ref</th>
          <th className="py-1 font-medium">Findings</th>
          <th className="py-1 font-medium">Files</th>
          <th className="py-1 font-medium">Scanned</th>
        </tr>
      </thead>
      <tbody className="text-slate-300">
        {scans.data.items.map((s) => {
          const stats = s.stats as { facts?: number; files?: number; analyzed_files?: number };
          return (
            <tr key={s.id} className="border-t border-slate-800">
              <td className="py-1.5">
                <Link
                  to={`/orgs/${orgId}/source/${projectId}/scans/${s.id}`}
                  className="font-mono text-sky-400 hover:underline"
                >
                  {shortSha(s.commit_sha)}
                </Link>{" "}
                {s.complete ? null : <Badge tone="amber">incomplete</Badge>}
              </td>
              <td className="py-1.5 font-mono text-xs">{s.ref}</td>
              <td className="py-1.5">{stats.facts ?? 0}</td>
              <td className="py-1.5">
                {stats.analyzed_files ?? 0} / {stats.files ?? 0}
              </td>
              <td className="py-1.5 text-xs text-slate-400">{new Date(s.created_at).toLocaleString()}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

const PUSH_HELP: Record<string, string> = {
  github: "Settings → Webhooks → Add webhook; content type application/json; just the push event.",
  gitlab: "Settings → Webhooks → Add new webhook; enter the secret as the secret token; push events.",
  bitbucket: "Repository settings → Webhooks → Add webhook; enter the secret; repository push.",
};

function PushWebhook({ orgId, projectId, repo }: { orgId: string; projectId: string; repo: Repository }) {
  const canManage = useCan(orgId, "repository.manage");
  const { create, remove } = useWebhook(orgId, projectId, repo.id);
  const made = create.data;
  const error = create.error ?? remove.error;
  return (
    <details className="text-sm text-slate-400">
      <summary className="cursor-pointer">
        Scan on push
        <span className="ml-2 text-xs text-slate-500">
          {repo.push_webhook
            ? repo.webhook_received_at
              ? `on, last event ${new Date(repo.webhook_received_at).toLocaleString()}`
              : "on, no event received yet"
            : "off"}
        </span>
      </summary>
      <div className="mt-2 space-y-2">
        <p className="text-xs">
          A push to {repo.default_branch} starts a scan. {PUSH_HELP[repo.provider]}
        </p>
        {made ? (
          <dl className="space-y-1 rounded border border-slate-800 p-3 text-xs">
            <dt className="text-slate-500">Address</dt>
            <dd className="break-all font-mono">{new URL(made.url, window.location.origin).href}</dd>
            <dt className="text-slate-500">Secret (shown only now)</dt>
            <dd className="break-all font-mono">{made.secret}</dd>
          </dl>
        ) : null}
        {canManage ? (
          <div className="flex gap-2">
            <Button
              variant="secondary"
              disabled={create.isPending}
              onClick={() => {
                if (!repo.push_webhook || window.confirm("Replace the secret? The old one stops working."))
                  create.mutate();
              }}
            >
              {repo.push_webhook ? "Make a new secret" : "Turn on"}
            </Button>
            {repo.push_webhook ? (
              <Button
                variant="ghost"
                disabled={remove.isPending}
                onClick={() => remove.mutate(undefined, { onSuccess: () => create.reset() })}
              >
                Turn off
              </Button>
            ) : null}
          </div>
        ) : null}
        {error ? <ErrorBanner message={errorMessage(error)} /> : null}
      </div>
    </details>
  );
}

function RepositoryCard({ orgId, projectId, repo }: { orgId: string; projectId: string; repo: Repository }) {
  const canManage = useCan(orgId, "repository.manage");
  const update = useUpdateRepository(orgId, projectId, repo.id);
  const remove = useDeleteRepository(orgId, projectId);
  return (
    <Card className="space-y-4 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="space-y-1">
          <h2 className="flex items-center gap-2 text-sm font-semibold text-slate-100">
            <a href={repo.html_url} target="_blank" rel="noreferrer" className="font-mono hover:underline">
              {repo.full_name}
            </a>
            {repo.private ? <Badge tone="amber">private</Badge> : <Badge>public</Badge>}
            <Badge tone="sky">{repo.access === "github_app" ? "GitHub App" : repo.access === "token" ? "access token" : "anonymous"}</Badge>
          </h2>
          <p className="text-xs text-slate-500">Default branch {repo.default_branch}</p>
        </div>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-slate-400">
            <input
              type="checkbox"
              checked={repo.store_query_text}
              disabled={!canManage || update.isPending}
              onChange={(e) => update.mutate({ store_query_text: e.target.checked })}
            />
            Store SQL text
          </label>
          {canManage ? (
            <Button
              variant="danger"
              disabled={remove.isPending}
              onClick={() => {
                if (window.confirm(`Remove ${repo.full_name} and all of its scans?`)) remove.mutate(repo.id);
              }}
            >
              Remove
            </Button>
          ) : null}
        </div>
      </div>
      <ScanPanel orgId={orgId} projectId={projectId} repo={repo} />
      <PushWebhook orgId={orgId} projectId={projectId} repo={repo} />
      <ScanHistory orgId={orgId} projectId={projectId} repo={repo} />
      {update.error ? <ErrorBanner message={errorMessage(update.error)} /> : null}
      {remove.error ? <ErrorBanner message={errorMessage(remove.error)} /> : null}
    </Card>
  );
}

function AddRepositoryForm({ orgId, projectId }: { orgId: string; projectId: string }) {
  const add = useAddRepository(orgId, projectId);
  const status = useGithubStatus(orgId);
  const appReady = status.data?.app_configured ?? false;
  const installations = useInstallations(orgId, appReady);
  const [repository, setRepository] = useState("");
  const [access, setAccess] = useState<"public" | "github_app" | "token">("public");
  const [token, setToken] = useState("");
  const [installationId, setInstallationId] = useState("");
  const [storeText, setStoreText] = useState(false);
  const installs = installations.data ?? [];

  return (
    <Card className="p-4">
      <form
        className="space-y-4"
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          add.mutate(
            {
              repository: repository.trim(),
              access,
              installation_id: access === "github_app" ? installationId || installs[0]?.id : null,
              ...(access === "token" ? { token } : {}),
              store_query_text: storeText,
            },
            {
              onSuccess: () => {
                setRepository("");
                setToken("");
              },
            },
          );
        }}
      >
        <h2 className="text-sm font-semibold text-slate-100">Add a repository</h2>
        <div className="grid gap-4 md:grid-cols-[2fr_1fr_1fr]">
          <Field label="Repository" htmlFor="repo-name" hint="owner/name on GitHub, or a github.com, gitlab.com or bitbucket.org URL">
            <Input
              id="repo-name"
              required
              value={repository}
              placeholder="acme/storefront"
              onChange={(e) => setRepository(e.target.value)}
            />
          </Field>
          <Field label="Access" htmlFor="repo-access">
            <select
              id="repo-access"
              className={`${selectClass} w-full py-2`}
              value={access}
              onChange={(e) => setAccess(e.target.value as "public" | "github_app" | "token")}
            >
              <option value="public">Public (anonymous)</option>
              <option value="github_app" disabled={!appReady || installs.length === 0}>
                GitHub App{appReady ? "" : " (not configured)"}
              </option>
              <option value="token">Access token (GitLab, Bitbucket)</option>
            </select>
          </Field>
          {access === "token" ? (
            <Field label="Access token" htmlFor="repo-token" hint="Read access to this repository. Bitbucket: email:api_token. Stored encrypted.">
              <Input
                id="repo-token"
                type="password"
                autoComplete="off"
                required
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
            </Field>
          ) : null}
          {access === "github_app" ? (
            <Field label="Installation" htmlFor="repo-installation">
              <select
                id="repo-installation"
                className={`${selectClass} w-full py-2`}
                value={installationId || installs[0]?.id}
                onChange={(e) => setInstallationId(e.target.value)}
              >
                {installs.map((i) => (
                  <option key={i.id} value={i.id}>
                    {i.account_login}
                  </option>
                ))}
              </select>
            </Field>
          ) : null}
        </div>
        <label className="flex items-start gap-2 text-sm text-slate-300">
          <input
            type="checkbox"
            className="mt-1"
            checked={storeText}
            onChange={(e) => setStoreText(e.target.checked)}
          />
          <span>
            Store the text of SQL queries found in the code
            <span className="block text-xs text-slate-500">
              Off by default: only file paths, line numbers, symbols and hashes are kept. Stored text
              is clipped and has credentials redacted.
            </span>
          </span>
        </label>
        {add.error ? <ErrorBanner message={errorMessage(add.error)} /> : null}
        <Button type="submit" disabled={add.isPending}>
          Add repository
        </Button>
      </form>
    </Card>
  );
}

export function SourcePage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  const repos = useRepositories(orgId, projectId || undefined);
  const canManage = useCan(orgId, "repository.manage");

  return (
    <div className="space-y-6">
      <PageHeader
        title="Source Analysis"
        description="Static analysis of application code: which endpoints, jobs and models touch which tables, collections and keys."
      />
      <p className="text-xs text-slate-500">
        Supported: Python, JavaScript, TypeScript, Java, Kotlin, Go, C#, Ruby and PHP source, SQL files and Prisma schemas. Findings
        are marked <Badge tone="emerald">exact</Badge> when read directly from the code,{" "}
        <Badge tone="sky">inferred</Badge> when derived (for example, a table name from an ORM
        model), and <Badge tone="amber">uncertain</Badge> when the code is dynamic. Other languages
        are counted but not analysed.
      </p>
      {projects.isPending ? (
        <Spinner />
      ) : projects.isError ? (
        <ErrorBanner message={errorMessage(projects.error)} />
      ) : projects.data.items.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="Repositories belong to a project. Create a project first."
          action={
            <Link to={`/orgs/${orgId}/projects`}>
              <Button variant="secondary">Go to projects</Button>
            </Link>
          }
        />
      ) : (
        <>
          <label className="flex items-center gap-2 text-sm text-slate-400">
            Project
            <select
              className={selectClass}
              value={projectId}
              onChange={(e) => setParams({ project: e.target.value })}
            >
              {projects.data.items.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          {repos.isPending ? (
            <Spinner />
          ) : repos.isError ? (
            <ErrorBanner message={errorMessage(repos.error)} />
          ) : repos.data.length === 0 ? (
            <EmptyState
              title="No repositories in this project"
              description="Add a repository to analyse how the application uses its databases."
            />
          ) : (
            repos.data.map((r) => <RepositoryCard key={r.id} orgId={orgId} projectId={projectId} repo={r} />)
          )}
          {canManage ? <AddRepositoryForm key={projectId} orgId={orgId} projectId={projectId} /> : null}
        </>
      )}
    </div>
  );
}
