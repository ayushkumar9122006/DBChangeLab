import clsx from "clsx";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { Badge, Button, Card, EmptyState, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useConnections } from "../connections/hooks";
import { useCan } from "../organizations/hooks";
import { CapturePanel, ConnectionScope, selectClass, type Selection } from "./components";
import {
  shortHash,
  useDeleteSnapshot,
  useDiff,
  useSnapshots,
  type Diff,
  type ObjectChange,
  type Snapshot,
} from "./hooks";

const CHANGE_TONE = { added: "emerald", removed: "amber", modified: "sky" } as const;

function History({
  orgId,
  projectId,
  connectionId,
  snapshots,
}: {
  orgId: string;
  projectId: string;
  connectionId: string;
  snapshots: Snapshot[];
}) {
  const canDelete = useCan(orgId, "schema.delete");
  const remove = useDeleteSnapshot(orgId, projectId, connectionId);
  return (
    <Card>
      {remove.error ? <ErrorBanner message={errorMessage(remove.error)} /> : null}
      <table className="w-full text-left text-sm">
        <thead className="border-b border-slate-800 text-xs uppercase text-slate-500">
          <tr>
            <th className="px-4 py-2 font-medium">Version</th>
            <th className="px-4 py-2 font-medium">Captured</th>
            <th className="px-4 py-2 font-medium">Fingerprint</th>
            <th className="px-4 py-2 font-medium">Objects</th>
            <th className="px-4 py-2 font-medium">vs previous</th>
            <th className="px-4 py-2" />
          </tr>
        </thead>
        <tbody className="divide-y divide-slate-800">
          {snapshots.map((s, i) => {
            const previous = snapshots[i + 1];
            return (
              <tr key={s.id}>
                <td className="px-4 py-2 text-slate-200">v{s.version}</td>
                <td className="px-4 py-2 text-slate-400">{new Date(s.created_at).toLocaleString()}</td>
                <td className="px-4 py-2 font-mono text-xs text-slate-300" title={s.fingerprint}>
                  {shortHash(s.fingerprint)}
                </td>
                <td className="px-4 py-2 text-slate-300">
                  {s.object_count}
                  {s.complete ? null : (
                    <span className="ml-2">
                      <Badge tone="amber">incomplete</Badge>
                    </span>
                  )}
                </td>
                <td className="px-4 py-2">
                  {previous === undefined ? (
                    <span className="text-slate-500">first</span>
                  ) : previous.fingerprint === s.fingerprint ? (
                    <Badge>unchanged</Badge>
                  ) : (
                    <Badge tone="sky">changed</Badge>
                  )}
                </td>
                <td className="px-4 py-2 text-right">
                  <Link
                    className="text-xs text-sky-300 hover:underline"
                    to={`/orgs/${orgId}/explorer?project=${projectId}&connection=${connectionId}&snapshot=${s.id}`}
                  >
                    Explore
                  </Link>
                  <a
                    className="ml-3 text-xs text-sky-300 hover:underline"
                    href={`/api/v1/organizations/${orgId}/projects/${projectId}/snapshots/${s.id}/export`}
                  >
                    Export
                  </a>
                  {canDelete ? (
                    <Button
                      variant="ghost"
                      className="ml-2 text-xs"
                      disabled={remove.isPending}
                      onClick={() => {
                        if (window.confirm(`Delete snapshot v${s.version}?`)) remove.mutate(s.id);
                      }}
                    >
                      Delete
                    </Button>
                  ) : null}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </Card>
  );
}

function formatValue(present: boolean, value: unknown): string {
  if (!present) return "(absent)";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function ChangeRow({ change }: { change: ObjectChange }) {
  const [open, setOpen] = useState(false);
  return (
    <li className="py-2">
      <button
        type="button"
        className="flex w-full items-center gap-2 text-left text-sm"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
      >
        <Badge tone={CHANGE_TONE[change.change as keyof typeof CHANGE_TONE] ?? "slate"}>
          {change.change}
        </Badge>
        <span className="text-slate-500">{change.kind}</span>
        <span className="text-slate-200">{change.path.join(".")}</span>
        {change.structural ? null : <Badge>non-structural</Badge>}
        {change.origin === "inferred" ? <Badge tone="sky">inferred</Badge> : null}
        {change.attributes.length > 0 ? (
          <span className="ml-auto text-xs text-slate-500">
            {change.attributes.length} attribute{change.attributes.length === 1 ? "" : "s"}
          </span>
        ) : null}
      </button>
      {open && change.attributes.length > 0 ? (
        <table className="mt-2 w-full text-left text-xs">
          <thead className="text-slate-500">
            <tr>
              <th className="px-2 py-1 font-medium">Attribute</th>
              <th className="px-2 py-1 font-medium">Before</th>
              <th className="px-2 py-1 font-medium">After</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800 font-mono">
            {change.attributes.map((a) => (
              <tr key={`${a.section}.${a.attribute}`}>
                <td className="px-2 py-1 text-slate-400">
                  {a.section}.{a.attribute}
                </td>
                <td className="max-w-xs break-all px-2 py-1 text-rose-300">
                  {formatValue(a.before_present, a.before)}
                </td>
                <td className="max-w-xs break-all px-2 py-1 text-emerald-300">
                  {formatValue(a.after_present, a.after)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : null}
    </li>
  );
}

function DiffView({ diff }: { diff: Diff }) {
  const [filter, setFilter] = useState<"all" | "added" | "removed" | "modified">("all");
  const [structuralOnly, setStructuralOnly] = useState(false);
  if (diff.same_fingerprint && diff.total_changes === 0) {
    return (
      <p className="text-sm text-emerald-300">
        Identical schemas: both snapshots have the same fingerprint and no differences.
      </p>
    );
  }
  const changes = diff.changes.filter(
    (c) => (filter === "all" || c.change === filter) && (!structuralOnly || c.structural),
  );
  const s = diff.summary;
  return (
    <div className="space-y-4">
      {!diff.comparable ? (
        <ErrorBanner message="At least one snapshot is incomplete (object limit reached); objects missing from it appear as removed or added." />
      ) : null}
      {diff.same_fingerprint ? (
        <p className="text-sm text-slate-400">
          Same fingerprint: the definitions are identical; only details such as comments or owners
          differ.
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2 text-sm" aria-label="Diff summary">
        <Badge tone="emerald">{s.added} added</Badge>
        <Badge tone="amber">{s.removed} removed</Badge>
        <Badge tone="sky">{s.modified} modified</Badge>
        <Badge>{s.structural} structural</Badge>
      </div>
      <div className="flex flex-wrap gap-1.5 text-xs text-slate-400">
        {Object.entries(s.by_kind).map(([kind, counts]) => (
          <span key={kind} className="rounded border border-slate-800 px-1.5 py-0.5">
            {kind}:{" "}
            {Object.entries(counts)
              .map(([c, n]) => `${n} ${c}`)
              .join(", ")}
          </span>
        ))}
      </div>
      {diff.possible_renames.length > 0 ? (
        <div className="rounded border border-slate-800 p-3 text-sm">
          <p className="text-slate-300">Possibly renamed</p>
          <p className="text-xs text-slate-500">
            Same place and definition, different name. A guess: both are still listed as removed and
            added.
          </p>
          <ul className="mt-1 space-y-0.5 text-slate-300" aria-label="Possible renames">
            {diff.possible_renames.map((r) => (
              <li key={r.before_key}>
                <span className="text-slate-500">{r.kind}</span> {r.before_path.join(".")} →{" "}
                {r.after_path.join(".")}
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="flex flex-wrap items-center gap-3 text-sm">
        {(["all", "added", "removed", "modified"] as const).map((f) => (
          <button
            key={f}
            type="button"
            className={clsx(
              "rounded px-2 py-0.5",
              filter === f ? "bg-slate-700 text-slate-100" : "text-slate-400 hover:bg-slate-800",
            )}
            aria-pressed={filter === f}
            onClick={() => setFilter(f)}
          >
            {f}
          </button>
        ))}
        <label className="flex items-center gap-1.5 text-slate-400">
          <input
            type="checkbox"
            checked={structuralOnly}
            onChange={(e) => setStructuralOnly(e.target.checked)}
          />
          Structural only
        </label>
      </div>
      {diff.truncated ? (
        <p className="text-xs text-amber-300">
          Showing {diff.changes.length} of {diff.total_changes} changes.
        </p>
      ) : null}
      <ul className="divide-y divide-slate-800" aria-label="Changes">
        {changes.map((c) => (
          <ChangeRow key={c.key} change={c} />
        ))}
      </ul>
    </div>
  );
}

function Compare({ orgId, projectId, connection, snapshots }: Selection & { snapshots: Snapshot[] }) {
  const [params, setParams] = useSearchParams();
  const connections = useConnections(orgId, projectId);
  const sameEngine = (connections.data?.items ?? []).filter(
    (c) => c.adapter_id === connection.adapter_id,
  );
  const baseConnectionId = params.get("base_connection") ?? connection.id;
  const baseSnapshots = useSnapshots(orgId, projectId, baseConnectionId);
  const baseList = baseConnectionId === connection.id ? snapshots : (baseSnapshots.data?.items ?? []);
  const target = snapshots.find((s) => s.id === params.get("target")) ?? snapshots[0];
  const base =
    baseList.find((s) => s.id === params.get("base")) ??
    (baseConnectionId === connection.id ? snapshots[1] : baseList[0]);
  const diff = useDiff(orgId, projectId, base?.id, target?.id);

  const update = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    next.set("project", projectId);
    next.set("connection", connection.id);
    for (const [k, v] of Object.entries(changes)) {
      if (v === null) next.delete(k);
      else next.set(k, v);
    }
    setParams(next);
  };

  return (
    <Card className="p-5">
      <h2 className="mb-3 text-sm font-medium text-slate-300">Compare snapshots</h2>
      <div className="mb-4 flex flex-wrap items-center gap-4 text-sm text-slate-400">
        <label className="flex items-center gap-2">
          Base connection
          <select
            className={selectClass}
            value={baseConnectionId}
            onChange={(e) => update({ base_connection: e.target.value, base: null })}
          >
            {sameEngine.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.environment})
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2">
          Base
          <select
            className={selectClass}
            value={base?.id ?? ""}
            onChange={(e) => update({ base: e.target.value })}
          >
            {base === undefined ? <option value="">—</option> : null}
            {baseList.map((s) => (
              <option key={s.id} value={s.id}>
                v{s.version} · {shortHash(s.fingerprint)}
              </option>
            ))}
          </select>
        </label>
        <span aria-hidden>→</span>
        <label className="flex items-center gap-2">
          Target
          <select
            className={selectClass}
            value={target?.id ?? ""}
            onChange={(e) => update({ target: e.target.value })}
          >
            {snapshots.map((s) => (
              <option key={s.id} value={s.id}>
                v{s.version} · {shortHash(s.fingerprint)}
              </option>
            ))}
          </select>
        </label>
      </div>
      {base === undefined || target === undefined ? (
        <p className="text-sm text-slate-500">
          Two snapshots are needed for a comparison. Capture another snapshot after the schema
          changes, or choose another connection of the same engine as the base.
        </p>
      ) : base.id === target.id ? (
        <p className="text-sm text-slate-500">Choose two different snapshots.</p>
      ) : diff.isPending ? (
        <Spinner label="Comparing" />
      ) : diff.isError ? (
        <ErrorBanner message={errorMessage(diff.error)} />
      ) : (
        <DiffView diff={diff.data} />
      )}
    </Card>
  );
}

function Intelligence(selection: Selection) {
  const { orgId, projectId, connection } = selection;
  const snapshots = useSnapshots(orgId, projectId, connection.id);
  return (
    <div className="space-y-5">
      <CapturePanel {...selection} />
      {snapshots.isPending ? (
        <Spinner />
      ) : snapshots.isError ? (
        <ErrorBanner message={errorMessage(snapshots.error)} />
      ) : snapshots.data.items.length === 0 ? (
        <EmptyState
          title="No snapshots yet"
          description="Capture a snapshot to start the schema history of this connection."
        />
      ) : (
        <>
          <History
            orgId={orgId}
            projectId={projectId}
            connectionId={connection.id}
            snapshots={snapshots.data.items}
          />
          <Compare {...selection} snapshots={snapshots.data.items} />
        </>
      )}
    </div>
  );
}

export function SchemaIntelligencePage() {
  return (
    <>
      <PageHeader
        title="Schema Intelligence"
        description="Versioned schema snapshots, fingerprints and structural diffs, per connection or across environments of the same engine."
      />
      <ConnectionScope>{(s) => <Intelligence {...s} />}</ConnectionScope>
    </>
  );
}
