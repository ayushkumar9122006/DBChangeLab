import clsx from "clsx";
import { useState } from "react";
import { useSearchParams } from "react-router";
import { Badge, Card, EmptyState, ErrorBanner, Input, PageHeader, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import {
  CapturePanel,
  ConnectionScope,
  JsonView,
  SnapshotFacts,
  selectClass,
  type Selection,
} from "./components";
import { useObject, useObjects, useSnapshots, type SchemaObject } from "./hooks";

interface TreeProps {
  orgId: string;
  projectId: string;
  snapshotId: string;
  selected: string | null;
  onSelect: (key: string) => void;
}

function ObjectRow({
  object,
  depth,
  expanded,
  onToggle,
  ...tree
}: TreeProps & { object: SchemaObject; depth: number; expanded: boolean; onToggle: () => void }) {
  return (
    <div
      className={clsx(
        "flex items-center gap-1.5 rounded px-1 py-0.5 text-sm",
        tree.selected === object.key ? "bg-sky-500/15 text-sky-200" : "text-slate-300 hover:bg-slate-800",
      )}
      style={{ paddingLeft: `${depth * 14 + 4}px` }}
    >
      {object.children > 0 ? (
        <button
          type="button"
          className="w-4 text-slate-500"
          aria-label={`${expanded ? "Collapse" : "Expand"} ${object.name}`}
          aria-expanded={expanded}
          onClick={onToggle}
        >
          {expanded ? "▾" : "▸"}
        </button>
      ) : (
        <span className="w-4" />
      )}
      <button
        type="button"
        className="flex min-w-0 flex-1 items-center gap-2 text-left"
        onClick={() => tree.onSelect(object.key)}
      >
        <span className="truncate">{object.name}</span>
        <span className="text-[11px] text-slate-500">{object.kind}</span>
        {object.origin === "inferred" ? <Badge tone="sky">inferred</Badge> : null}
      </button>
    </div>
  );
}

function TreeLevel({ parentKey, depth, ...tree }: TreeProps & { parentKey?: string; depth: number }) {
  const objects = useObjects(tree.orgId, tree.projectId, tree.snapshotId, { parentKey });
  const [open, setOpen] = useState<Set<string>>(new Set());
  if (objects.isPending) return <Spinner />;
  if (objects.isError) return <ErrorBanner message={errorMessage(objects.error)} />;
  return (
    <div role="group">
      {objects.data.items.map((o) => (
        <div key={o.key}>
          <ObjectRow
            {...tree}
            object={o}
            depth={depth}
            expanded={open.has(o.key)}
            onToggle={() =>
              setOpen((prev) => {
                const next = new Set(prev);
                if (next.has(o.key)) next.delete(o.key);
                else next.add(o.key);
                return next;
              })
            }
          />
          {open.has(o.key) ? <TreeLevel {...tree} parentKey={o.key} depth={depth + 1} /> : null}
        </div>
      ))}
      {objects.data.next_cursor ? (
        <p className="px-2 py-1 text-xs text-slate-500" style={{ paddingLeft: `${depth * 14 + 24}px` }}>
          Only the first {objects.data.items.length} objects are shown; use search to find others.
        </p>
      ) : null}
    </div>
  );
}

function SearchResults({ query, ...tree }: TreeProps & { query: string }) {
  const objects = useObjects(tree.orgId, tree.projectId, tree.snapshotId, { q: query });
  if (objects.isPending) return <Spinner label="Searching" />;
  if (objects.isError) return <ErrorBanner message={errorMessage(objects.error)} />;
  if (objects.data.items.length === 0) {
    return <p className="px-2 text-sm text-slate-500">No objects match “{query}”.</p>;
  }
  return (
    <div role="group">
      {objects.data.items.map((o) => (
        <ObjectRow
          key={o.key}
          {...tree}
          object={{ ...o, children: 0, name: o.path.join(".") }}
          depth={0}
          expanded={false}
          onToggle={() => {}}
        />
      ))}
    </div>
  );
}

function ObjectDetail({ orgId, projectId, snapshotId, objectKey }: { orgId: string; projectId: string; snapshotId: string; objectKey: string }) {
  const obj = useObject(orgId, projectId, snapshotId, objectKey);
  if (obj.isPending) return <Spinner />;
  if (obj.isError) return <ErrorBanner message={errorMessage(obj.error)} />;
  const o = obj.data;
  const sections: [string, Record<string, unknown>, string][] = [
    ["Definition", o.definition, "Fingerprinted: a change here changes the schema fingerprint."],
    ["Details", o.details, "Compared in diffs, not fingerprinted (owners, comments, source text)."],
    ["Statistics", o.statistics, "Volatile values at capture time; never compared."],
  ];
  return (
    <div className="space-y-4">
      <div>
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-base font-medium text-slate-100">{o.path.join(".")}</h2>
          <Badge>{o.kind}</Badge>
          {o.origin === "inferred" ? <Badge tone="sky">inferred from sampled data</Badge> : null}
        </div>
        <p className="mt-1 font-mono text-[11px] text-slate-500">{o.key}</p>
        {o.origin === "inferred" ? (
          <p className="mt-2 text-xs text-slate-400">
            Derived from a bounded sample of documents or keys, not from a catalog. Only structure
            (paths, types, counts) is kept; sampled values are never stored.
          </p>
        ) : null}
      </div>
      {sections.map(([title, value, hint]) =>
        Object.keys(value).length > 0 ? (
          <section key={title}>
            <h3 className="text-sm font-medium text-slate-300">{title}</h3>
            <p className="mb-1.5 text-xs text-slate-500">{hint}</p>
            <JsonView value={value} />
          </section>
        ) : null,
      )}
    </div>
  );
}

function Explorer({ orgId, projectId, connection }: Selection) {
  const [params, setParams] = useSearchParams();
  const snapshots = useSnapshots(orgId, projectId, connection.id);
  const [query, setQuery] = useState("");
  const [selected, setSelected] = useState<string | null>(null);
  const list = snapshots.data?.items ?? [];
  const snapshot = list.find((s) => s.id === params.get("snapshot")) ?? list[0];

  return (
    <div className="space-y-5">
      <CapturePanel orgId={orgId} projectId={projectId} connection={connection} />
      {snapshots.isPending ? (
        <Spinner />
      ) : snapshots.isError ? (
        <ErrorBanner message={errorMessage(snapshots.error)} />
      ) : snapshot === undefined ? (
        <EmptyState
          title="No snapshots yet"
          description="Capture a snapshot to browse this database's schemas, tables, collections, indexes, key patterns and more."
        />
      ) : (
        <div className="grid gap-5 lg:grid-cols-[minmax(280px,380px)_1fr]">
          <Card className="p-3">
            <div className="mb-3 space-y-2">
              <label className="flex items-center gap-2 text-sm text-slate-400">
                Snapshot
                <select
                  className={selectClass}
                  value={snapshot.id}
                  onChange={(e) => {
                    const next = new URLSearchParams(params);
                    next.set("project", projectId);
                    next.set("connection", connection.id);
                    next.set("snapshot", e.target.value);
                    setParams(next);
                    setSelected(null);
                  }}
                >
                  {list.map((s) => (
                    <option key={s.id} value={s.id}>
                      v{s.version} · {new Date(s.created_at).toLocaleString()}
                    </option>
                  ))}
                </select>
              </label>
              <Input
                type="search"
                aria-label="Search objects"
                placeholder="Search objects by name"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <div className="max-h-[60vh] overflow-auto" aria-label="Schema objects">
              {query.trim() ? (
                <SearchResults
                  orgId={orgId}
                  projectId={projectId}
                  snapshotId={snapshot.id}
                  selected={selected}
                  onSelect={setSelected}
                  query={query.trim()}
                />
              ) : (
                <TreeLevel
                  key={snapshot.id}
                  orgId={orgId}
                  projectId={projectId}
                  snapshotId={snapshot.id}
                  selected={selected}
                  onSelect={setSelected}
                  depth={0}
                />
              )}
            </div>
          </Card>
          <Card className="p-5">
            {selected ? (
              <ObjectDetail
                orgId={orgId}
                projectId={projectId}
                snapshotId={snapshot.id}
                objectKey={selected}
              />
            ) : (
              <SnapshotFacts snapshot={snapshot} />
            )}
          </Card>
        </div>
      )}
    </div>
  );
}

export function ExplorerPage() {
  return (
    <>
      <PageHeader
        title="Database Explorer"
        description="Browse the metadata discovered from a connection, as recorded in an immutable snapshot. Object kinds are the engine's own."
      />
      <ConnectionScope>{(s) => <Explorer {...s} />}</ConnectionScope>
    </>
  );
}
