import { useEffect, useRef, useState } from "react";
import { Link, Navigate, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import {
  orgFromState,
  useGithubStatus,
  useInstallationRepositories,
  useInstallations,
  useLinkInstallation,
  useStartInstall,
  useUnlinkInstallation,
  type Installation,
} from "./hooks";

function InstallationRepos({ orgId, installation }: { orgId: string; installation: Installation }) {
  const repos = useInstallationRepositories(orgId, installation.id);
  if (repos.isPending) return <Spinner label="Loading repositories" />;
  if (repos.isError) return <ErrorBanner message={errorMessage(repos.error)} />;
  if (repos.data.length === 0) {
    return <p className="text-sm text-slate-400">This installation grants no repositories.</p>;
  }
  return (
    <ul className="space-y-1 text-sm text-slate-300">
      {repos.data.map((r) => (
        <li key={r.full_name} className="flex items-center gap-2">
          <span className="font-mono">{r.full_name}</span>
          {r.private ? <Badge tone="amber">private</Badge> : <Badge>public</Badge>}
          <span className="text-xs text-slate-500">default branch {r.default_branch}</span>
        </li>
      ))}
    </ul>
  );
}

function InstallationRow({ orgId, installation }: { orgId: string; installation: Installation }) {
  const [open, setOpen] = useState(false);
  const canManage = useCan(orgId, "github.manage");
  const canListRepos = useCan(orgId, "repository.manage");
  const unlink = useUnlinkInstallation(orgId);
  return (
    <li className="space-y-3 border-t border-slate-800 py-3 first:border-t-0">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <p className="text-sm font-medium text-slate-100">
            {installation.account_login}{" "}
            <span className="text-xs font-normal text-slate-500">
              ({installation.account_type}, installation #{installation.installation_id})
            </span>
          </p>
          <p className="flex flex-wrap gap-1.5 text-xs text-slate-400">
            Repositories: {installation.repository_selection} · Permissions:
            {Object.entries(installation.permissions).map(([k, v]) => (
              <Badge key={k}>
                {k}: {v}
              </Badge>
            ))}
          </p>
        </div>
        <div className="flex gap-2">
          {canListRepos ? (
            <Button variant="secondary" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
              {open ? "Hide repositories" : "Show repositories"}
            </Button>
          ) : null}
          {canManage ? (
            <Button
              variant="danger"
              disabled={unlink.isPending}
              onClick={() => {
                if (window.confirm(`Unlink ${installation.account_login}? Repositories using it can no longer be scanned.`)) {
                  unlink.mutate(installation.id);
                }
              }}
            >
              Unlink
            </Button>
          ) : null}
        </div>
      </div>
      {open ? <InstallationRepos orgId={orgId} installation={installation} /> : null}
      {unlink.error ? <ErrorBanner message={errorMessage(unlink.error)} /> : null}
    </li>
  );
}

export function GithubPage() {
  const orgId = useOrgId();
  const [params] = useSearchParams();
  const status = useGithubStatus(orgId);
  const installations = useInstallations(orgId, status.data?.app_configured ?? false);
  const install = useStartInstall(orgId);
  const canManage = useCan(orgId, "github.manage");

  return (
    <div className="space-y-6">
      <PageHeader
        title="GitHub Integration"
        description="Repository access for source analysis. DBChangeLab only reads code: it never writes to repositories."
      />
      {params.get("linked") ? (
        <p role="status" className="rounded-md border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-300">
          The GitHub installation was linked to this organization.
        </p>
      ) : null}

      <Card className="space-y-2 p-4">
        <h2 className="text-sm font-semibold text-slate-100">Public repositories</h2>
        <p className="text-sm text-slate-400">
          Public repositories can be added to a project and scanned without any GitHub setup. They
          are fetched anonymously, so GitHub's unauthenticated rate limits apply.
        </p>
        <Link to={`/orgs/${orgId}/source`} className="text-sm text-sky-400 hover:underline">
          Go to Source Analysis →
        </Link>
      </Card>

      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-slate-100">GitHub App (private repositories)</h2>
          {status.data?.app_configured && canManage ? (
            <Button
              disabled={install.isPending}
              onClick={() =>
                install.mutate(undefined, { onSuccess: ({ url }) => window.location.assign(url) })
              }
            >
              Install on GitHub
            </Button>
          ) : null}
        </div>
        <ul className="list-disc space-y-1 pl-5 text-sm text-slate-400">
          <li>
            Each scan uses a short-lived installation token limited to <code>contents: read</code>{" "}
            and <code>metadata: read</code> on the one repository being scanned. Tokens are never stored.
          </li>
          <li>
            Code is downloaded to a temporary directory, analysed, and deleted. Files that look like
            secrets (<code>.env</code>, keys, credentials) are skipped unread.
          </li>
          <li>
            Only findings are stored: paths, line numbers, symbols and hashes. SQL text is stored only
            when a repository opts in.
          </li>
        </ul>
        {status.isPending ? (
          <Spinner />
        ) : status.isError ? (
          <ErrorBanner message={errorMessage(status.error)} />
        ) : !status.data.app_configured ? (
          <EmptyState
            title="No GitHub App is configured on this server"
            description="Private repositories need a GitHub App. An operator registers one and sets the DBCL_GITHUB_APP_* settings (see docs/configuration.md). Public repositories work without it."
          />
        ) : installations.isPending ? (
          <Spinner />
        ) : installations.isError ? (
          <ErrorBanner message={errorMessage(installations.error)} />
        ) : installations.data.length === 0 ? (
          <EmptyState
            title="No installations linked"
            description={`Install the ${status.data.app_slug ?? "DBChangeLab"} app on a GitHub account or organization and choose the repositories it may read.`}
          />
        ) : (
          <ul>
            {installations.data.map((i) => (
              <InstallationRow key={i.id} orgId={orgId} installation={i} />
            ))}
          </ul>
        )}
        {install.error ? <ErrorBanner message={errorMessage(install.error)} /> : null}
      </Card>
    </div>
  );
}

/**
 * GitHub returns here after an installation (the App's "Setup URL"). The query carries
 * ``installation_id``, ``code`` and ``state``; the server verifies all three.
 */
export function GithubSetupPage() {
  const [params] = useSearchParams();
  const state = params.get("state") ?? "";
  const code = params.get("code") ?? "";
  const installationId = Number(params.get("installation_id"));
  const orgId = orgFromState(state);
  const link = useLinkInstallation(orgId ?? "");
  const sent = useRef(false);
  const valid = Boolean(orgId && code && installationId > 0);

  useEffect(() => {
    if (!valid || sent.current) return;
    sent.current = true;
    link.mutate({ installation_id: installationId, code, state });
  }, [valid, link, installationId, code, state]);

  if (link.isSuccess && orgId) return <Navigate to={`/orgs/${orgId}/github?linked=1`} replace />;
  return (
    <div className="mx-auto max-w-lg space-y-4 p-8">
      <h1 className="text-lg font-semibold text-slate-100">Linking GitHub installation</h1>
      {!valid ? (
        <ErrorBanner message="This page was opened without a valid GitHub installation response. Start the installation again from GitHub Integration." />
      ) : link.isError ? (
        <>
          <ErrorBanner message={errorMessage(link.error)} />
          <Link to={`/orgs/${orgId}/github`} className="text-sm text-sky-400 hover:underline">
            Back to GitHub Integration
          </Link>
        </>
      ) : (
        <Spinner label="Verifying the installation with GitHub" />
      )}
    </div>
  );
}
