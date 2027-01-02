import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError, unwrap, type Schemas } from "../../lib/api";
import { isActive, type Job } from "../schemas/hooks";

export type GraphDetail = Schemas["GraphDetailOut"];
export type GraphNode = Schemas["NodeOut"];
export type GraphEdge = Schemas["EdgeOut"];
export type EdgeDetail = Schemas["EdgeDetailOut"];
export type NodeDetail = Schemas["NodeDetailOut"];
export type Subgraph = Schemas["SubgraphOut"];
export type BlastRadius = Schemas["BlastRadiusOut"];
export type Traversal = Schemas["TraversalOut"];
export type Reached = Schemas["ReachedOut"];
export type Step = Schemas["StepOut"];
export type Certainty = GraphEdge["certainty"];

const PROJECT = "/api/v1/organizations/{org_id}/projects/{project_id}" as const;
const GRAPH = `${PROJECT}/graphs/{graph_id}` as const;
const NODE = `${GRAPH}/nodes/{node_id}` as const;

/** API limits (see the backend): node search pages hold at most 100 nodes. */
export const SEARCH_LIMIT = 50;
export const NEIGHBOURHOOD_LIMIT = 80;
export const BLAST_RADIUS_LIMIT = 500;

const graphKey = (orgId: string, projectId: string) => ["graph", orgId, projectId] as const;

/** The project's newest graph, or null when none has been built. */
export function useLatestGraph(orgId: string, projectId: string) {
  return useQuery({
    queryKey: [...graphKey(orgId, projectId), "latest"],
    enabled: Boolean(projectId),
    queryFn: async () => {
      try {
        return await unwrap(
          api.GET(GRAPH, {
            params: { path: { org_id: orgId, project_id: projectId, graph_id: "latest" } },
          }),
        );
      } catch (error) {
        if (error instanceof ApiError && error.status === 404) return null;
        throw error;
      }
    },
  });
}

/** The newest graph build job of the project, polled while queued or running. */
export function useGraphBuildJob(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useQuery({
    queryKey: ["jobs", orgId, projectId, "graph"],
    enabled: Boolean(projectId),
    queryFn: async () => {
      const page = await unwrap(
        api.GET("/api/v1/organizations/{org_id}/jobs", {
          params: { path: { org_id: orgId }, query: { resource_id: projectId, limit: 1 } },
        }),
      );
      const job = page.items[0] ?? null;
      if (job?.status === "succeeded") {
        await qc.invalidateQueries({ queryKey: [...graphKey(orgId, projectId), "latest"] });
      }
      return job;
    },
    refetchInterval: (query) => (isActive(query.state.data ?? undefined) ? 1500 : false),
  });
}

export function useBuildGraph(orgId: string, projectId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () =>
      unwrap(
        api.POST(`${PROJECT}/graphs/build`, {
          params: { path: { org_id: orgId, project_id: projectId } },
        }),
      ),
    onSuccess: (job: Job) => qc.setQueryData(["jobs", orgId, projectId, "graph"], job),
  });
}

export interface NodeFilters {
  q: string;
  kind?: string;
  layer?: "application" | "database";
  status?: "present" | "not_found" | "unresolved";
}

export function useNodeSearch(orgId: string, projectId: string, graphId: string | undefined, f: NodeFilters) {
  return useQuery({
    queryKey: ["graph-nodes", orgId, graphId, f],
    enabled: Boolean(graphId),
    placeholderData: keepPreviousData,
    staleTime: Infinity, // graphs are immutable
    queryFn: () =>
      unwrap(
        api.GET(`${GRAPH}/nodes`, {
          params: {
            path: { org_id: orgId, project_id: projectId, graph_id: graphId ?? "" },
            query: {
              q: f.q || undefined,
              kind: f.kind || undefined,
              layer: f.layer,
              status: f.status,
              limit: SEARCH_LIMIT,
            },
          },
        }),
      ),
  });
}

function nodePath(orgId: string, projectId: string, graphId: string, nodeId: number) {
  return { org_id: orgId, project_id: projectId, graph_id: graphId, node_id: nodeId };
}

export function useNodeDetail(orgId: string, projectId: string, graphId: string | undefined, nodeId: number | null) {
  return useQuery({
    queryKey: ["graph-node", orgId, graphId, nodeId],
    enabled: Boolean(graphId) && nodeId !== null,
    staleTime: Infinity,
    queryFn: () =>
      unwrap(api.GET(NODE, { params: { path: nodePath(orgId, projectId, graphId ?? "", nodeId ?? 0) } })),
  });
}

export function useNeighbourhood(
  orgId: string,
  projectId: string,
  graphId: string | undefined,
  nodeId: number | null,
  depth: number,
) {
  return useQuery({
    queryKey: ["graph-neighbourhood", orgId, graphId, nodeId, depth],
    enabled: Boolean(graphId) && nodeId !== null,
    staleTime: Infinity,
    placeholderData: keepPreviousData,
    queryFn: () =>
      unwrap(
        api.GET(`${NODE}/neighbourhood`, {
          params: {
            path: nodePath(orgId, projectId, graphId ?? "", nodeId ?? 0),
            query: { depth, limit: NEIGHBOURHOOD_LIMIT },
          },
        }),
      ),
  });
}

export function useBlastRadius(orgId: string, projectId: string, graphId: string | undefined, nodeId: number | null, enabled: boolean) {
  return useQuery({
    queryKey: ["graph-blast", orgId, graphId, nodeId],
    enabled: enabled && Boolean(graphId) && nodeId !== null,
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${NODE}/blast-radius`, {
          params: {
            path: nodePath(orgId, projectId, graphId ?? "", nodeId ?? 0),
            query: { limit: BLAST_RADIUS_LIMIT },
          },
        }),
      ),
  });
}

export function useDependencies(orgId: string, projectId: string, graphId: string | undefined, nodeId: number | null, enabled: boolean) {
  return useQuery({
    queryKey: ["graph-deps", orgId, graphId, nodeId],
    enabled: enabled && Boolean(graphId) && nodeId !== null,
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${NODE}/dependencies`, {
          params: {
            path: nodePath(orgId, projectId, graphId ?? "", nodeId ?? 0),
            query: { limit: BLAST_RADIUS_LIMIT },
          },
        }),
      ),
  });
}

export function useEdgeDetail(orgId: string, projectId: string, graphId: string | undefined, edgeId: number | null) {
  return useQuery({
    queryKey: ["graph-edge", orgId, graphId, edgeId],
    enabled: Boolean(graphId) && edgeId !== null,
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${GRAPH}/edges/{edge_id}`, {
          params: {
            path: { org_id: orgId, project_id: projectId, graph_id: graphId ?? "", edge_id: edgeId ?? 0 },
          },
        }),
      ),
  });
}

export function usePath(orgId: string, projectId: string, graphId: string, from: number, to: number | null) {
  return useQuery({
    queryKey: ["graph-path", orgId, graphId, from, to],
    enabled: to !== null && to !== from,
    staleTime: Infinity,
    queryFn: () =>
      unwrap(
        api.GET(`${GRAPH}/path`, {
          params: {
            path: { org_id: orgId, project_id: projectId, graph_id: graphId },
            query: { from, to: to ?? 0 },
          },
        }),
      ),
  });
}
