import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router";
import { api, unwrap, type Schemas } from "../../lib/api";

export type MyOrganization = Schemas["MyOrganizationOut"];
export type Permission = MyOrganization["permissions"][number];
export const orgsKey = ["organizations"] as const;

export function useOrganizations() {
  return useQuery({
    queryKey: orgsKey,
    queryFn: () => unwrap(api.GET("/api/v1/organizations")),
  });
}

export function useOrgId(): string {
  const { orgId } = useParams();
  if (!orgId) throw new Error("useOrgId used outside an organization route");
  return orgId;
}

export function useOrganization(orgId: string) {
  return useQuery({
    queryKey: [...orgsKey, orgId],
    queryFn: () =>
      unwrap(api.GET("/api/v1/organizations/{org_id}", { params: { path: { org_id: orgId } } })),
  });
}

/** UI hint only: the backend enforces every permission independently. */
export function useCan(orgId: string, permission: Permission): boolean {
  const org = useOrganization(orgId);
  return org.data?.permissions.includes(permission) ?? false;
}

export function useCreateOrganization() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["OrganizationCreate"]) =>
      unwrap(api.POST("/api/v1/organizations", { body })),
    onSuccess: () => qc.invalidateQueries({ queryKey: orgsKey }),
  });
}

export function useUpdateOrganization(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["OrganizationUpdate"]) =>
      unwrap(
        api.PATCH("/api/v1/organizations/{org_id}", {
          params: { path: { org_id: orgId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: orgsKey }),
  });
}
