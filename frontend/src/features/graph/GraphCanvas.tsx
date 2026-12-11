import {
  Background,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  ReactFlowProvider,
  useReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/style.css";
import clsx from "clsx";
import ELK from "elkjs/lib/elk.bundled.js";
import { useEffect, useMemo, useState } from "react";
import type { GraphEdge, GraphNode, Subgraph } from "./hooks";

const NODE_WIDTH = 210;
const NODE_HEIGHT = 52;

/** Edge style per certainty: confirmed solid, inferred dashed, uncertain dotted amber. */
export const CERTAINTY_STYLE: Record<string, { stroke: string; strokeDasharray?: string }> = {
  confirmed: { stroke: "#34d399" },
  inferred: { stroke: "#38bdf8", strokeDasharray: "6 4" },
  uncertain: { stroke: "#fbbf24", strokeDasharray: "2 4" },
};

type GraphNodeData = { node: GraphNode; centre: boolean; [key: string]: unknown };

function DependencyNode({ data, selected }: NodeProps<Node<GraphNodeData>>) {
  const { node, centre } = data;
  const missing = node.status !== "present";
  return (
    <div
      className={clsx(
        "rounded-md border px-2 py-1.5 text-left text-[11px] shadow",
        node.layer === "database" ? "bg-indigo-950/90" : "bg-slate-900/95",
        missing ? "border-dashed border-rose-400/70" : node.layer === "database" ? "border-indigo-500/50" : "border-slate-600",
        centre && "ring-2 ring-sky-400",
        selected && "ring-2 ring-slate-100",
      )}
      style={{ width: NODE_WIDTH, minHeight: NODE_HEIGHT }}
      title={node.key}
    >
      <Handle type="target" position={Position.Left} className="!bg-slate-500" />
      <div className="flex items-center justify-between gap-1 text-[10px] uppercase tracking-wide text-slate-400">
        <span>{node.kind.replaceAll("_", " ")}</span>
        {missing ? <span className="text-rose-300">{node.status.replace("_", " ")}</span> : null}
      </div>
      <div className="truncate font-medium text-slate-100">{node.label}</div>
      <Handle type="source" position={Position.Right} className="!bg-slate-500" />
    </div>
  );
}

const nodeTypes = { dependency: DependencyNode };
const elk = new ELK();

async function layout(subgraph: Subgraph): Promise<Map<number, { x: number; y: number }>> {
  const ids = new Set(subgraph.nodes.map((n) => n.id));
  const result = await elk.layout({
    id: "root",
    layoutOptions: {
      "elk.algorithm": "layered",
      "elk.direction": "RIGHT",
      "elk.layered.spacing.nodeNodeBetweenLayers": "70",
      "elk.spacing.nodeNode": "18",
    },
    children: subgraph.nodes.map((n) => ({ id: String(n.id), width: NODE_WIDTH, height: NODE_HEIGHT })),
    edges: subgraph.edges
      .filter((e) => ids.has(e.src) && ids.has(e.dst))
      .map((e) => ({ id: String(e.id), sources: [String(e.src)], targets: [String(e.dst)] })),
  });
  const positions = new Map<number, { x: number; y: number }>();
  for (const child of result.children ?? []) {
    positions.set(Number(child.id), { x: child.x ?? 0, y: child.y ?? 0 });
  }
  return positions;
}

function toFlowEdge(e: GraphEdge, selectedEdge: number | null): Edge {
  const style = CERTAINTY_STYLE[e.certainty] ?? { stroke: "#fbbf24", strokeDasharray: "2 4" };
  return {
    id: String(e.id),
    source: String(e.src),
    target: String(e.dst),
    label: e.kind,
    labelStyle: { fill: "#94a3b8", fontSize: 10 },
    labelBgStyle: { fill: "#0f172a" },
    style: { ...style, strokeWidth: e.id === selectedEdge ? 3 : 1.5 },
    markerEnd: { type: MarkerType.ArrowClosed, color: style.stroke },
    ariaLabel: `${e.kind} edge, ${e.certainty}`,
  };
}

interface CanvasProps {
  subgraph: Subgraph;
  selectedEdge: number | null;
  onSelectNode: (id: number) => void;
  onSelectEdge: (id: number) => void;
}

function Canvas({ subgraph, selectedEdge, onSelectNode, onSelectEdge }: CanvasProps) {
  const [positions, setPositions] = useState<Map<number, { x: number; y: number }> | null>(null);
  const [layoutError, setLayoutError] = useState<string | null>(null);
  const flow = useReactFlow();

  useEffect(() => {
    let cancelled = false;
    layout(subgraph)
      .then((p) => {
        if (cancelled) return;
        setPositions(p);
        setLayoutError(null);
        requestAnimationFrame(() => void flow.fitView({ padding: 0.15, duration: 200 }));
      })
      .catch((error: unknown) => {
        if (!cancelled) setLayoutError(error instanceof Error ? error.message : "layout failed");
      });
    return () => {
      cancelled = true;
    };
  }, [subgraph, flow]);

  const nodes = useMemo<Node<GraphNodeData>[]>(
    () =>
      subgraph.nodes.map((n) => ({
        id: String(n.id),
        type: "dependency",
        position: positions?.get(n.id) ?? { x: 0, y: 0 },
        data: { node: n, centre: n.id === subgraph.centre },
      })),
    [subgraph, positions],
  );
  const edges = useMemo(() => subgraph.edges.map((e) => toFlowEdge(e, selectedEdge)), [subgraph, selectedEdge]);

  if (layoutError) return <p className="p-4 text-sm text-rose-300">Graph layout failed: {layoutError}</p>;
  return (
    <ReactFlow
      nodes={positions ? nodes : []}
      edges={positions ? edges : []}
      nodeTypes={nodeTypes}
      nodesConnectable={false}
      nodesDraggable
      minZoom={0.1}
      forceColorMode="dark"
      onNodeClick={(_, n) => onSelectNode(Number(n.id))}
      onEdgeClick={(_, e) => onSelectEdge(Number(e.id))}
      proOptions={{ hideAttribution: false }}
    >
      <Background gap={24} color="#1e293b" />
      <Controls showInteractive={false} />
    </ReactFlow>
  );
}

/** The neighbourhood of one node, laid out left to right with ELK. */
export function GraphCanvas(props: CanvasProps) {
  return (
    <div className="h-[560px] w-full overflow-hidden rounded-lg border border-slate-800 bg-slate-950" data-testid="graph-canvas">
      <ReactFlowProvider>
        <Canvas {...props} />
      </ReactFlowProvider>
    </div>
  );
}

export default GraphCanvas;
