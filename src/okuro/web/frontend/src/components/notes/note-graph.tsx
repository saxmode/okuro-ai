import { useEffect, useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  ReactFlow,
  ReactFlowProvider,
  type Edge,
  type Node,
} from "@xyflow/react";
import * as dagre from "@dagrejs/dagre";
import "@xyflow/react/dist/style.css";
import { useGraphColorMode } from "@/lib/graph-theme";
import { useCanvasZoom } from "@/components/graph/canvas";

/** This graph's camera for the page's Dock zoom tool (dockZoomItem; owner K2B: zoom is a
 *  view tool in the Dock, never canvas-corner controls). */
export interface NoteGraphZoom { zoom: number; onZoom(z: number): void; onFit(): void }

interface GraphNode {
  id: string;
  title: string;
}
interface GraphEdge {
  source: string;
  target: string;
}

interface NoteGraphProps {
  nodes: GraphNode[];
  edges: GraphEdge[];
  activeId: string | null;
  onSelect: (id: string) => void;
  /** the graph's zoom, handed to the page's Dock while the graph is mounted (null when it goes) */
  onZoomTool?: (z: NoteGraphZoom | null) => void;
}

const NODE_W = 168;
const NODE_H = 36;

/** Obsidian-style link graph. Dagre lays nodes out left→right; clicking a node
 *  opens that note. Note→note edges only (ghost links have no target). */
function GraphInner({ nodes, edges, activeId, onSelect, onZoomTool }: NoteGraphProps) {
  const zoomTool = useCanvasZoom();
  useEffect(() => { onZoomTool?.(zoomTool); }, [zoomTool, onZoomTool]);
  useEffect(() => () => onZoomTool?.(null), [onZoomTool]);
  // R6 (372ccdb2): ONE theme bridge for every `@xyflow/react` mount in okuro.
  // The vendor sheet carries its own light and dark blocks and defaults to
  // `light`, so a mount without this draws a light canvas on the dark ground —
  // which is what made PEOPLE's nodes near-invisible circles before
  // `lib/graph-theme.ts` existed. Read ONCE into a const here: a hook called
  // inline in JSX sits one refactor away from a conditional-hook violation,
  // which is the trap the p4 DELIVER pane-gate adoption hit out loud.
  const graphColorMode = useGraphColorMode();
  const { rfNodes, rfEdges } = useMemo(() => {
    const g = new dagre.graphlib.Graph();
    g.setDefaultEdgeLabel(() => ({}));
    g.setGraph({ rankdir: "LR", nodesep: 24, ranksep: 64 });
    nodes.forEach((n) => g.setNode(n.id, { width: NODE_W, height: NODE_H }));
    edges.forEach((e) => g.setEdge(e.source, e.target));
    dagre.layout(g);

    const rfNodes: Node[] = nodes.map((n) => {
      const pos = g.node(n.id);
      const active = n.id === activeId;
      return {
        id: n.id,
        position: { x: (pos?.x ?? 0) - NODE_W / 2, y: (pos?.y ?? 0) - NODE_H / 2 },
        data: { label: n.title || "Untitled" },
        style: {
          width: NODE_W,
          fontSize: 12,
          padding: "6px 10px",
          borderRadius: 8,
          border: `1px solid ${active ? "var(--color-accent)" : "var(--color-border)"}`,
          background: active ? "var(--color-accent-subtle)" : "var(--color-surface-elevated)",
          color: "var(--color-fg-primary)",
          textAlign: "center" as const,
          overflow: "hidden",
          textOverflow: "ellipsis",
          whiteSpace: "nowrap" as const,
        },
      };
    });
    const rfEdges: Edge[] = edges.map((e, i) => ({
      id: `${e.source}->${e.target}-${i}`,
      source: e.source,
      target: e.target,
      style: { stroke: "var(--color-border-hover)" },
      animated: false,
    }));
    return { rfNodes, rfEdges };
  }, [nodes, edges, activeId]);

  return (
    <ReactFlow
      colorMode={graphColorMode}
      nodes={rfNodes}
      edges={rfEdges}
      onNodeClick={(_, node) => onSelect(node.id)}
      fitView
      nodesDraggable={false}
      nodesConnectable={false}
      elementsSelectable
      proOptions={{ hideAttribution: true }}
      minZoom={0.2}
    >
      <Background variant={BackgroundVariant.Dots} gap={22} size={1} color="var(--color-border-subtle)" />
      {/* zoom is the page Dock's view tool (owner K2B) — no zoom controls in the canvas corner */}
    </ReactFlow>
  );
}

export function NoteGraph(props: NoteGraphProps) {
  if (props.nodes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center text-xs text-tertiary">
        No notes to graph yet.
      </div>
    );
  }
  return (
    <ReactFlowProvider>
      <GraphInner {...props} />
    </ReactFlowProvider>
  );
}
