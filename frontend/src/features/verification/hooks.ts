import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Verification = Schemas["VerificationOut"];
export type VerificationRequest = Schemas["VerificationRequest"];
export type VerifyRequest = Schemas["VerifyRequest"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const key = (orgId: string, projectId: string) => ["verifications", orgId, projectId] as const;
const path = (orgId: string, projectId: string) => ({ org_id: orgId, project_id: projectId });

export function useVerifications(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "list"],
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/verifications`, {
          params: { path: path(orgId, projectId), query: { limit: 20 } },
        }),
      ),
  });
}

export function useVerification(orgId: string, projectId: string, id: string) {
  return useQuery({
    queryKey: [...key(orgId, projectId), "one", id],
    enabled: Boolean(id),
    queryFn: () =>
      unwrap(
        api.GET(`${PROJECT}/verifications/{verification_id}`, {
          params: { path: { ...path(orgId, projectId), verification_id: id } },
        }),
      ),
  });
}

export function useApprove(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: VerificationRequest) =>
      unwrap(
        api.POST(`${PROJECT}/verifications`, { params: { path: path(orgId, projectId) }, body }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...key(orgId, projectId), "list"] }),
  });
}

export function useVerify(orgId: string, projectId: string, id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: VerifyRequest) =>
      unwrap(
        api.POST(`${PROJECT}/verifications/{verification_id}/runs`, {
          params: { path: { ...path(orgId, projectId), verification_id: id } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: key(orgId, projectId) }),
  });
}
