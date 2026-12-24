import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Report = Schemas["ReportOut"];
export type ReportRequest = Schemas["CompatibilityRequest"];
export type Scenario = Schemas["ScenarioOut"];
export type Status = Scenario["verdict"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["compatibility", orgId, projectId] as const;

export function useReports(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/compatibility-reports`, {
          params: { path: { org_id: orgId, project_id: projectId }, query: { limit: 20 } },
        }),
      ),
  });
}

export function useReport(orgId: string, projectId: string, reportId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "report", reportId],
    enabled: Boolean(projectId && reportId),
    staleTime: Infinity, // reports are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/compatibility-reports/{report_id}`, {
          params: { path: { org_id: orgId, project_id: projectId, report_id: reportId } },
        }),
      ),
  });
}

export function useCreateReport(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: ReportRequest) =>
      unwrap(
        api.POST(`${PROJECT}/compatibility-reports`, {
          params: { path: { org_id: orgId, project_id: projectId } },
          body,
        }),
      ),
    onSuccess: (report: Report) => {
      qc.setQueryData([...key(orgId, projectId), "report", report.id], report);
      void qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] });
    },
  });
}

/** The repositories of a project, each with its scans (newest first). */
export function useApplications(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "applications"],
    enabled: Boolean(projectId),
    queryFn: async () => {
      const path = { org_id: orgId, project_id: projectId };
      const repositories = await unwrap(
        api.GET(`${PROJECT}/repositories`, { params: { path } }),
      );
      return Promise.all(
        repositories.map(async (repository) => ({
          repository,
          scans: (
            await unwrap(
              api.GET(`${PROJECT}/repositories/{repository_id}/scans`, {
                params: { path: { ...path, repository_id: repository.id }, query: { limit: 30 } },
              }),
            )
          ).items,
        })),
      );
    },
  });
}
