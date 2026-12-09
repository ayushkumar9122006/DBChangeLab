import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Project = Schemas["ProjectOut"];
const key = (orgId: string) => ["organizations", orgId, "projects"] as const;

export function useProjects(orgId: string, cursor?: string) {
  return useQuery({
    queryKey: [...key(orgId), { cursor }],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/projects", {
          params: { path: { org_id: orgId }, query: { limit: 50, cursor } },
        }),
      ),
  });
}

export function useProject(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId), projectId],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/projects/{project_id}", {
          params: { path: { org_id: orgId, project_id: projectId } },
        }),
      ),
  });
}

export function useCreateProject(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ProjectCreate"]) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/projects", {
          params: { path: { org_id: orgId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: key(orgId) }),
  });
}

export function useUpdateProject(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ProjectUpdate"]) =>
      unwrap(
        api.PATCH("/api/v1/organizations/{org_id}/projects/{project_id}", {
          params: { path: { org_id: orgId, project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: key(orgId) }),
  });
}

export function useDeleteProject(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.DELETE("/api/v1/organizations/{org_id}/projects/{project_id}", {
          params: { path: { org_id: orgId, project_id: projectId } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: key(orgId) }),
  });
}
