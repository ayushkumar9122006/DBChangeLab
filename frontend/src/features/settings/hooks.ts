import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";

export type Member = Schemas["MemberOut"];
export type Role = Member["role"];
export const ROLES: Role[] = ["viewer", "analyst", "maintainer", "admin", "owner"];

const membersKey = (orgId: string) => ["organizations", orgId, "members"] as const;

export function useMembers(orgId: string) {
  return useQuery({
    queryKey: membersKey(orgId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/members", {
          params: { path: { org_id: orgId } },
        }),
      ),
  });
}

export function useAddMember(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["MemberAdd"]) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/members", {
          params: { path: { org_id: orgId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: membersKey(orgId) }),
  });
}

const invitationsKey = (orgId: string) => ["organizations", orgId, "invitations"] as const;

export function useInvitations(orgId: string) {
  return useQuery({
    queryKey: invitationsKey(orgId),
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/invitations", {
          params: { path: { org_id: orgId } },
        }),
      ),
  });
}

export function useInvite(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["MemberAdd"]) =>
      unwrap(
        api.POST("/api/v1/organizations/{org_id}/invitations", {
          params: { path: { org_id: orgId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: invitationsKey(orgId) }),
  });
}

export function useRevokeInvitation(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (invitationId: string) =>
      unwrap(
        api.DELETE("/api/v1/organizations/{org_id}/invitations/{invitation_id}", {
          params: { path: { org_id: orgId, invitation_id: invitationId } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: invitationsKey(orgId) }),
  });
}

export function useChangeRole(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ membershipId, role }: { membershipId: string; role: Role }) =>
      unwrap(
        api.PATCH("/api/v1/organizations/{org_id}/members/{membership_id}", {
          params: { path: { org_id: orgId, membership_id: membershipId } },
          body: { role },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: membersKey(orgId) }),
  });
}

export function useRemoveMember(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (membershipId: string) =>
      unwrap(
        api.DELETE("/api/v1/organizations/{org_id}/members/{membership_id}", {
          params: { path: { org_id: orgId, membership_id: membershipId } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: membersKey(orgId) }),
  });
}

export function useAuditEvents(orgId: string, cursor?: string) {
  return useQuery({
    queryKey: ["organizations", orgId, "audit", { cursor }],
    queryFn: () =>
      unwrap(
        api.GET("/api/v1/organizations/{org_id}/audit-events", {
          params: { path: { org_id: orgId }, query: { limit: 50, cursor } },
        }),
      ),
  });
}
