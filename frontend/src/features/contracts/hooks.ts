import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";
import { isActive } from "../schemas/hooks";

export type Contract = Schemas["ContractOut"];
export type ContractIn = Schemas["ContractIn"];
export type VersionIn = Schemas["VersionIn"];
export type Run = Schemas["RunOut"];
export type RunRequest = Schemas["RunRequest"];
export type Comparison = Schemas["ComparisonOut"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["contracts", orgId, projectId] as const;
const path = (orgId: string, projectId: string) => ({ org_id: orgId, project_id: projectId });

export function useContracts(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(api.GET(`${PROJECT}/contracts`, { params: { path: path(orgId, projectId) } })),
  });
}

export function useContractActions(orgId: string, projectId: string) {
  const qc = useQueryClient();
  const onSuccess = () => qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] });
  const create = useMutation({
    mutationFn: (body: ContractIn) =>
      unwrap(
        api.POST(`${PROJECT}/contracts`, { params: { path: path(orgId, projectId) }, body }),
      ),
    onSuccess,
  });
  const revise = useMutation({
    mutationFn: ({ id, body }: { id: string; body: VersionIn }) =>
      unwrap(
        api.POST(`${PROJECT}/contracts/{contract_id}/versions`, {
          params: { path: { ...path(orgId, projectId), contract_id: id } },
          body,
        }),
      ),
    onSuccess,
  });
  const archive = useMutation({
    mutationFn: (id: string) =>
      unwrap(
        api.DELETE(`${PROJECT}/contracts/{contract_id}`, {
          params: { path: { ...path(orgId, projectId), contract_id: id } },
        }),
      ),
    onSuccess,
  });
  return { create, revise, archive };
}

export function useRuns(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "runs"],
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/contract-runs`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useRun(orgId: string, projectId: string, runId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "run", runId],
    enabled: Boolean(projectId && runId),
    staleTime: Infinity, // runs are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/contract-runs/{run_id}`, {
          params: { path: { ...path(orgId, projectId), run_id: runId } },
        }),
      ),
  });
}

export function useComparison(orgId: string, projectId: string, base: string, head: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "comparison", base, head],
    enabled: Boolean(base && head && base !== head),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/contract-comparison`, {
          params: { path: path(orgId, projectId), query: { base, head } },
        }),
      ),
  });
}

export function useStartRun(orgId: string, projectId: string) {
  return useMutation({
    mutationFn: (body: RunRequest) =>
      unwrap(
        api.POST(`${PROJECT}/contract-runs`, { params: { path: path(orgId, projectId) }, body }),
      ),
  });
}

/** Follows a run job until it ends, then refreshes the run list. */
export function useRunJob(orgId: string, projectId: string, jobId: string | undefined) {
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
        await qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "runs"] });
      }
      return job;
    },
    refetchInterval: (query) => (isActive(query.state.data) ? 1500 : false),
  });
}
