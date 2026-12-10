import { useState } from "react";
import { useNavigate, useSearchParams } from "react-router";
import clsx from "clsx";
import { Card, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useCan, useOrgId } from "../organizations/hooks";
import { ConnectionForm } from "./ConnectionForm";
import { useAdapters, useCreateConnection, useTestUnsavedConnection } from "./hooks";

export function NewConnectionPage() {
  const orgId = useOrgId();
  const [params] = useSearchParams();
  const projectId = params.get("project") ?? "";
  const adapters = useAdapters();
  const [adapterId, setAdapterId] = useState<string>();
  const create = useCreateConnection(orgId, projectId);
  const test = useTestUnsavedConnection(orgId);
  const allowProduction = useCan(orgId, "connection.manage_production");
  const navigate = useNavigate();

  if (!projectId) return <ErrorBanner message="Choose a project first." />;
  if (adapters.isPending) return <Spinner />;
  if (adapters.isError) return <ErrorBanner message={errorMessage(adapters.error)} />;
  const enabled = adapters.data.items.filter((a) => a.enabled);
  const adapter = enabled.find((a) => a.id === adapterId);

  return (
    <>
      <PageHeader
        title="New database connection"
        description="DBChangeLab opens read-only sessions. Use an account that can only read."
      />
      <div role="radiogroup" aria-label="Engine" className="mb-6 grid gap-2 sm:grid-cols-3 lg:grid-cols-5">
        {enabled.map((a) => (
          <button
            key={a.id}
            type="button"
            role="radio"
            aria-checked={a.id === adapterId}
            onClick={() => {
              setAdapterId(a.id);
              test.reset();
              create.reset();
            }}
            className={clsx(
              "rounded-md border px-3 py-2 text-left text-sm",
              a.id === adapterId
                ? "border-sky-500 bg-sky-500/10 text-sky-200"
                : "border-slate-700 text-slate-300 hover:bg-slate-800",
            )}
          >
            {a.display_name}
            <span className="block text-xs text-slate-500">{a.family?.replace("_", "-")}</span>
          </button>
        ))}
      </div>
      {adapter ? (
        <Card className="max-w-2xl p-5">
          <ConnectionForm
            key={adapter.id}
            adapter={adapter}
            allowProduction={allowProduction}
            submitLabel="Save connection"
            submitting={create.isPending}
            submitError={create.error}
            onSubmit={(v) =>
              create
                .mutateAsync({ adapter_id: adapter.id, ...v })
                .then((c) => navigate(`/orgs/${orgId}/connections/${projectId}/${c.id}`))
                .catch(() => {})
            }
            onTest={(v) =>
              test.mutate({ adapter_id: adapter.id, config: v.config, secrets: v.secrets })
            }
            testing={test.isPending}
            testResult={test.data}
            testError={test.error}
          />
        </Card>
      ) : (
        <p className="text-sm text-slate-400">Choose an engine to configure the connection.</p>
      )}
    </>
  );
}
