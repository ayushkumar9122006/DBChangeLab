import clsx from "clsx";
import { Badge, Card } from "../../components/ui";
import type { Capability, ConnectionTest } from "./hooks";

const levelTone = {
  supported: "emerald",
  partial: "amber",
  unknown: "slate",
  unsupported: "slate",
} as const;

export function LevelBadge({ level }: { level: string }) {
  return <Badge tone={levelTone[level as keyof typeof levelTone] ?? "slate"}>{level}</Badge>;
}

export function CapabilityTable({ capabilities }: { capabilities: Capability[] }) {
  return (
    <table className="w-full text-left text-sm">
      <thead className="text-xs uppercase text-slate-500">
        <tr>
          <th className="py-1 pr-3 font-medium">Capability</th>
          <th className="py-1 pr-3 font-medium">Level</th>
          <th className="py-1 font-medium">Notes</th>
        </tr>
      </thead>
      <tbody className="divide-y divide-slate-800">
        {capabilities.map((c) => (
          <tr key={c.key} className="align-top">
            <td className="py-1.5 pr-3 text-slate-200" title={c.description}>
              {c.title}
            </td>
            <td className="py-1.5 pr-3">
              <LevelBadge level={c.level} />
            </td>
            <td className="py-1.5 text-xs text-slate-400">{c.limitations.join(" ")}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface PermissionCheck {
  name: string;
  granted: boolean | null;
  detail: string;
  remediation?: string | null;
}

export function TestResultView({ result }: { result: ConnectionTest }) {
  const server = result.server as { engine?: string; version?: string; flavour?: string } | null;
  const perms = result.permissions as {
    account?: string | null;
    can_write?: boolean | null;
    checks?: PermissionCheck[];
  } | null;
  const error = result.error as { category?: string; message?: string } | null;
  const health = result.health as { latency_ms?: number } | null;
  const warnings = result.warnings ?? [];
  return (
    <Card className="space-y-4 p-4">
      <div aria-live="polite" className="flex items-center gap-2">
        <span
          className={clsx(
            "inline-block h-2.5 w-2.5 rounded-full",
            result.ok ? "bg-emerald-400" : "bg-rose-400",
          )}
        />
        <h3 className="text-sm font-medium text-slate-100">
          {result.ok ? "Connection succeeded" : "Connection failed"}
        </h3>
        <span className="text-xs text-slate-500">{Math.round(result.duration_ms)} ms</span>
      </div>
      {error ? (
        <div role="alert" className="rounded-md border border-rose-500/40 bg-rose-500/10 p-3 text-sm">
          <p className="font-medium text-rose-300">{error.category?.replaceAll("_", " ")}</p>
          <p className="mt-1 break-words text-rose-200/80">{error.message}</p>
        </div>
      ) : null}
      {server ? (
        <dl className="grid grid-cols-2 gap-2 text-sm sm:grid-cols-4">
          <div>
            <dt className="text-xs text-slate-500">Engine</dt>
            <dd className="text-slate-200">{server.engine}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Version</dt>
            <dd className="text-slate-200">{server.version}</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Latency</dt>
            <dd className="text-slate-200">{health?.latency_ms ?? "—"} ms</dd>
          </div>
          <div>
            <dt className="text-xs text-slate-500">Account</dt>
            <dd className="truncate text-slate-200">{perms?.account ?? "—"}</dd>
          </div>
        </dl>
      ) : null}
      {warnings.length > 0 ? (
        <ul className="space-y-1 rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm text-amber-200">
          {warnings.map((w) => (
            <li key={w}>{w}</li>
          ))}
        </ul>
      ) : null}
      {perms?.checks?.length ? (
        <div>
          <h4 className="mb-2 text-xs font-semibold uppercase tracking-wide text-slate-500">
            Permissions
          </h4>
          <ul className="space-y-1.5 text-sm">
            {perms.checks.map((c) => (
              <li key={c.name} className="flex gap-2">
                <span className="w-16 shrink-0">
                  <Badge tone={c.granted === null ? "slate" : c.granted ? "sky" : "slate"}>
                    {c.granted === null ? "unknown" : c.granted ? "yes" : "no"}
                  </Badge>
                </span>
                <span className="text-slate-300">
                  <span className="font-mono text-xs text-slate-400">{c.name}</span> — {c.detail}
                  {c.remediation ? (
                    <span className="block text-xs text-slate-500">{c.remediation}</span>
                  ) : null}
                </span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {result.capabilities?.length ? (
        <details>
          <summary className="cursor-pointer text-xs font-semibold uppercase tracking-wide text-slate-500">
            Effective capabilities for this connection
          </summary>
          <div className="mt-2">
            <CapabilityTable capabilities={result.capabilities} />
          </div>
        </details>
      ) : null}
    </Card>
  );
}
