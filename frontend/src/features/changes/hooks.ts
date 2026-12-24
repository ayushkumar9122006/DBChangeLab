import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Analysis = Schemas["AnalysisOut"];
export type AnalysisSummary = Schemas["AnalysisSummaryOut"];
export type Finding = Schemas["FindingOut"];
export type AnalysisRequest = Schemas["AnalysisRequest"];
export type RepositoryMigrations = Schemas["RepositoryMigrationsOut"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["changes", orgId, projectId] as const;

export function useMigrations(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "migrations"],
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/migrations`, {
          params: { path: { org_id: orgId, project_id: projectId } },
        }),
      ),
  });
}

export function useAnalyses(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/change-analyses`, {
          params: { path: { org_id: orgId, project_id: projectId }, query: { limit: 20 } },
        }),
      ),
  });
}

export function useAnalysis(orgId: string, projectId: string, analysisId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "analysis", analysisId],
    enabled: Boolean(projectId && analysisId),
    staleTime: Infinity, // analyses are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/change-analyses/{analysis_id}`, {
          params: { path: { org_id: orgId, project_id: projectId, analysis_id: analysisId } },
        }),
      ),
  });
}

export function useAnalyse(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: AnalysisRequest) =>
      unwrap(
        api.POST(`${PROJECT}/change-analyses`, {
          params: { path: { org_id: orgId, project_id: projectId } },
          body,
        }),
      ),
    onSuccess: (analysis: Analysis) => {
      qc.setQueryData([...key(orgId, projectId), "analysis", analysis.id], analysis);
      void qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] });
    },
  });
}
