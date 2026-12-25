import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Assessment = Schemas["AssessmentOut"];
export type RiskRequest = Schemas["RiskRequest"];
export type EvidenceName = NonNullable<RiskRequest["required_evidence"]>[number];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["risk", orgId, projectId] as const;
const path = (orgId: string, projectId: string) => ({ org_id: orgId, project_id: projectId });

export function useAssessments(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/risk-assessments`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useAssessment(orgId: string, projectId: string, id: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "one", id],
    enabled: Boolean(id),
    staleTime: Infinity, // assessments are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/risk-assessments/{assessment_id}`, {
          params: { path: { ...path(orgId, projectId), assessment_id: id } },
        }),
      ),
  });
}

export function useAssess(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RiskRequest) =>
      unwrap(
        api.POST(`${PROJECT}/risk-assessments`, {
          params: { path: path(orgId, projectId) },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] }),
  });
}
