import { Link } from "react-router";
import { Card, EmptyState, PageHeader } from "../../components/ui";
import { useOrganization, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";

/**
 * Only real data is shown. Panels for capabilities that do not exist yet say so
 * instead of showing placeholder numbers.
 */
export function OverviewPage() {
  const orgId = useOrgId();
  const org = useOrganization(orgId);
  const projects = useProjects(orgId);
  const projectCount = projects.data?.items.length ?? 0;

  return (
    <>
      <PageHeader
        title={org.data?.name ?? "Overview"}
        description={`Your role: ${org.data?.role ?? "—"}`}
      />
      <div className="grid gap-4 md:grid-cols-2">
        <Card className="p-4">
          <h2 className="text-sm font-medium text-slate-300">Projects</h2>
          {projects.isPending ? (
            <p className="mt-2 text-sm text-slate-500">Loading…</p>
          ) : projectCount === 0 ? (
            <p className="mt-2 text-sm text-slate-400">
              No projects yet.{" "}
              <Link className="text-sky-400 hover:underline" to={`/orgs/${orgId}/projects`}>
                Create one
              </Link>
              .
            </p>
          ) : (
            <p className="mt-2 text-2xl font-semibold text-slate-100">
              {projectCount}
              {projects.data?.next_cursor ? "+" : ""}
            </p>
          )}
        </Card>
        <Card className="p-4">
          <h2 className="text-sm font-medium text-slate-300">Databases and schemas</h2>
          <p className="mt-2 text-sm text-slate-400">
            Connections, metadata snapshots and schema diffs are kept per project.
          </p>
          <div className="mt-2 flex flex-wrap gap-3 text-sm">
            <Link className="text-sky-400 hover:underline" to={`/orgs/${orgId}/connections`}>
              Connections
            </Link>
            <Link className="text-sky-400 hover:underline" to={`/orgs/${orgId}/explorer`}>
              Database Explorer
            </Link>
            <Link className="text-sky-400 hover:underline" to={`/orgs/${orgId}/schemas`}>
              Schema Intelligence
            </Link>
          </div>
        </Card>
      </div>
      <div className="mt-6">
        <EmptyState
          title="Change analyses"
          description="Run and review migration analyses in the Change Impact Lab, per project. Experiments and Change Passports will appear here once those capabilities are implemented."
        />
      </div>
    </>
  );
}
