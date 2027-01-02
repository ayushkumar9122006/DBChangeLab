import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useAdapters, useConnections, type Connection } from "../connections/hooks";
import { useCan, useOrgId } from "../organizations/hooks";
import { useProjects } from "../projects/hooks";
import {
  isActive,
  shortHash,
  useCancelJob,
  useCaptureSnapshot,
  useLatestJob,
  useSchedule,
  type Schedule,
  type ScheduleRequest,
  type Snapshot,
} from "./hooks";

export const selectClass =
  "rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-sm text-slate-100";

export interface Selection {
  orgId: string;
  projectId: string;
  connection: Connection;
}

/**
 * Project and connection pickers kept in the URL (``?project=&connection=``), so a
 * view can be linked and reloaded. Renders ``children`` once a connection is chosen.
 */
export function ConnectionScope({ children }: { children: (s: Selection) => React.ReactNode }) {
  const orgId = useOrgId();
  const [params, setParams] = useSearchParams();
  const projects = useProjects(orgId);
  const projectId = params.get("project") ?? projects.data?.items[0]?.id ?? "";
  const connections = useConnections(orgId, projectId || undefined);
  const list = connections.data?.items ?? [];
  const connection = list.find((c) => c.id === params.get("connection")) ?? list[0];

  if (projects.isPending) return <Spinner />;
  if (projects.isError) return <ErrorBanner message={errorMessage(projects.error)} />;
  if (projects.data.items.length === 0) {
    return (
      <EmptyState
        title="No projects yet"
        description="Snapshots belong to a project's connections. Create a project first."
        action={
          <Link to={`/orgs/${orgId}/projects`}>
            <Button variant="secondary">Go to projects</Button>
          </Link>
        }
      />
    );
  }
  return (
    <>
      <div className="mb-5 flex flex-wrap items-center gap-4">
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
        {list.length > 0 ? (
          <label className="flex items-center gap-2 text-sm text-slate-400">
            Connection
            <select
              className={selectClass}
              value={connection?.id}
              onChange={(e) => setParams({ project: projectId, connection: e.target.value })}
            >
              {list.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name} ({c.adapter_id}, {c.environment})
                </option>
              ))}
            </select>
          </label>
        ) : null}
      </div>
      {connections.isPending ? (
        <Spinner />
      ) : connections.isError ? (
        <ErrorBanner message={errorMessage(connections.error)} />
      ) : connection === undefined ? (
        <EmptyState
          title="No connections in this project"
          description="Add a connection first; its metadata can then be discovered and snapshotted."
          action={
            <Link to={`/orgs/${orgId}/connections/new?project=${projectId}`}>
              <Button variant="secondary">New connection</Button>
            </Link>
          }
        />
      ) : (
        children({ orgId, projectId, connection })
      )}
    </>
  );
}

/** Capture button plus the progress, outcome and cancellation of the latest job. */
export function CapturePanel({ orgId, projectId, connection }: Selection) {
  const adapters = useAdapters();
  const job = useLatestJob(orgId, projectId, connection.id);
  const capture = useCaptureSnapshot(orgId, projectId, connection.id);
  const cancel = useCancelJob(orgId);
  const canCapture = useCan(orgId, "schema.snapshot");
  const adapter = adapters.data?.items.find((a) => a.id === connection.adapter_id);
  const discovery = adapter?.capabilities.find((c) => c.key === "metadata.discovery");
  const current = job.data ?? undefined;
  const running = isActive(current);

  if (discovery && discovery.level === "unsupported") {
    return (
      <p className="text-sm text-slate-400">
        The {connection.adapter_id} adapter does not support metadata discovery.
      </p>
    );
  }
  return (
    <Card className="p-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="text-sm text-slate-300">
          {running && current ? (
            <div className="space-y-1.5">
              <p>
                Capturing snapshot · {current.progress_message ?? current.status} (
                {Math.round(current.progress * 100)}%)
              </p>
              <div
                className="h-1.5 w-64 overflow-hidden rounded bg-slate-800"
                role="progressbar"
                aria-valuenow={Math.round(current.progress * 100)}
                aria-valuemin={0}
                aria-valuemax={100}
              >
                <div className="h-full bg-sky-500" style={{ width: `${current.progress * 100}%` }} />
              </div>
            </div>
          ) : current ? (
            <JobOutcome job={current} />
          ) : (
            <p className="text-slate-400">No snapshot has been captured for this connection yet.</p>
          )}
        </div>
        <div className="flex gap-2">
          {running && current && canCapture ? (
            <Button
              variant="secondary"
              disabled={cancel.isPending || current.cancel_requested}
              onClick={() => cancel.mutate(current.id)}
            >
              {current.cancel_requested ? "Cancelling…" : "Cancel"}
            </Button>
          ) : null}
          {canCapture ? (
            <Button disabled={running || capture.isPending} onClick={() => capture.mutate(undefined)}>
              Capture snapshot
            </Button>
          ) : null}
        </div>
      </div>
      <SchedulePicker
        orgId={orgId}
        projectId={projectId}
        connection={connection}
        canChange={canCapture}
      />
      {capture.error ? (
        <div className="mt-3">
          <ErrorBanner message={errorMessage(capture.error)} />
        </div>
      ) : null}
    </Card>
  );
}

const INTERVALS: [number, string][] = [
  [1, "Every hour"],
  [6, "Every 6 hours"],
  [24, "Every day"],
  [168, "Every week"],
];

function SchedulePicker({
  orgId,
  projectId,
  connection,
  canChange,
}: Selection & { canChange: boolean }) {
  const { query, save } = useSchedule(orgId, projectId, connection.id);
  const hours = query.data?.interval_hours;
  const known = hours === undefined || INTERVALS.some(([h]) => h === hours);
  return (
    <div className="mt-3 border-t border-slate-800 pt-3">
      <label className="flex flex-wrap items-center gap-2 text-sm text-slate-400">
        Automatic snapshots
        <select
          className={selectClass}
          value={hours ?? ""}
          disabled={!canChange || query.isPending || save.isPending}
          onChange={(e) =>
            save.mutate(
              e.target.value === ""
                ? null
                : {
                    interval_hours: Number(e.target.value),
                    alert_email: query.data?.alert_email ?? false,
                    keep_versions: query.data?.keep_versions ?? null,
                  },
            )
          }
        >
          <option value="">Off</option>
          {INTERVALS.map(([h, label]) => (
            <option key={h} value={h}>
              {label}
            </option>
          ))}
          {known ? null : <option value={hours}>Every {hours} hours</option>}
        </select>
        <span className="text-xs text-slate-500">
          A new version is kept only when the schema changed.
        </span>
      </label>
      {query.data ? (
        <AlertSettings
          key={`${query.data.webhook_host}-${query.data.alert_email}-${query.data.keep_versions}`}
          schedule={query.data}
          canChange={canChange}
          saving={save.isPending}
          onSave={(body) => save.mutate(body)}
        />
      ) : null}
      {save.error || query.error ? (
        <div className="mt-2">
          <ErrorBanner message={errorMessage(save.error ?? query.error)} />
        </div>
      ) : null}
    </div>
  );
}

function AlertSettings({
  schedule,
  canChange,
  saving,
  onSave,
}: {
  schedule: Schedule;
  canChange: boolean;
  saving: boolean;
  onSave: (body: ScheduleRequest) => void;
}) {
  const [email, setEmail] = useState(schedule.alert_email);
  const [webhook, setWebhook] = useState("");
  const [keep, setKeep] = useState(schedule.keep_versions?.toString() ?? "");
  const submit = (webhookUrl: string | undefined) =>
    onSave({
      interval_hours: schedule.interval_hours,
      alert_email: email,
      webhook_url: webhookUrl,
      keep_versions: keep === "" ? null : Number(keep),
    });
  const last = schedule.last_alert_at ? new Date(schedule.last_alert_at).toLocaleString() : null;
  return (
    <details className="mt-3 text-sm text-slate-400">
      <summary className="cursor-pointer">
        Alerts and retention
        <span className="ml-2 text-xs text-slate-500">
          {[
            schedule.webhook_host ? `webhook to ${schedule.webhook_host}` : null,
            schedule.alert_email ? "email" : null,
            schedule.keep_versions ? `keeps ${schedule.keep_versions} versions` : null,
          ]
            .filter(Boolean)
            .join(" · ") || "no alerts"}
        </span>
      </summary>
      <form
        className="mt-3 space-y-3"
        onSubmit={(e) => {
          e.preventDefault();
          submit(webhook || undefined);
        }}
      >
        <label className="block">
          Webhook address for schema changes
          <input
            type="url"
            className={`${selectClass} mt-1 w-full`}
            placeholder={schedule.webhook_host ? "Leave empty to keep the current one" : "https://"}
            value={webhook}
            disabled={!canChange}
            onChange={(e) => setWebhook(e.target.value)}
          />
          <span className="text-xs text-slate-500">
            Slack-compatible. Stored encrypted and never shown again.
          </span>
        </label>
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={email}
            disabled={!canChange || !schedule.email_available}
            onChange={(e) => setEmail(e.target.checked)}
          />
          Email me
          {schedule.email_available ? null : (
            <span className="text-xs text-slate-500">(email is not set up on this server)</span>
          )}
        </label>
        <label className="flex flex-wrap items-center gap-2">
          Versions to keep
          <input
            type="number"
            min={2}
            max={1000}
            className={`${selectClass} w-24`}
            placeholder="all"
            value={keep}
            disabled={!canChange}
            onChange={(e) => setKeep(e.target.value)}
          />
          <span className="text-xs text-slate-500">
            Older ones are deleted, except those an analysis was made from.
          </span>
        </label>
        {last ? (
          <p className="text-xs">
            Last alert {last}
            {schedule.last_alert_error ? (
              <span className="text-amber-300">: the webhook {schedule.last_alert_error}</span>
            ) : null}
          </p>
        ) : null}
        {canChange ? (
          <div className="flex gap-2">
            <Button type="submit" variant="secondary" disabled={saving}>
              Save alerts
            </Button>
            {schedule.webhook_host ? (
              <Button type="button" variant="ghost" disabled={saving} onClick={() => submit("")}>
                Remove webhook
              </Button>
            ) : null}
          </div>
        ) : null}
      </form>
    </details>
  );
}

function JobOutcome({ job }: { job: NonNullable<ReturnType<typeof useLatestJob>["data"]> }) {
  const when = job.finished_at ? new Date(job.finished_at).toLocaleString() : "";
  if (job.status === "succeeded") {
    const r = job.result as {
      version?: number;
      object_count?: number;
      unchanged?: boolean;
    } | null;
    if (r?.unchanged) {
      return (
        <p>
          <Badge tone="emerald">succeeded</Badge> No change since snapshot v{r.version}, checked{" "}
          {when}.
        </p>
      );
    }
    return (
      <p>
        <Badge tone="emerald">succeeded</Badge> Snapshot v{r?.version} with {r?.object_count}{" "}
        objects captured {when}.
      </p>
    );
  }
  const error = job.error as { category?: string; message?: string } | null;
  return (
    <p>
      <Badge tone="amber">{job.status}</Badge>{" "}
      {job.status === "failed"
        ? `Last capture failed after ${job.attempts} attempt(s): ${error?.category ?? "error"} — ${error?.message ?? ""}`
        : `Last capture was cancelled ${when}.`}
    </p>
  );
}

export function SnapshotFacts({ snapshot }: { snapshot: Snapshot }) {
  const kinds = Object.entries(snapshot.kinds).sort((a, b) => b[1] - a[1]);
  return (
    <div className="space-y-3 text-sm">
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-slate-500">Engine</dt>
        <dd className="text-slate-200">
          {snapshot.engine} {snapshot.server_version}
        </dd>
        <dt className="text-slate-500">Fingerprint</dt>
        <dd className="font-mono text-xs text-slate-200" title={snapshot.fingerprint}>
          {shortHash(snapshot.fingerprint)}… ({snapshot.fingerprint_algorithm})
        </dd>
        <dt className="text-slate-500">Captured</dt>
        <dd className="text-slate-200">
          {new Date(snapshot.created_at).toLocaleString()} in{" "}
          {(snapshot.duration_ms / 1000).toFixed(1)} s
        </dd>
        <dt className="text-slate-500">Objects</dt>
        <dd className="text-slate-200">
          {snapshot.object_count}
          {snapshot.complete ? "" : " (incomplete: object limit reached)"}
        </dd>
      </dl>
      <div className="flex flex-wrap gap-1.5">
        {kinds.map(([kind, n]) => (
          <Badge key={kind}>
            {kind} {n}
          </Badge>
        ))}
      </div>
      {snapshot.limitations.length > 0 ? (
        <div>
          <p className="text-xs font-medium uppercase text-amber-300">Limitations</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-slate-400">
            {snapshot.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {snapshot.warnings.length > 0 ? (
        <div>
          <p className="text-xs font-medium uppercase text-amber-300">Warnings</p>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-xs text-slate-400">
            {snapshot.warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

export function JsonView({ value }: { value: unknown }) {
  return (
    <pre className="max-h-96 overflow-auto rounded bg-slate-950 p-3 text-xs text-slate-300">
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}
