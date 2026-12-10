import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import { useAdapters, useConnections, type Adapter } from "./hooks";

const selectClass =
  "rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-sm text-slate-100";

function AdapterCatalogue({ adapters }: { adapters: Adapter[] }) {
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
      {adapters.map((a) => (
        <Card key={a.id} className="p-3">
          <div className="flex items-center justify-between">
            <p className="text-sm font-medium text-slate-100">{a.display_name ?? a.id}</p>
            {a.enabled ? (
              <Badge tone="emerald">available</Badge>
            ) : (
              <Badge>{a.status === "available" ? "disabled" : "unavailable"}</Badge>
            )}
          </div>
          <p className="mt-1 text-xs text-slate-400">
            {a.family?.replace("_", "-")} · {a.driver ? String(a.driver.package) : "no driver"}
          </p>
          <p className="mt-2 text-xs text-slate-500">
            {a.verified_versions.length > 0
              ? `Verified on ${a.verified_versions.join(", ")}`
              : "No conformance evidence recorded for this build."}
          </p>
          {a.disabled_reason || a.unavailable_reason ? (
            <p className="mt-1 text-xs text-amber-300">{a.disabled_reason ?? a.unavailable_reason}</p>
          ) : null}
        </Card>
      ))}
    </div>
  );
}

export function ConnectionsPage() {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const adapters = useAdapters();
  const projectId = params.get("project") ?? projects.data?.items[0]?.id;
  const connections = useConnections(orgId, projectId);
  const canManage = useCan(orgId, "connection.manage");

  if (projects.isPending) return <Spinner />;
  if (projects.isError) return <ErrorBanner message={errorMessage(projects.error)} />;
  const projectList = projects.data.items;

  return (
    <>
      <PageHeader
        title="Database Connections"
        description="Read-only connections to the databases your projects change. Credentials are encrypted at rest and never shown again."
        actions={
          canManage && projectId ? (
            <Link to={`new?project=${projectId}`}>
              <Button>New connection</Button>
            </Link>
          ) : null
        }
      />
      {projectList.length === 0 ? (
        <EmptyState
          title="No projects yet"
          description="Connections belong to a project. Create a project first."
          action={
            <Link to={`/orgs/${orgId}/projects`}>
              <Button variant="secondary">Go to projects</Button>
            </Link>
          }
        />
      ) : (
        <section className="space-y-3">
          <label className="flex items-center gap-2 text-sm text-slate-400">
            Project
            <select
              className={selectClass}
              value={projectId}
              onChange={(e) => setParams({ project: e.target.value })}
            >
              {projectList.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          {connections.isPending ? (
            <Spinner />
          ) : connections.isError ? (
            <ErrorBanner message={errorMessage(connections.error)} />
          ) : connections.data.items.length === 0 ? (
            <EmptyState
              title="No connections in this project"
              description="Add a connection to a development, test or staging database to start."
            />
          ) : (
            <Card>
              <table className="w-full text-left text-sm">
                <thead className="border-b border-slate-800 text-xs uppercase text-slate-500">
                  <tr>
                    <th className="px-4 py-2 font-medium">Name</th>
                    <th className="px-4 py-2 font-medium">Engine</th>
                    <th className="px-4 py-2 font-medium">Environment</th>
                    <th className="px-4 py-2 font-medium">Last test</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-800">
                  {connections.data.items.map((c) => (
                    <tr key={c.id}>
                      <td className="px-4 py-2">
                        <Link
                          className="text-sky-300 hover:underline"
                          to={`/orgs/${orgId}/connections/${c.project_id}/${c.id}`}
                        >
                          {c.name}
                        </Link>
                      </td>
                      <td className="px-4 py-2 text-slate-300">{c.adapter_id}</td>
                      <td className="px-4 py-2">
                        <Badge tone={c.environment === "production" ? "amber" : "slate"}>
                          {c.environment}
                        </Badge>
                      </td>
                      <td className="px-4 py-2 text-slate-400">
                        {c.last_tested_at === null
                          ? "never"
                          : c.last_test_ok
                            ? "succeeded"
                            : "failed"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </Card>
          )}
        </section>
      )}
      <section className="mt-8">
        <h2 className="mb-3 text-sm font-medium text-slate-300">Supported engines</h2>
        {adapters.isPending ? (
          <Spinner />
        ) : adapters.isError ? (
          <ErrorBanner message={errorMessage(adapters.error)} />
        ) : (
          <AdapterCatalogue adapters={adapters.data.items} />
        )}
      </section>
    </>
  );
}
