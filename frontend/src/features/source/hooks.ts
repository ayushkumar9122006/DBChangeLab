import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, unwrap, type Schemas } from "../../lib/api";
import { isActive, type Job } from "../schemas/hooks";

export type Repository = Schemas["RepositoryOut"];
export type RepositoryCreate = Schemas["RepositoryCreate"];
export type Scan = Schemas["ScanOut"];
export type ScanDetail = Schemas["ScanDetailOut"];
export type Component = Schemas["ComponentOut"];
export type Fact = Schemas["FactOut"];
export type TargetSummary = Schemas["TargetSummaryOut"];
export type SourceFile = Schemas["FileOut"];
export type Installation = Schemas["InstallationOut"];
export type Location = Schemas["LocationOut"];

const ORG = "/api/v1/organizations/{org_id}" as const;

// -- GitHub -------------------------------------------------------------------------------

export function useGithubStatus(orgId: string) {
  return useQuery({
    queryKey: ["github", orgId, "status"],
    queryFn: () =>
      unwrap(api.GET(`${ORG}/github`, { params: { path: { org_id: orgId } } })),
  });
}

export function useInstallations(orgId: string, enabled = true) {
  return useQuery({
    queryKey: ["github", orgId, "installations"],
    enabled,
    queryFn: () =>
      unwrap(api.GET(`${ORG}/github/installations`, { params: { path: { org_id: orgId } } })),
  });
}

export function useInstallationRepositories(orgId: string, installationId: string | undefined) {
  return useQuery({
    queryKey: ["github", orgId, "installations", installationId, "repositories"],
    enabled: Boolean(installationId),
    queryFn: () =>
      unwrap(
        api.GET(`${ORG}/github/installations/{installation_id}/repositories`, {
          params: { path: { org_id: orgId, installation_id: installationId ?? "" } },
        }),
      ),
  });
}

export function useStartInstall(orgId: string) {
  return useMutation({
    mutationFn: () =>
      unwrap(api.POST(`${ORG}/github/install`, { params: { path: { org_id: orgId } } })),
  });
}

export function useLinkInstallation(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["InstallationLinkIn"]) =>
      unwrap(
        api.POST(`${ORG}/github/installations`, { params: { path: { org_id: orgId } }, body }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["github", orgId] }),
  });
}

export function useUnlinkInstallation(orgId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (installationId: string) =>
      unwrap(
        api.DELETE(`${ORG}/github/installations/{installation_id}`, {
          params: { path: { org_id: orgId, installation_id: installationId } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["github", orgId] }),
  });
}

/**
 * The organization a GitHub setup callback belongs to, read from the ``state`` the
 * server issued. Only used for routing: the server verifies the state's signature.
 */
export function orgFromState(state: string): string | null {
  try {
    const raw = state.split(".")[0]?.replace(/-/g, "+").replace(/_/g, "/") ?? "";
    const payload = atob(raw + "=".repeat((4 - (raw.length % 4)) % 4));
    const org = payload.split(".")[0] ?? "";
    return /^[0-9a-f-]{36}$/i.test(org) ? org : null;
  } catch {
    return null;
  }
}

// -- repositories ------------------------------------------------------------------------

const reposKey = (orgId: string, projectId: string) =>
  ["organizations", orgId, "projects", projectId, "repositories"] as const;

export function useRepositories(orgId: string, projectId: string | undefined) {
  return useQuery({
    queryKey: reposKey(orgId, projectId ?? ""),
    enabled: Boolean(projectId),
    queryFn: () =>
      unwrap(
        api.GET(`${ORG}/projects/{project_id}/repositories`, {
          params: { path: { org_id: orgId, project_id: projectId ?? "" } },
        }),
      ),
  });
}

export function useAddRepository(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RepositoryCreate) =>
      unwrap(
        api.POST(`${ORG}/projects/{project_id}/repositories`, {
          params: { path: { org_id: orgId, project_id: projectId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: reposKey(orgId, projectId) }),
  });
}

export function useUpdateRepository(orgId: string, projectId: string, repositoryId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: Schemas["RepositoryUpdate"]) =>
      unwrap(
        api.PATCH(`${ORG}/projects/{project_id}/repositories/{repository_id}`, {
          params: { path: { org_id: orgId, project_id: projectId, repository_id: repositoryId } },
          body,
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: reposKey(orgId, projectId) }),
  });
}

export function useDeleteRepository(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (repositoryId: string) =>
      unwrap(
        api.DELETE(`${ORG}/projects/{project_id}/repositories/{repository_id}`, {
          params: { path: { org_id: orgId, project_id: projectId, repository_id: repositoryId } },
        }),
      ),
    onSuccess: () => qc.invalidateQueries({ queryKey: reposKey(orgId, projectId) }),
  });
}

// -- scans -------------------------------------------------------------------------------

const scansKey = (orgId: string, repositoryId: string) => ["source-scans", orgId, repositoryId] as const;

export function useScans(orgId: string, projectId: string, repositoryId: string) {
  return useQuery({
    queryKey: scansKey(orgId, repositoryId),
    queryFn: () =>
      unwrap(
        api.GET(`${ORG}/projects/{project_id}/repositories/{repository_id}/scans`, {
          params: {
            path: { org_id: orgId, project_id: projectId, repository_id: repositoryId },
            query: { limit: 20 },
          },
        }),
      ),
  });
}

/** The newest scan job of a repository, polled while it is queued or running. */
export function useLatestScanJob(orgId: string, repositoryId: string) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["jobs", orgId, repositoryId],
    queryFn: async () => {
      const page = await unwrap(
        api.GET(`${ORG}/jobs`, {
          params: { path: { org_id: orgId }, query: { resource_id: repositoryId, limit: 1 } },
        }),
      );
      const job = page.items[0];
      if (job?.status === "succeeded") {
        await qc.invalidateQueries({ queryKey: scansKey(orgId, repositoryId) });
      }
      return job ?? null;
    },
    refetchInterval: (query) => (isActive(query.state.data ?? undefined) ? 1500 : false),
  });
}

export function useStartScan(orgId: string, projectId: string, repositoryId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (ref: string | undefined) =>
      unwrap(
        api.POST(`${ORG}/projects/{project_id}/repositories/{repository_id}/scans`, {
          params: { path: { org_id: orgId, project_id: projectId, repository_id: repositoryId } },
          body: { ref: ref || null },
        }),
      ),
    onSuccess: (job: Job) => qc.setQueryData(["jobs", orgId, repositoryId], job),
  });
}

const scanPath = `${ORG}/projects/{project_id}/scans/{scan_id}` as const;

export function useScan(orgId: string, projectId: string, scanId: string) {
  return useQuery({
    queryKey: ["source-scan", orgId, scanId],
    staleTime: Infinity, // scans are immutable
    queryFn: () =>
      unwrap(
        api.GET(scanPath, { params: { path: { org_id: orgId, project_id: projectId, scan_id: scanId } } }),
      ),
  });
}

export function useTargets(orgId: string, projectId: string, scanId: string) {
  return useQuery({
    queryKey: ["source-scan", orgId, scanId, "targets"],
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${scanPath}/targets`, {
          params: { path: { org_id: orgId, project_id: projectId, scan_id: scanId } },
        }),
      ),
  });
}

type ComponentKind = "endpoint" | "job" | "orm_model" | "connection" | "migration";

export function useComponents(
  orgId: string,
  projectId: string,
  scanId: string,
  kind: ComponentKind | undefined,
  cursor?: string,
) {
  return useQuery({
    queryKey: ["source-scan", orgId, scanId, "components", kind ?? null, cursor ?? null],
    staleTime: Infinity,
    placeholderData: keepPreviousData,
    queryFn: () =>
      unwrap(
        api.GET(`${scanPath}/components`, {
          params: {
            path: { org_id: orgId, project_id: projectId, scan_id: scanId },
            query: { kind, cursor, limit: 100 },
          },
        }),
      ),
  });
}

export interface FactFilter {
  target?: string;
  target_kind?: "table" | "collection" | "key_pattern" | "model";
  operation?: "read" | "write" | "delete" | "ddl" | "maps" | "unknown";
  certainty?: "exact" | "inferred" | "uncertain";
  component_id?: string;
  cursor?: string;
}

export function useFacts(orgId: string, projectId: string, scanId: string, filter: FactFilter) {
  return useQuery({
    queryKey: ["source-scan", orgId, scanId, "facts", filter],
    staleTime: Infinity,
    placeholderData: keepPreviousData,
    queryFn: () =>
      unwrap(
        api.GET(`${scanPath}/facts`, {
          params: {
            path: { org_id: orgId, project_id: projectId, scan_id: scanId },
            query: { ...filter, limit: 100 },
          },
        }),
      ),
  });
}

export function useFiles(orgId: string, projectId: string, scanId: string, status?: string) {
  return useQuery({
    queryKey: ["source-scan", orgId, scanId, "files", status ?? null],
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${scanPath}/files`, {
          params: {
            path: { org_id: orgId, project_id: projectId, scan_id: scanId },
            query: { status, limit: 500 },
          },
        }),
      ),
  });
}

export const shortSha = (sha: string) => sha.slice(0, 10);

/** Makes the push webhook's secret, which is shown once, or removes the webhook. */
export function useWebhook(orgId: string, projectId: string, repositoryId: string) {
  const qc = useQueryClient();
  const params = { path: { org_id: orgId, project_id: projectId, repository_id: repositoryId } };
  const path = `${ORG}/projects/{project_id}/repositories/{repository_id}/webhook` as const;
  const onSuccess = () => qc.invalidateQueries({ queryKey: reposKey(orgId, projectId) });
  return {
    create: useMutation({ mutationFn: () => unwrap(api.POST(path, { params })), onSuccess }),
    remove: useMutation({ mutationFn: () => unwrap(api.DELETE(path, { params })), onSuccess }),
  };
}
