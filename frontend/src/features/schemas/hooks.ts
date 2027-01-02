import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Snapshot = Schemas["SnapshotOut"];
export type SchemaObject = Schemas["SchemaObjectOut"];
export type Diff = Schemas["DiffOut"];
export type ObjectChange = Schemas["ObjectChangeOut"];
export type Job = Schemas["JobOut"];
export type SnapshotRequest = Schemas["SnapshotRequest"];
export type ScheduleRequest = Schemas["ScheduleRequest"];
export type Schedule = Schemas["ScheduleOut"];

const ACTIVE = new Set(["queued", "running"]);
export const isActive = (job: Job | undefined) => Boolean(job && ACTIVE.has(job.status));

const snapshotsKey = (orgId: string, projectId: string, connectionId: string) =>
  ["organizations", orgId, "projects", projectId, "snapshots", connectionId] as const;

export function useSnapshots(orgId: string, projectId: string, connectionId: string | undefined) {
  return useQuery({
    queryKey: snapshotsKey(orgId, projectId, connectionId ?? ""),
    enabled: Boolean(projectId && connectionId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/projects/{project_id}/snapshots", {
          params: {
            path: { org_id: orgId, project_id: projectId },
            query: { connection_id: connectionId ?? "", limit: 100 },
          },
        }),
      ),
  });
}

interface ObjectQuery {
  parentKey?: string;
  q?: string;
  kind?: string;
  cursor?: string;
}

export function useObjects(
  orgId: string,
  projectId: string,
  snapshotId: string,
  { parentKey, q, kind, cursor }: ObjectQuery,
  enabled = true,
) {
  return useQuery({
    queryKey: ["snapshot-objects", orgId, snapshotId, parentKey ?? null, q ?? null, kind ?? null, cursor ?? null],
    enabled: enabled && Boolean(snapshotId),
    staleTime: Infinity, // snapshots are immutable
    queryFn: () =>
      unwrap(
        api.GET(
          "/api/v1/organizations/{org_id}/projects/{project_id}/snapshots/{snapshot_id}/objects",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, snapshot_id: snapshotId },
              query: { parent_key: parentKey, q, kind, cursor, limit: 500 },
            },
          },
        ),
      ),
  });
}

export function useObject(orgId: string, projectId: string, snapshotId: string, key: string | null) {
  return useQuery({
    queryKey: ["snapshot-object", orgId, snapshotId, key],
    enabled: Boolean(snapshotId && key),
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(
          "/api/v1/organizations/{org_id}/projects/{project_id}/snapshots/{snapshot_id}/object",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, snapshot_id: snapshotId },
              query: { key: key ?? "" },
            },
          },
        ),
      ),
  });
}

export function useDiff(
  orgId: string,
  projectId: string,
  baseId: string | undefined,
  targetId: string | undefined,
) {
  return useQuery({
    queryKey: ["snapshot-diff", orgId, baseId, targetId],
    enabled: Boolean(baseId && targetId && baseId !== targetId),
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(
          "/api/v1/organizations/{org_id}/projects/{project_id}/snapshots/{snapshot_id}/diff",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, snapshot_id: targetId ?? "" },
              query: { base: baseId ?? "" },
            },
          },
        ),
      ),
  });
}

/** The newest snapshot job of a connection, polled while it is queued or running. */
export function useLatestJob(orgId: string, projectId: string, connectionId: string | undefined) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["jobs", orgId, connectionId ?? ""],
    enabled: Boolean(connectionId),
    queryFn: async () => {
      const page = await unwrap(
        api.GET("/api/v1/organizations/{org_id}/jobs", {
          params: {
            path: { org_id: orgId },
            query: { resource_id: connectionId, limit: 1 },
          },
        }),
      );
      const job = page.items[0];
      if (job?.status === "succeeded") {
        // A finished capture adds a snapshot: refresh the history.
        await qc.invalidateQueries({
          queryKey: snapshotsKey(orgId, projectId, connectionId ?? ""),
        });
      }
      return job ?? null;
    },
    refetchInterval: (query) => (isActive(query.state.data ?? undefined) ? 1500 : false),
  });
}

export function useCaptureSnapshot(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body?: SnapshotRequest) =>
      unwrap(
        api.POST(
          "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}/snapshots",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
            },
            body: body ?? null,
          },
        ),
      ),
    onSuccess: (job) => qc.setQueryData(["jobs", orgId, connectionId], job),
  });
}

export function useCancelJob(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/jobs/{job_id}/cancel", {
          params: { path: { org_id: orgId, job_id: jobId } },
        }),
      ),
    onSuccess: (job) => qc.setQueryData(["jobs", orgId, job.resource_id], job),
  });
}

export function useDeleteSnapshot(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (snapshotId: string) =>
      unwrap(
        api.DELETE("/api/v1/organizations/{org_id}/projects/{project_id}/snapshots/{snapshot_id}", {
          params: { path: { org_id: orgId, project_id: projectId, snapshot_id: snapshotId } },
        }),
      ),
    onSuccess: () =>
      qc.invalidateQueries({ queryKey: snapshotsKey(orgId, projectId, connectionId) }),
  });
}

export const shortHash = (hash: string) => hash.slice(0, 12);

const SCHEDULE = "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}/schedule";

/** How often a connection is snapshotted automatically; ``null`` when it is not. */
export function useSchedule(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  const key = ["schedule", orgId, connectionId];
  const params = {
    path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
  };
  const query = useQuery({
    queryKey: key,
    queryFn: async () => (await unwrap(api.GET(SCHEDULE, { params }))) ?? null,
  });
  const save = useMutation({
    mutationFn: async (body: ScheduleRequest | null) => {
      if (body === null) {
        const { error } = await api.DELETE(SCHEDULE, { params });
        if (error) throw error;
        return null;
      }
      return unwrap(api.PUT(SCHEDULE, { params, body }));
    },
    onSuccess: (schedule) => qc.setQueryData(key, schedule),
  });
  return { query, save };
}
