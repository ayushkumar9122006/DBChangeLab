import clsx from "clsx";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { Badge, Card, EmptyState, ErrorBanner, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useOrgId } from "../organizations/hooks";
import { selectClass } from "../schemas/components";
import {
  shortSha,
  useComponents,
  useFacts,
  useFiles,
  useScan,
  useTargets,
  type Component,
  type FactFilter,
  type Location,
  type ScanDetail,
} from "./hooks";

const TABS = [
  { id: "targets", label: "Databases" },
  { id: "endpoint", label: "Endpoints" },
  { id: "job", label: "Jobs" },
  { id: "orm_model", label: "ORM models" },
  { id: "connection", label: "Connections" },
  { id: "migration", label: "Migrations" },
  { id: "facts", label: "Findings" },
  { id: "files", label: "Files" },
  { id: "dependencies", label: "Dependencies" },
] as const;
type Tab = (typeof TABS)[number]["id"];
type ComponentTab = "endpoint" | "job" | "orm_model" | "connection" | "migration";

const CERTAINTY_TONE = { exact: "emerald", inferred: "sky", uncertain: "amber" } as const;

export function CertaintyBadge({ certainty }: { certainty: string }) {
  return (
    <Badge tone={CERTAINTY_TONE[certainty as keyof typeof CERTAINTY_TONE] ?? "slate"}>
      {certainty}
    </Badge>
  );
}

/** A file and line range, linked to GitHub at the scanned commit. */
function SourceLink({ location }: { location: Location }) {
  const lines =
    location.end_line > location.line ? `${location.line}–${location.end_line}` : `${location.line}`;
  return (
    <a
      href={location.url}
      target="_blank"
      rel="noreferrer"
      className="font-mono text-xs text-sky-400 hover:underline"
      title="Open on GitHub at the scanned commit"
    >
      {location.path}:{lines}
    </a>
  );
}

function Summary({ scan }: { scan: ScanDetail }) {
  const stats = scan.stats as {
    files?: number;
    analyzed_files?: number;
    facts?: number;
    facts_by_certainty?: Record<string, number>;
  };
  return (
    <div className="grid gap-4 lg:grid-cols-2">
      <Card className="space-y-2 p-4 text-sm text-slate-300">
        <p>
          <span className="text-slate-500">Commit</span>{" "}
          <span className="font-mono">{scan.commit_sha}</span> ({scan.ref})
        </p>
        <p>
          <span className="text-slate-500">Files</span> {stats.analyzed_files ?? 0} analysed of{" "}
          {stats.files ?? 0} ·{" "}
          {Object.entries(scan.languages)
            .map(([lang, n]) => `${lang} ${n}`)
            .join(", ")}
        </p>
        <p className="flex flex-wrap items-center gap-1.5">
          <span className="text-slate-500">Findings</span> {stats.facts ?? 0}
          {Object.entries(stats.facts_by_certainty ?? {}).map(([c, n]) => (
            <span key={c} className="inline-flex items-center gap-1">
              <CertaintyBadge certainty={c} /> {n}
            </span>
          ))}
        </p>
        <p className="text-xs text-slate-500">
          Analyzer {scan.analyzer_version} · {Math.round(scan.duration_ms)} ms ·{" "}
          {scan.query_text_stored ? "SQL text stored" : "SQL text not stored (hashes only)"}
          {scan.complete ? null : (
            <>
              {" "}
              · <Badge tone="amber">incomplete</Badge>
            </>
          )}
        </p>
      </Card>
      <Card className="space-y-2 p-4 text-sm">
        <h2 className="text-xs font-semibold uppercase tracking-wide text-slate-500">Limitations</h2>
        <ul className="list-disc space-y-1 pl-5 text-slate-400">
          {scan.limitations.map((l) => (
            <li key={l}>{l}</li>
          ))}
        </ul>
        {scan.diagnostics.length > 0 ? (
          <details className="text-xs text-slate-400">
            <summary className="cursor-pointer">{scan.diagnostics.length} diagnostics</summary>
            <ul className="mt-1 space-y-0.5">
              {scan.diagnostics.map((d, i) => (
                <li key={i}>
                  <Badge tone={d.level === "warning" ? "amber" : "slate"}>{String(d.level)}</Badge>{" "}
                  {d.path ? <span className="font-mono">{String(d.path)}: </span> : null}
                  {String(d.message)}
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </Card>
    </div>
  );
}

interface ScopeProps {
  orgId: string;
  projectId: string;
  scanId: string;
  showFacts: (filter: FactFilter) => void;
}

function Targets({ orgId, projectId, scanId, showFacts }: ScopeProps) {
  const targets = useTargets(orgId, projectId, scanId);
  if (targets.isPending) return <Spinner />;
  if (targets.isError) return <ErrorBanner message={errorMessage(targets.error)} />;
  if (targets.data.length === 0) {
    return <EmptyState title="No database usage found" description="No queries, ORM models or data-store calls were recognised in this commit." />;
  }
  return (
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-slate-500">
        <tr>
          <th className="py-1 font-medium">Object</th>
          <th className="py-1 font-medium">Store</th>
          <th className="py-1 font-medium">Operations</th>
          <th className="py-1 font-medium">Certainty</th>
          <th className="py-1 font-medium">Used by</th>
        </tr>
      </thead>
      <tbody className="text-slate-300">
        {targets.data.map((t) => (
          <tr key={`${t.kind}:${t.engine}:${t.name}`} className="border-t border-slate-800">
            <td className="py-1.5">
              <button
                type="button"
                className="font-mono text-sky-400 hover:underline"
                onClick={() => showFacts({ target: t.name, target_kind: t.kind as FactFilter["target_kind"] })}
              >
                {t.name}
              </button>{" "}
              <span className="text-xs text-slate-500">{t.kind.replaceAll("_", " ")}</span>
            </td>
            <td className="py-1.5 text-xs">{t.engine ?? t.family}</td>
            <td className="py-1.5 text-xs">
              {Object.entries(t.operations)
                .map(([op, n]) => `${op} ${n}`)
                .join(" · ")}
            </td>
            <td className="space-x-1 py-1.5">
              {Object.entries(t.certainty).map(([c, n]) => (
                <span key={c} className="inline-flex items-center gap-1 text-xs">
                  <CertaintyBadge certainty={c} />
                  {n}
                </span>
              ))}
            </td>
            <td className="py-1.5 text-xs">{t.components} component(s)</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function componentDetail(c: Component): string {
  const a = c.attributes as Record<string, unknown>;
  const parts = [a.method, a.path, a.table, a.schedule, a.queue, a.engine, a.tool, a.version]
    .filter((v) => typeof v === "string" && v.length > 0)
    .map(String)
    .filter((v) => !c.name.includes(v));
  return parts.join(" ");
}

function Components({ orgId, projectId, scanId, kind, showFacts }: ScopeProps & { kind: ComponentTab }) {
  const [cursor, setCursor] = useState<string | undefined>(undefined);
  const components = useComponents(orgId, projectId, scanId, kind, cursor);
  if (components.isPending) return <Spinner />;
  if (components.isError) return <ErrorBanner message={errorMessage(components.error)} />;
  if (components.data.items.length === 0) {
    return <EmptyState title="None found" description="The analyser recognised nothing of this kind in the supported languages and frameworks." />;
  }
  return (
    <>
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-slate-500">
        <tr>
          <th className="py-1 font-medium">Name</th>
          <th className="py-1 font-medium">Framework</th>
          <th className="py-1 font-medium">Certainty</th>
          <th className="py-1 font-medium">Source</th>
          <th className="py-1 font-medium">Findings</th>
        </tr>
      </thead>
      <tbody className="text-slate-300">
        {components.data.items.map((c) => (
          <tr key={c.id} className="border-t border-slate-800 align-top">
            <td className="py-1.5">
              <span className="font-medium">{c.name}</span>
              <span className="block font-mono text-xs text-slate-500">{componentDetail(c)}</span>
            </td>
            <td className="py-1.5 text-xs">
              {c.framework} ({c.language})
            </td>
            <td className="py-1.5">
              <CertaintyBadge certainty={c.certainty} />
            </td>
            <td className="py-1.5">
              <SourceLink location={c.location} />
              {c.location.symbol ? (
                <span className="block font-mono text-xs text-slate-500">{c.location.symbol}</span>
              ) : null}
            </td>
            <td className="py-1.5">
              {c.fact_count > 0 ? (
                <button
                  type="button"
                  className="text-sky-400 hover:underline"
                  onClick={() => showFacts({ component_id: c.id })}
                >
                  {c.fact_count}
                </button>
              ) : (
                <span className="text-slate-500">0</span>
              )}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
    {cursor || components.data.next_cursor ? (
      <div className="mt-3 flex gap-4 text-sm">
        {cursor ? (
          <button type="button" className="text-sky-400 hover:underline" onClick={() => setCursor(undefined)}>
            ← First page
          </button>
        ) : null}
        {components.data.next_cursor ? (
          <button
            type="button"
            className="text-sky-400 hover:underline"
            onClick={() => setCursor(components.data.next_cursor ?? undefined)}
          >
            Next page →
          </button>
        ) : null}
      </div>
    ) : null}
    </>
  );
}

function Facts({ orgId, projectId, scanId, filter, setFilter }: Omit<ScopeProps, "showFacts"> & {
  filter: FactFilter;
  setFilter: (f: FactFilter) => void;
}) {
  const facts = useFacts(orgId, projectId, scanId, filter);
  const select = (key: "operation" | "certainty" | "target_kind", options: string[]) => (
    <label className="flex items-center gap-2 text-xs text-slate-400">
      {key.replaceAll("_", " ")}
      <select
        className={selectClass}
        value={filter[key] ?? ""}
        onChange={(e) => setFilter({ ...filter, [key]: e.target.value || undefined, cursor: undefined })}
      >
        <option value="">any</option>
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    </label>
  );
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        {select("operation", ["read", "write", "delete", "ddl", "maps", "unknown"])}
        {select("certainty", ["exact", "inferred", "uncertain"])}
        {select("target_kind", ["table", "collection", "key_pattern", "model"])}
        {filter.target || filter.component_id ? (
          <button
            type="button"
            className="rounded border border-slate-700 px-2 py-0.5 text-xs text-slate-300 hover:bg-slate-800"
            onClick={() => setFilter({ ...filter, target: undefined, component_id: undefined, cursor: undefined })}
          >
            {filter.target ? `target: ${filter.target}` : "one component"} ✕
          </button>
        ) : null}
      </div>
      {facts.isPending ? (
        <Spinner />
      ) : facts.isError ? (
        <ErrorBanner message={errorMessage(facts.error)} />
      ) : facts.data.items.length === 0 ? (
        <EmptyState title="No findings" description="No findings match these filters." />
      ) : (
        <>
          <ul className="space-y-2">
            {facts.data.items.map((f) => (
              <li key={f.id} className="rounded-md border border-slate-800 p-3 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge>{f.operation}</Badge>
                  <span className="font-mono text-slate-100">{f.target.name}</span>
                  <span className="text-xs text-slate-500">
                    {f.target.kind.replaceAll("_", " ")} · {f.target.engine ?? f.target.family}
                  </span>
                  <CertaintyBadge certainty={f.certainty} />
                  <span className="ml-auto">
                    <SourceLink location={f.location} />
                  </span>
                </div>
                {f.target.fields.length > 0 ? (
                  <p className="mt-1 text-xs text-slate-400">Fields: {f.target.fields.join(", ")}</p>
                ) : null}
                <p className="mt-1 text-xs text-slate-400">
                  {f.reason}
                  {f.location.symbol ? <> · in <span className="font-mono">{f.location.symbol}</span></> : null}
                  {" "}· {f.detector}
                </p>
                {f.query ? (
                  <pre className="mt-2 overflow-x-auto rounded bg-slate-950 p-2 text-xs text-slate-300">{f.query}</pre>
                ) : f.query_sha256 ? (
                  <p className="mt-1 font-mono text-[11px] text-slate-500">
                    query sha256 {f.query_sha256.slice(0, 16)}… (text not stored)
                  </p>
                ) : null}
              </li>
            ))}
          </ul>
          {facts.data.next_cursor ? (
            <button
              type="button"
              className="text-sm text-sky-400 hover:underline"
              onClick={() => setFilter({ ...filter, cursor: facts.data.next_cursor ?? undefined })}
            >
              Next page →
            </button>
          ) : null}
        </>
      )}
    </div>
  );
}

const FILE_TONE: Record<string, "emerald" | "amber" | "slate" | "sky"> = {
  analyzed: "emerald",
  parse_errors: "amber",
  failed: "amber",
  skipped_sensitive: "sky",
};

function Files({ orgId, projectId, scanId }: { orgId: string; projectId: string; scanId: string }) {
  const [params, setParams] = useSearchParams();
  const status = params.get("status") ?? undefined;
  const files = useFiles(orgId, projectId, scanId, status);
  return (
    <div className="space-y-3">
      <label className="flex items-center gap-2 text-xs text-slate-400">
        status
        <select
          className={selectClass}
          value={status ?? ""}
          onChange={(e) => {
            const next = new URLSearchParams(params);
            if (e.target.value) next.set("status", e.target.value);
            else next.delete("status");
            setParams(next);
          }}
        >
          <option value="">any</option>
          {["analyzed", "parse_errors", "not_analyzed", "skipped_large", "skipped_binary", "skipped_sensitive", "skipped_generated", "failed"].map((s) => (
            <option key={s} value={s}>
              {s.replaceAll("_", " ")}
            </option>
          ))}
        </select>
      </label>
      {files.isPending ? (
        <Spinner />
      ) : files.isError ? (
        <ErrorBanner message={errorMessage(files.error)} />
      ) : (
        <table className="w-full text-left text-sm">
          <thead className="text-xs text-slate-500">
            <tr>
              <th className="py-1 font-medium">Path</th>
              <th className="py-1 font-medium">Language</th>
              <th className="py-1 font-medium">Size</th>
              <th className="py-1 font-medium">Status</th>
            </tr>
          </thead>
          <tbody className="text-slate-300">
            {files.data.map((f) => (
              <tr key={f.path} className="border-t border-slate-800">
                <td className="py-1 font-mono text-xs">{f.path}</td>
                <td className="py-1 text-xs">{f.language}</td>
                <td className="py-1 text-xs">{f.size.toLocaleString()} B</td>
                <td className="py-1">
                  <Badge tone={FILE_TONE[f.status] ?? "slate"}>{f.status.replaceAll("_", " ")}</Badge>
                  {f.error_nodes > 0 ? <span className="ml-1 text-xs text-slate-500">{f.error_nodes} syntax errors</span> : null}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function Dependencies({ scan }: { scan: ScanDetail }) {
  if (scan.dependencies.length === 0) {
    return <EmptyState title="No database libraries found" description="No known drivers, ORMs or job frameworks were found in manifests or imports." />;
  }
  return (
    <table className="w-full text-left text-sm">
      <thead className="text-xs text-slate-500">
        <tr>
          <th className="py-1 font-medium">Package</th>
          <th className="py-1 font-medium">Category</th>
          <th className="py-1 font-medium">Engine</th>
          <th className="py-1 font-medium">Version</th>
          <th className="py-1 font-medium">Found in</th>
        </tr>
      </thead>
      <tbody className="text-slate-300">
        {scan.dependencies.map((d, i) => {
          const loc = d.location as { path?: string; line?: number } | undefined;
          return (
            <tr key={i} className="border-t border-slate-800">
              <td className="py-1 font-mono text-xs">
                {String(d.name)} <span className="text-slate-500">({String(d.ecosystem)})</span>
              </td>
              <td className="py-1 text-xs">{String(d.category).replaceAll("_", " ")}</td>
              <td className="py-1 text-xs">{d.engine ? String(d.engine) : "—"}</td>
              <td className="py-1 font-mono text-xs">{d.version ? String(d.version) : "—"}</td>
              <td className="py-1 font-mono text-xs text-slate-400">
                {loc?.path}:{loc?.line} ({String(d.source)})
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

function filterFromParams(params: URLSearchParams): FactFilter {
  const get = (k: string) => params.get(k) ?? undefined;
  return {
    target: get("target"),
    target_kind: get("target_kind") as FactFilter["target_kind"],
    operation: get("operation") as FactFilter["operation"],
    certainty: get("certainty") as FactFilter["certainty"],
    component_id: get("component_id"),
    cursor: get("cursor"),
  };
}

export function ScanPage() {
  const orgId = useOrgId();
  const { projectId = "", scanId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const scan = useScan(orgId, projectId, scanId);
  const tab = (TABS.find((t) => t.id === params.get("tab"))?.id ?? "targets") as Tab;
  const filter = filterFromParams(params);

  const setFilter = (f: FactFilter) => {
    const next = new URLSearchParams({ tab: "facts" });
    for (const [k, v] of Object.entries(f)) if (v) next.set(k, v);
    setParams(next);
  };
  const scope = { orgId, projectId, scanId, showFacts: setFilter };

  if (scan.isPending) return <Spinner />;
  if (scan.isError) return <ErrorBanner message={errorMessage(scan.error)} />;
  return (
    <div className="space-y-5">
      <PageHeader
        title={`Scan ${shortSha(scan.data.commit_sha)}`}
        description={`Source analysis of ${scan.data.ref} at ${new Date(scan.data.created_at).toLocaleString()}.`}
        actions={
          <Link to={`/orgs/${orgId}/source?project=${projectId}`} className="text-sm text-sky-400 hover:underline">
            ← Repositories
          </Link>
        }
      />
      <Summary scan={scan.data} />
      <nav className="flex flex-wrap gap-1 border-b border-slate-800" aria-label="Scan sections">
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            aria-current={tab === t.id ? "page" : undefined}
            className={clsx(
              "-mb-px border-b-2 px-3 py-1.5 text-sm",
              tab === t.id ? "border-sky-400 text-sky-200" : "border-transparent text-slate-400 hover:text-slate-200",
            )}
            onClick={() => setParams({ tab: t.id })}
          >
            {t.label}
            {t.id in ((scan.data.stats as { components?: Record<string, number> }).components ?? {}) ? (
              <span className="ml-1 text-xs text-slate-500">
                {(scan.data.stats as { components: Record<string, number> }).components[t.id]}
              </span>
            ) : null}
          </button>
        ))}
      </nav>
      {tab === "targets" ? (
        <Targets {...scope} />
      ) : tab === "facts" ? (
        <Facts orgId={orgId} projectId={projectId} scanId={scanId} filter={filter} setFilter={setFilter} />
      ) : tab === "files" ? (
        <Files orgId={orgId} projectId={projectId} scanId={scanId} />
      ) : tab === "dependencies" ? (
        <Dependencies scan={scan.data} />
      ) : (
        <Components key={tab} {...scope} kind={tab} />
      )}
    </div>
  );
}
