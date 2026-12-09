import { useState } from "react";
import { Badge, Button, Card, EmptyState, ErrorBanner, Spinner } from "../../components/ui";
import { errorMessage } from "../../lib/api";
import { useOrgId } from "../organizations/hooks";
import { useAuditEvents } from "./hooks";

const tone = { success: "emerald", failure: "amber", denied: "amber" } as const;

export function AuditLogPage() {
  const orgId = useOrgId();
  const [cursor, setCursor] = useState<string | undefined>();
  const events = useAuditEvents(orgId, cursor);

  if (events.isPending) return <Spinner />;
  if (events.isError) return <ErrorBanner message={errorMessage(events.error)} />;
  if (events.data.items.length === 0) {
    return <EmptyState title="No audit events" description="Security-relevant actions will be listed here." />;
  }
  return (
    <>
      <Card>
        <table className="w-full text-sm">
          <thead className="text-left text-xs uppercase tracking-wide text-slate-500">
            <tr>
              <th className="px-4 py-2 font-medium">Time (UTC)</th>
              <th className="px-4 py-2 font-medium">Action</th>
              <th className="px-4 py-2 font-medium">Outcome</th>
              <th className="px-4 py-2 font-medium">Resource</th>
              <th className="px-4 py-2 font-medium">Request</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800 font-mono text-xs">
            {events.data.items.map((e) => (
              <tr key={e.id}>
                <td className="px-4 py-2 text-slate-400">
                  {new Date(e.occurred_at).toISOString().replace("T", " ").slice(0, 19)}
                </td>
                <td className="px-4 py-2 text-slate-200">{e.action}</td>
                <td className="px-4 py-2">
                  <Badge tone={tone[e.outcome as keyof typeof tone] ?? "slate"}>{e.outcome}</Badge>
                </td>
                <td className="px-4 py-2 text-slate-400">
                  {/* UUIDv7 ids share a time-based prefix: show the distinguishing tail. */}
                  {e.resource_type ? (
                    <span title={e.resource_id ?? undefined}>
                      {e.resource_type}:…{e.resource_id?.slice(-8)}
                    </span>
                  ) : (
                    "—"
                  )}
                </td>
                <td className="px-4 py-2 text-slate-500">{e.request_id?.slice(0, 12) ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <div className="mt-3 flex gap-2">
        {cursor ? (
          <Button variant="secondary" onClick={() => setCursor(undefined)}>
            Newest
          </Button>
        ) : null}
        {events.data.next_cursor ? (
          <Button variant="secondary" onClick={() => setCursor(events.data.next_cursor ?? undefined)}>
            Older
          </Button>
        ) : null}
      </div>
    </>
  );
}
