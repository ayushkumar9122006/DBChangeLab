import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Adapter = Schemas["AdapterOut"];
export type Connection = Schemas["ConnectionOut"];
export type ConnectionTest = Schemas["ConnectionTestOut"];
export type Capability = Schemas["CapabilityOut"];
export type EnvironmentClass = Schemas["EnvironmentClass"];

const connectionsKey = (orgId: string, projectId: string) =>
  ["organizations", orgId, "projects", projectId, "connections"] as const;

export function useAdapters() {
  return useQuery({
    queryKey: ["adapters"],
    queryFn: () => unwrap(api.GET("/api/v1/adapters")),
    staleTime: 5 * 60_000,
  });
}

export function useConnections(orgId: string, projectId: string | undefined) {
  return useQuery({
    queryKey: connectionsKey(orgId, projectId ?? ""),
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/projects/{project_id}/connections", {
          params: { path: { org_id: orgId, project_id: projectId ?? "" }, query: { limit: 100 } },
        }),
      ),
  });
}

export function useConnection(orgId: string, projectId: string, connectionId: string) {
  return useQuery({
    queryKey: [...connectionsKey(orgId, projectId), connectionId],
    queryFn: () =>
      unwrap(
        api.GET(
          "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
            },
          },
        ),
      ),
  });
}

export function useCreateConnection(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ConnectionCreate"]) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/projects/{project_id}/connections", {
          params: { path: { org_id: orgId, project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: connectionsKey(orgId, projectId) }),
  });
}

export function useUpdateConnection(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["ConnectionUpdate"]) =>
      unwrap(
        api.PATCH(
          "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
            },
            body,
          },
        ),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: connectionsKey(orgId, projectId) }),
  });
}

export function useDeleteConnection(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.DELETE(
          "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
            },
          },
        ),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: connectionsKey(orgId, projectId) }),
  });
}

export function useTestSavedConnection(orgId: string, projectId: string, connectionId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.POST(
          "/api/v1/organizations/{org_id}/projects/{project_id}/connections/{connection_id}/test",
          {
            params: {
              path: { org_id: orgId, project_id: projectId, connection_id: connectionId },
            },
          },
        ),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: connectionsKey(orgId, projectId) }),
  });
}

export function useTestUnsavedConnection(orgId: string) {
  return useMutation({
    mutationFn: (body: Schemas["UnsavedConnectionTest"]) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/connections/test", {
          params: { path: { org_id: orgId } },
          body,
        }),
      ),
  });
}

export const ENVIRONMENTS: { value: EnvironmentClass; label: string }[] = [
  { value: "development", label: "Development" },
  { value: "test", label: "Test" },
  { value: "staging", label: "Staging" },
  { value: "production", label: "Production" },
];
