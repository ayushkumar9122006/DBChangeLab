import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";
import { isActive } from "../schemas/hooks";

export type Experiment = Schemas["ExperimentOut"];
export type ExperimentRequest = Schemas["ExperimentRequest"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["experiments", orgId, projectId] as const;
const path = (orgId: string, projectId: string) => ({ org_id: orgId, project_id: projectId });

export function useExperiments(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/experiments`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useExperiment(orgId: string, projectId: string, id: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "one", id],
    enabled: Boolean(id),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/experiments/{experiment_id}`, {
          params: { path: { ...path(orgId, projectId), experiment_id: id } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.status === "pending" ? 1500 : false),
  });
}

export function useStartExperiment(orgId: string, projectId: string) {
  return useMutation({
    mutationFn: (body: ExperimentRequest) =>
      unwrap(
        api.POST(`${PROJECT}/experiments`, { params: { path: path(orgId, projectId) }, body }),
      ),
  });
}

/** Follows the experiment's job until it ends, then refreshes the list and results. */
export function useExperimentJob(orgId: string, projectId: string, jobId: string | undefined) {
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
      if (!isActive(job)) {
        await qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] });
        await qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "one"] });
      }
      return job;
    },
    refetchInterval: (query) => (isActive(query.state.data) ? 1500 : false),
  });
}

export type Rehearsal = Schemas["RehearsalOut"];
export type RehearsalRequest = Schemas["RehearsalRequest"];

export function useRehearsals(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list", "rehearsals"],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/rehearsals`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useRehearsal(orgId: string, projectId: string, id: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "one", id],
    enabled: Boolean(id),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/rehearsals/{rehearsal_id}`, {
          params: { path: { ...path(orgId, projectId), rehearsal_id: id } },
        }),
      ),
    refetchInterval: (query) => (query.state.data?.status === "pending" ? 1500 : false),
  });
}

export function useStartRehearsal(orgId: string, projectId: string) {
  return useMutation({
    mutationFn: (body: RehearsalRequest) =>
      unwrap(api.POST(`${PROJECT}/rehearsals`, { params: { path: path(orgId, projectId) }, body })),
  });
}
