import { Link, useNavigate, useParams } from "react-router";
import { Badge, Button, Card, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { ConnectionForm } from "./ConnectionForm";
import {
  useAdapters,
  useConnection,
  useDeleteConnection,
  useTestSavedConnection,
  useUpdateConnection,
} from "./hooks";
import { sameConfig } from "./schemaForm";
import { TestResultView } from "./TestResultView";

export function ConnectionDetailPage() {
  const orgId = useOrgId();
  const { projectId = "", connectionId = "" } = useParams();
  const connection = useConnection(orgId, projectId, connectionId);
  const adapters = useAdapters();
  const update = useUpdateConnection(orgId, projectId, connectionId);
  const remove = useDeleteConnection(orgId, projectId, connectionId);
  const test = useTestSavedConnection(orgId, projectId, connectionId);
  const canManage = useCan(orgId, "connection.manage");
  const canProduction = useCan(orgId, "connection.manage_production");
  const canTest = useCan(orgId, "connection.test");
  const navigate = useNavigate();

  if (connection.isPending || adapters.isPending) return <Spinner />;
  if (connection.isError) return <ErrorBanner message={errorMessage(connection.error)} />;
  if (adapters.isError) return <ErrorBanner message={errorMessage(adapters.error)} />;
  const c = connection.data;
  const adapter = adapters.data.items.find((a) => a.id === c.adapter_id);
  const isProduction = c.environment === "production";
  const editable = canManage && (!isProduction || canProduction);
  const last = c.last_test_result as { error?: { category?: string } } | null;

  return (
    <>
      <PageHeader
        title={c.name}
        description={`${adapter?.display_name ?? c.adapter_id} · ${c.environment}`}
        actions={
          canTest ? (
            <Button onClick={() => test.mutate()} disabled={test.isPending}>
              {test.isPending ? "Testing…" : "Test connection"}
            </Button>
          ) : null
        }
      />
      <div className="mb-6 flex flex-wrap items-center gap-2 text-sm text-slate-400">
        <Badge tone={isProduction ? "amber" : "slate"}>{c.environment}</Badge>
        <span>
          Last test:{" "}
          {c.last_tested_at === null
            ? "never"
            : `${c.last_test_ok ? "succeeded" : `failed (${last?.error?.category ?? "error"})`} at ${new Date(c.last_tested_at).toLocaleString()}`}
        </span>
        <Link
          className="text-sky-300 hover:underline"
          to={`/orgs/${orgId}/explorer?project=${projectId}&connection=${connectionId}`}
        >
          Explore schema
        </Link>
        <Link
          className="text-sky-300 hover:underline"
          to={`/orgs/${orgId}/schemas?project=${projectId}&connection=${connectionId}`}
        >
          Snapshots &amp; diffs
        </Link>
        <span>
          Stored secrets: {c.secret_fields.length > 0 ? c.secret_fields.join(", ") : "none"}
        </span>
      </div>
      {test.error ? <ErrorBanner message={errorMessage(test.error)} /> : null}
      {test.data ? (
        <div className="mb-6">
          <TestResultView result={test.data} />
        </div>
      ) : null}
      <div className="grid gap-6 lg:grid-cols-2">
        <Card className="p-5">
          <h2 className="mb-4 text-sm font-medium text-slate-300">Settings</h2>
          {!adapter?.enabled ? (
            <ErrorBanner
              message={`The ${c.adapter_id} adapter is not available on this server: ${adapter?.disabled_reason ?? adapter?.unavailable_reason ?? "unknown adapter"}`}
            />
          ) : editable ? (
            <ConnectionForm
              adapter={adapter}
              initial={{ name: c.name, environment: c.environment, config: c.config }}
              storedSecrets={c.secret_fields}
              allowProduction={canProduction}
              submitLabel="Save changes"
              submitting={update.isPending}
              submitError={update.error}
              onSubmit={(v) => {
                const configChanged = !sameConfig(v.config, c.config);
                update.mutate({
                  name: v.name,
                  environment: v.environment,
                  config: configChanged ? v.config : undefined,
                  secrets: Object.keys(v.secrets).length > 0 ? v.secrets : undefined,
                });
              }}
            />
          ) : (
            <dl className="space-y-2 text-sm">
              {Object.entries(c.config).map(([k, v]) => (
                <div key={k} className="flex justify-between gap-4">
                  <dt className="text-slate-500">{k}</dt>
                  <dd className="truncate text-slate-200">{String(v)}</dd>
                </div>
              ))}
            </dl>
          )}
          {update.isSuccess ? <p className="mt-3 text-sm text-emerald-300">Saved.</p> : null}
        </Card>
        {editable ? (
          <Card className="h-fit border-rose-500/30 p-5">
            <h2 className="text-sm font-medium text-rose-300">Delete connection</h2>
            <p className="mt-1 text-sm text-slate-400">
              Removes the configuration and its encrypted credentials. Nothing is changed in the
              database itself.
            </p>
            {remove.error ? <ErrorBanner message={errorMessage(remove.error)} /> : null}
            <Button
              variant="danger"
              className="mt-3"
              disabled={remove.isPending}
              onClick={() => {
                if (window.confirm(`Delete connection "${c.name}"?`)) {
                  remove
                    .mutateAsync()
                    .then(() => navigate(`/orgs/${orgId}/connections?project=${projectId}`))
                    .catch(() => {});
                }
              }}
            >
              Delete connection
            </Button>
          </Card>
        ) : null}
      </div>
    </>
  );
}
