import clsx from "clsx";
import { useState } from "react";
import { Badge, Card, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useAdapters, type Adapter, type Capability } from "../connections/hooks";

const LEVEL: Record<string, { label: string; className: string }> = {
  supported: { label: "Supported", className: "bg-emerald-500/15 text-emerald-300" },
  partial: { label: "Partial", className: "bg-amber-500/15 text-amber-300" },
  unsupported: { label: "Unsupported", className: "bg-slate-800 text-slate-500" },
};

interface Selected {
  adapter: Adapter;
  capability: Capability;
}

function Cell({ capability, onSelect, selected }: { capability: Capability; onSelect: () => void; selected: boolean }) {
  const level = LEVEL[capability.level] ?? { label: capability.level, className: "" };
  const planned = capability.planned_phase !== null && capability.planned_phase !== undefined;
  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={selected}
      className={clsx(
        "w-full rounded px-2 py-1 text-left text-xs",
        level.className,
        selected && "ring-1 ring-sky-400",
      )}
    >
      {planned ? `Planned · P${capability.planned_phase}` : level.label}
      {capability.limitations.length > 0 || capability.conditions.length > 0 ? " *" : ""}
      {(capability.verified_on ?? []).length > 0 ? (
        <span className="block text-[10px] text-slate-400">✓ {(capability.verified_on ?? []).join(", ")}</span>
      ) : null}
    </button>
  );
}

function Detail({ adapter, capability }: Selected) {
  return (
    <Card className="p-5 text-sm">
      <h2 className="text-base font-medium text-slate-100">
        {adapter.display_name ?? adapter.id} · {capability.title}
      </h2>
      <p className="mt-1 text-slate-400">{capability.description}</p>
      <dl className="mt-3 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        <dt className="text-slate-500">Declared level</dt>
        <dd className="text-slate-200">{capability.level}</dd>
        <dt className="text-slate-500">Level confirmed by conformance tests on</dt>
        <dd className="text-slate-200">
          {(capability.verified_on ?? []).length > 0
            ? (capability.verified_on ?? []).join(", ")
            : "not confirmed by the conformance suite for this build"}
        </dd>
        {capability.planned_phase !== null && capability.planned_phase !== undefined ? (
          <>
            <dt className="text-slate-500">Roadmap</dt>
            <dd className="text-slate-200">Planned for phase {capability.planned_phase}</dd>
          </>
        ) : null}
      </dl>
      {capability.limitations.length > 0 ? (
        <>
          <h3 className="mt-3 text-xs font-medium uppercase text-amber-300">Limitations</h3>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-slate-400">
            {capability.limitations.map((l) => (
              <li key={l}>{l}</li>
            ))}
          </ul>
        </>
      ) : null}
      {capability.conditions.length > 0 ? (
        <>
          <h3 className="mt-3 text-xs font-medium uppercase text-amber-300">Conditions</h3>
          <ul className="mt-1 list-disc space-y-0.5 pl-5 text-slate-400">
            {capability.conditions.map((c) => (
              <li key={JSON.stringify(c)}>
                {Object.entries(c)
                  .map(([k, v]) => `${k}: ${v}`)
                  .join(" · ")}
              </li>
            ))}
          </ul>
        </>
      ) : null}
      <p className="mt-3 text-xs text-slate-500">
        A connection's effective level is determined when it is tested: the server version and
        the account's privileges can only lower the declared level.
      </p>
    </Card>
  );
}

export function CapabilityMatrixPage() {
  const adapters = useAdapters();
  const [selected, setSelected] = useState<Selected | null>(null);
  if (adapters.isPending) return <Spinner />;
  if (adapters.isError) return <ErrorBanner message={errorMessage(adapters.error)} />;
  const items = adapters.data.items.filter((a) => a.capabilities.length > 0);
  const rows = items[0]?.capabilities ?? [];
  const groups = [
    ["DBChangeLab features", rows.filter((c) => c.kind === "feature")],
    ["Engine traits", rows.filter((c) => c.kind === "engine")],
  ] as const;

  return (
    <>
      <PageHeader
        title="Capability Matrix"
        description="What each database adapter declares, and on which engine versions the conformance suite confirmed that level against real databases. Planned capabilities are never shown as supported."
      />
      <div className="mb-3 flex flex-wrap gap-2 text-xs">
        {Object.values(LEVEL).map((l) => (
          <span key={l.label} className={clsx("rounded px-2 py-0.5", l.className)}>
            {l.label}
          </span>
        ))}
        <span className="text-slate-500">✓ level confirmed by conformance tests on these versions · * has limitations or conditions</span>
      </div>
      <Card className="overflow-x-auto">
        <table className="w-full text-left text-sm">
          <thead className="border-b border-slate-800 text-xs text-slate-500">
            <tr>
              <th className="px-3 py-2 font-medium">Capability</th>
              {items.map((a) => (
                <th key={a.id} className="px-3 py-2 font-medium">
                  {a.display_name ?? a.id}
                  {a.enabled ? null : (
                    <span className="ml-1">
                      <Badge>disabled</Badge>
                    </span>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          {groups.map(([title, caps]) => (
            <tbody key={title} className="divide-y divide-slate-800">
              <tr>
                <th colSpan={items.length + 1} className="bg-slate-900 px-3 py-1.5 text-xs uppercase text-slate-500">
                  {title}
                </th>
              </tr>
              {caps.map((row) => (
                <tr key={row.key}>
                  <th scope="row" className="px-3 py-1.5 font-normal text-slate-300" title={row.description}>
                    {row.title}
                    <span className="block font-mono text-[10px] text-slate-500">{row.key}</span>
                  </th>
                  {items.map((a) => {
                    const cap = a.capabilities.find((c) => c.key === row.key);
                    return (
                      <td key={a.id} className="px-2 py-1">
                        {cap ? (
                          <Cell
                            capability={cap}
                            selected={selected?.adapter.id === a.id && selected.capability.key === row.key}
                            onSelect={() => setSelected({ adapter: a, capability: cap })}
                          />
                        ) : null}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          ))}
        </table>
      </Card>
      {selected ? (
        <div className="mt-5">
          <Detail {...selected} />
        </div>
      ) : null}
    </>
  );
}
