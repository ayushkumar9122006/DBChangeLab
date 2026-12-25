import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";
import { isActive } from "../schemas/hooks";

export type Capture = Schemas["CaptureOut"];
export type Recommendation = Schemas["RecommendationOut"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["workload", orgId, projectId] as const;
const path = (orgId: string, projectId: string) => ({ org_id: orgId, project_id: projectId });

export function useCaptures(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/workload-captures`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useCapture(orgId: string, projectId: string, captureId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "capture", captureId],
    enabled: Boolean(captureId),
    staleTime: Infinity, // captures are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/workload-captures/{capture_id}`, {
          params: { path: { ...path(orgId, projectId), capture_id: captureId } },
        }),
      ),
  });
}

export function useWorkloadComparison(orgId: string, projectId: string, base: string, head: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "comparison", base, head],
    enabled: Boolean(base && head && base !== head),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/workload-comparison`, {
          params: { path: path(orgId, projectId), query: { base, head } },
        }),
      ),
  });
}

export function useStartCapture(orgId: string, projectId: string) {
  return useMutation({
    mutationFn: (body: Schemas["CaptureRequest"]) =>
      unwrap(
        api.POST(`${PROJECT}/workload-captures`, {
          params: { path: path(orgId, projectId) },
          body,
        }),
      ),
  });
}

export function useExplain(orgId: string, projectId: string) {
  return useMutation({
    mutationFn: ({ connectionId, sql }: { connectionId: string; sql: string }) =>
      unwrap(
        api.POST(`${PROJECT}/connections/{connection_id}/explain`, {
          params: { path: { ...path(orgId, projectId), connection_id: connectionId } },
          body: { sql },
        }),
      ),
  });
}

/** Follows a capture job until it ends, then refreshes the capture list. */
export function useCaptureJob(orgId: string, projectId: string, jobId: string | undefined) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: [...key(orgId, projectId), "job", jobId],
    enabled: Boolean(jobId),
    queryFn: async () => {
      const job = await unwrap(
        api.GET("/api/v1/organizations/{org_id}/jobs/{job_id}", {
          params: { path: { org_id: orgId, job_id: jobId ?? "" } },
        }),
      );
      if (job.status === "succeeded") {
        await qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] });
      }
      return job;
    },
    refetchInterval: (query) => (isActive(query.state.data) ? 1500 : false),
  });
}
