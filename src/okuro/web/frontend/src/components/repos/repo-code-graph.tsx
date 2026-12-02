import { useMemo, useState, useEffect, useRef, useCallback, type RefObject } from "react";
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  Handle,
  Position,
  useNodesState,
  type Node,
  type Edge,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import { useCanvasZoom, useFirstFitInsideChrome } from "@/components/graph/canvas";
import { Dock, dockZoomItem } from "@/components/ui/dock";
import { useGraphColorMode } from "@/lib/graph-theme";
import { Maximize2, Minimize2 } from "lucide-react";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { FrameOverlay } from "@/shell/components/PageTitle";
import {
  forceSimulation,
  forceManyBody,
  forceLink,
  forceCenter,
  forceCollide,
  type SimulationNodeDatum,
  type SimulationLinkDatum,
} from "d3-force";

/**
 * Dedicated file-level code graph for a single repo.
 *
 * Nodes = files, edges = structural links (calls/imports projected to file
 * level). Colored by architectural layer, sized by degree. This is the code
 * intelligence surface — distinct from the memory-centric /knowledge graph.
 *
 * THE DOCK (component.dock, owner K2B): the graph's one instrument, home
 * bottom-centre — its view group: Zoom (− · per cent · + · Fit in the line)
 * and Full screen. No zoom controls and no button in the canvas corner. The
 * first fit (and the one after a full-screen switch) frames the graph inside the
 * part the Dock and the shell leave free.
 */

export interface CodeGraphNode {
  id: string;
  label: string;
  path: string;
  layer: string | null;
  community: string | null;
  degree: number;
}

export interface CodeGraphEdge {
  source: string;
  target: string;
  weight: number;
}

// Layer palette — mirrors the /knowledge LAYER_COLOR so colors read the same
// across both surfaces (CSS-var space → theme-aware).
const LAYER_COLOR: Record<string, string> = {
  ui: "var(--color-accent)",
  api: "var(--color-info)",
  domain: "var(--color-success, #11d425)",
  data: "var(--color-warning)",
  infra: "var(--color-tertiary)",
  test: "var(--color-fg-muted)",
  docs: "var(--color-fg-tertiary)",
  config: "var(--color-fg-tertiary)",
  unknown: "var(--color-border)",
};

function layerColor(layer: string | null): string {
  return (layer && LAYER_COLOR[layer]) || "var(--color-border)";
}

function FileNode({ data, selected }: NodeProps) {
  const n = data as unknown as CodeGraphNode & { selected?: boolean };
  const color = layerColor(n.layer);
  return (
    <div
      className="rounded-sm border bg-surface px-2 py-1 text-fg"
      style={{
        borderLeft: `3px solid ${color}`,
        borderColor: selected ? "var(--color-accent)" : "var(--color-border-subtle)",
        boxShadow: selected ? "0 0 0 1px var(--color-accent)" : undefined,
      }}
      title={n.path}
    >
      <Handle type="target" position={Position.Top} className="!opacity-0" />
      <Handle type="source" position={Position.Bottom} className="!opacity-0" />
      <div className="max-w-[26rem] truncate text-xs font-medium">{n.label}</div>
      <div className="flex items-center gap-1 text-3xs case-label tracking-wider text-fg-muted">
        <span>{n.layer ?? "—"}</span>
        <span>· deg {n.degree}</span>
      </div>
    </div>
  );
}

const nodeTypes = { file: FileNode };

interface SimNode extends SimulationNodeDatum {
  id: string;
}
interface SimLink extends SimulationLinkDatum<SimNode> {
  source: string | SimNode;
  target: string | SimNode;
}

function runForceLayout(
  ids: string[],
  edges: CodeGraphEdge[],
): Map<string, { x: number; y: number }> {
  if (ids.length === 0) return new Map();
  const sim: SimNode[] = ids.map((id) => ({ id }));
  const idSet = new Set(ids);
  const links: SimLink[] = edges
    .filter((e) => idSet.has(e.source) && idSet.has(e.target))
    .map((e) => ({ source: e.source, target: e.target }));

  const s = forceSimulation(sim)
    .force("charge", forceManyBody().strength(-200))
    .force(
      "link",
      forceLink<SimNode, SimLink>(links).id((d) => d.id).distance(90).strength(0.55),
    )
    .force("center", forceCenter(0, 0).strength(0.05))
    .force("collide", forceCollide().radius(55))
    .stop();

  const ticks = Math.min(300, Math.max(120, Math.round(ids.length * 0.6)));
  for (let i = 0; i < ticks; i++) s.tick();

  const out = new Map<string, { x: number; y: number }>();
  for (const n of sim) out.set(n.id, { x: n.x ?? 0, y: n.y ?? 0 });
  return out;
}

export function RepoCodeGraph({
  nodes,
  edges,
  onSelect,
  selectedId,
}: {
  nodes: CodeGraphNode[];
  edges: CodeGraphEdge[];
  onSelect?: (id: string | null) => void;
  selectedId?: string | null;
}) {
  // R6 (372ccdb2): ONE theme bridge for every `@xyflow/react` mount in okuro.
  // The vendor sheet carries its own light and dark blocks and defaults to
  // `light`, so a mount without this draws a light canvas on the dark ground —
  // which is what made PEOPLE's nodes near-invisible circles before
  // `lib/graph-theme.ts` existed. Read ONCE into a const here: a hook called
  // inline in JSX sits one refactor away from a conditional-hook violation,
  // which is the trap the p4 DELIVER pane-gate adoption hit out loud.
  const graphColorMode = useGraphColorMode();
  const idSig = useMemo(
    () => nodes.map((n) => n.id).sort().join("|"),
    [nodes],
  );

  const positions = useMemo(() => {
    const ids = idSig ? idSig.split("|") : [];
    return runForceLayout(ids, edges);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idSig]);

  // Layout-derived nodes. selectedId is intentionally NOT a dep — selection is
  // patched below so user-dragged positions survive re-selection; a full
  // rebuild only happens when the data or force layout changes.
  const selectedIdRef = useRef(selectedId);
  selectedIdRef.current = selectedId;

  const baseNodes: Node[] = useMemo(
    () =>
      nodes.map((n) => {
        const p = positions.get(n.id) ?? { x: 0, y: 0 };
        return {
          id: n.id,
          type: "file",
          position: p,
          data: n as unknown as Record<string, unknown>,
        };
      }),
    [nodes, positions],
  );

  // Nodes live in RF-managed state so onNodesChange (drag) can mutate them.
  const [rfNodes, setRfNodes, onNodesChange] = useNodesState<Node>([]);

  // Rebuild on data/layout change, preserving current selection.
  useEffect(() => {
    const sel = selectedIdRef.current;
    setRfNodes(baseNodes.map((n) => ({ ...n, selected: n.id === sel })));
  }, [baseNodes, setRfNodes]);

  // Patch only the selection flag — keeps dragged positions intact.
  useEffect(() => {
    setRfNodes((nds) =>
      nds.map((n) => {
        const want = n.id === selectedId;
        return n.selected === want ? n : { ...n, selected: want };
      }),
    );
  }, [selectedId, setRfNodes]);

  // Fullscreen overlay toggle.
  const [isFull, setIsFull] = useState(false);
  useEffect(() => {
    if (!isFull) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setIsFull(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [isFull]);
  /* Fullscreen renders the graph in the frame's overlay layer, so the toggle is
     a NEW button on each side of the switch: the one in view takes focus — a
     frame later, once the new Dock has measured its surface and shows. */
  const toggleRef = useRef<HTMLElement | null>(null);
  const wasFull = useRef(false);
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    const focus = isFull || wasFull.current;
    wasFull.current = isFull;
    if (!focus) return undefined;
    const raf = requestAnimationFrame(() => toggleRef.current?.focus({ preventScroll: true }));
    return () => cancelAnimationFrame(raf);
  }, [isFull]);

  // Highlight edges touching the selected node.
  const neighborIds = useMemo(() => {
    if (!selectedId) return new Set<string>();
    const s = new Set<string>();
    for (const e of edges) {
      if (e.source === selectedId) s.add(e.target);
      if (e.target === selectedId) s.add(e.source);
    }
    return s;
  }, [edges, selectedId]);

  const rfEdges: Edge[] = useMemo(
    () =>
      edges.map((e, i) => {
        const active =
          !!selectedId && (e.source === selectedId || e.target === selectedId);
        return {
          id: `e${i}`,
          source: e.source,
          target: e.target,
          style: {
            stroke: active ? "var(--color-accent)" : "var(--color-fg-muted)",
            strokeWidth: active ? 2 : Math.min(3, 0.6 + e.weight * 0.25),
            opacity: selectedId ? (active ? 0.9 : 0.12) : 0.35,
          },
        };
      }),
    [edges, selectedId],
  );
  void neighborIds;

  if (nodes.length === 0) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-fg-muted">
        No code-graph edges — the repo may be a flat set of files.
      </div>
    );
  }

  const graph = (
    <ReactFlowProvider>
      <ReactFlow
        colorMode={graphColorMode}
        nodes={rfNodes}
        edges={rfEdges}
        nodeTypes={nodeTypes}
        onNodesChange={onNodesChange}
        nodesDraggable
        // no fitView here: the first fit is the Dock's useFirstFitInsideChrome, inside the chrome
        minZoom={0.05}
        proOptions={{ hideAttribution: true }}
        onNodeClick={(_e, node) => onSelect?.(node.id)}
        onPaneClick={() => onSelect?.(null)}
      >
        <Background gap={20} />
      </ReactFlow>
      <CodeGraphDock surfaceRef={surfaceRef} isFull={isFull} toggleRef={toggleRef} onFull={() => setIsFull((v) => !v)} />
    </ReactFlowProvider>
  );

  /* FULLSCREEN LEAVES THE LEAF — `fixed inset-0` inside the leaf scroller is
     fixed to the scrolled page (measured y=-356 at 1366 with the repo page
     scrolled to the bottom), so the fullscreen graph renders in the frame's
     overlay layer. Switching remounts React Flow (and its Dock), which re-fits
     the view; node state lives here, above it, and survives. */
  return isFull ? (
    <FrameOverlay takeFocus={false}>
      <div ref={surfaceRef} className="fixed inset-0 z-50 bg-surface">{graph}</div>
    </FrameOverlay>
  ) : (
    <div ref={surfaceRef} className="relative h-full w-full">{graph}</div>
  );
}

/** The graph's Dock: inside the provider (the zoom is this canvas's), beside React Flow's
 *  element in the graph's box, so its home slot is the inset every Fit keeps clear. */
function CodeGraphDock({ surfaceRef, isFull, toggleRef, onFull }: {
  surfaceRef: RefObject<HTMLDivElement | null>;
  isFull: boolean;
  /** the Full screen button, for the focus that follows the switch */
  toggleRef: RefObject<HTMLElement | null>;
  onFull(): void;
}) {
  const zoom = useCanvasZoom();
  useFirstFitInsideChrome();
  const { ref: coDock } = useCopresenceTarget("ui:repos.graph-dock", "Code graph tools");
  const { ref: coZoom } = useCopresenceTarget("ui:repos.graph-zoom", "Zoom");
  const { ref: coFull } = useCopresenceTarget("ui:repos.graph-full", "Full screen");
  const fullRef = useCallback((el: HTMLElement | null) => {
    toggleRef.current = el;
    const off = coFull(el);
    return () => {
      if (toggleRef.current === el) toggleRef.current = null;
      if (typeof off === "function") off();
    };
  }, [coFull, toggleRef]);
  return (
    <Dock id="repo-graph" label="Code graph tools" containerRef={surfaceRef} rootRef={coDock} canvasOverlay
      groups={[{ id: "view", items: [
        dockZoomItem({ ...zoom, memberRef: coZoom }),
        { id: "fullscreen", icon: isFull ? Minimize2 : Maximize2, memberRef: fullRef,
          label: isFull ? "Leave full screen (Esc)" : "Full screen", onSelect: onFull },
      ] }]} />
  );
}
