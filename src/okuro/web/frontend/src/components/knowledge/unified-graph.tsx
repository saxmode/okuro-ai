/**
 * UnifiedGraph — React Flow canvas over a unified knowledge graph payload.
 *
 * Layout: d3-force (force-directed). Runs synchronously on node-set change.
 * Layout-switching (radial / hierarchical) is intentionally deferred — adding
 * a switcher button is cheap once we know force is the right default in
 * practice. Spatial memory is preserved: positions are NOT re-computed when
 * filters narrow the visible set, only when the underlying node IDs change.
 *
 * Visual encoding (locked here, not theming — these ARE the semantics):
 *   - Hue:   memory=accent, thought=warning, artifact=info,
 *            progress=tertiary, kg_entity=secondary
 *   - Opacity: maps confidence (0.5–1.0)
 *   - Border: supersedes-chain head gets accent ring
 *   - Edge:  solid=parent, dashed=supersedes, dotted=tunnel,
 *            thick=memory_ref, labeled=kg_triple, thin-tertiary=progress_ref
 *
 * THE DOCK (component.dock, owner K2B): the graph's one instrument, home
 * bottom-centre — its view group: Legend (shows the key top-right, accent ring
 * while it shows) and Zoom (− · per cent · + · Fit in the line); no zoom
 * controls and no legend toggle in the canvas corner. The first fit frames the
 * graph inside the part the Dock and the shell leave free.
 */

import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { Info, Network } from "lucide-react";
import { useCanvasZoom, useFirstFitInsideChrome } from "@/components/graph/canvas";
import { Dock, dockZoomItem } from "@/components/ui/dock";
import { useGraphColorMode } from "@/lib/graph-theme";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import {
  ReactFlow,
  ReactFlowProvider,
  Background,
  Handle,
  Position,
  useReactFlow,
  type Node,
  type Edge,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import {
  forceSimulation,
  forceManyBody,
  forceLink,
  forceCenter,
  forceCollide,
  type SimulationNodeDatum,
  type SimulationLinkDatum,
} from "d3-force";
import type {
  KnowledgeNode,
  KnowledgeEdge,
  KnowledgeNodeType,
} from "@/types/knowledge";
import { cn } from "@/lib/utils";

interface UnifiedGraphProps {
  nodes: KnowledgeNode[];
  edges: KnowledgeEdge[];
  onSelect?: (nodeId: string | null) => void;
  selectedId?: string | null;
}

const TYPE_CLASS: Record<KnowledgeNodeType, string> = {
  memory: "bg-accent-subtle text-accent",
  thought: "bg-warning/15 text-warning",
  artifact: "bg-info/15 text-info",
  progress: "bg-surface-subtle text-tertiary",
  kg_entity: "bg-surface-subtle text-fg-muted",
};

// Layer palette for code_ref entities. Overrides TYPE_CLASS when n.layer is set.
// Kept in CSS-var space so dark/light themes pick up the right token.
export const LAYER_COLOR: Record<string, string> = {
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

const TYPE_LABEL_SHORT: Record<KnowledgeNodeType, string> = {
  memory: "MEM",
  thought: "THG",
  artifact: "ART",
  progress: "PRG",
  kg_entity: "KGE",
};

// ── Custom node renderer ─────────────────────────────────────────────

function KnowledgeNodeCard({ data, selected }: NodeProps) {
  const n = data as unknown as KnowledgeNode & { selected?: boolean };
  const opacity =
    n.confidence == null ? 1 : 0.5 + 0.5 * Math.max(0, Math.min(1, n.confidence));
  const layerColor =
    n.type === "kg_entity" && n.layer ? LAYER_COLOR[n.layer] ?? undefined : undefined;
  return (
    <div
      className={cn(
        "min-w-[17rem] max-w-[28rem] rounded-sm border bg-surface px-2 py-1.5 transition-shadow",
        // When a layer color is applied we drop TYPE_CLASS's bg/text so the
        // border accent does the lifting instead of competing colors.
        layerColor ? "text-fg" : TYPE_CLASS[n.type],
        selected ? "border-accent ring-1 ring-accent" : "border-border-subtle",
        n.is_supersedes_head ? "outline outline-1 outline-accent/40" : "",
      )}
      style={{
        opacity,
        ...(layerColor && !selected
          ? { borderLeft: `3px solid ${layerColor}` }
          : {}),
      }}
    >
      {/* invisible handles — needed for React Flow edges */}
      <Handle type="target" position={Position.Top} className="!opacity-0" />
      <Handle type="source" position={Position.Bottom} className="!opacity-0" />

      <div className="flex items-center justify-between gap-1 text-2xs case-label tracking-wider">
        <span className="font-mono">{TYPE_LABEL_SHORT[n.type]}</span>
        {n.project && (
          <span className="font-mono text-tertiary truncate max-w-[14rem]">
            {n.project}
          </span>
        )}
      </div>
      <div className="mt-0.5 truncate text-xs font-medium text-fg">
        {n.topic ? `[${n.topic}] ` : ""}
        {n.label}
      </div>
      {n.type === "kg_entity" && n.layer && (
        <div className="mt-0.5 text-3xs case-label tracking-wider text-fg-muted">
          {n.layer}
        </div>
      )}
    </div>
  );
}

const nodeTypes = { knowledge: KnowledgeNodeCard };

// ── d3-force layout ──────────────────────────────────────────────────

interface SimNode extends SimulationNodeDatum {
  id: string;
}

interface SimLink extends SimulationLinkDatum<SimNode> {
  source: string | SimNode;
  target: string | SimNode;
}

function runForceLayout(
  nodeIds: string[],
  edges: KnowledgeEdge[],
): Map<string, { x: number; y: number }> {
  if (nodeIds.length === 0) return new Map();

  const sim: SimNode[] = nodeIds.map((id) => ({ id }));
  const idSet = new Set(nodeIds);
  const links: SimLink[] = edges
    .filter((e) => idSet.has(e.source) && idSet.has(e.target))
    .map((e) => ({ source: e.source, target: e.target }));

  const radius = Math.sqrt(nodeIds.length) * 28;

  const sim2 = forceSimulation(sim)
    .force("charge", forceManyBody().strength(-180))
    .force(
      "link",
      forceLink<SimNode, SimLink>(links).id((d) => d.id).distance(85).strength(0.6),
    )
    .force("center", forceCenter(0, 0).strength(0.05))
    .force("collide", forceCollide().radius(45))
    .stop();

  // Run synchronously — tick count tuned for 200-500 nodes
  const ticks = Math.min(300, Math.max(120, Math.round(nodeIds.length * 0.6)));
  for (let i = 0; i < ticks; i++) sim2.tick();

  const out = new Map<string, { x: number; y: number }>();
  for (const n of sim) {
    out.set(n.id, { x: n.x ?? 0, y: n.y ?? 0 });
  }
  // Use radius for fitView heuristic later if needed
  void radius;
  return out;
}

// ── Edge styling ─────────────────────────────────────────────────────

const EDGE_COLOR = {
  parent: "var(--color-info)",
  supersedes: "var(--color-warning)",
  memory_ref: "var(--color-accent)",
  tunnel: "var(--color-fg-tertiary)",
  kg_triple: "var(--color-fg-muted)",
  progress_ref: "var(--color-fg-tertiary)",
} as const;

const EDGE_DASH = {
  parent: undefined,
  supersedes: "6 4",
  memory_ref: undefined,
  tunnel: "2 4",
  kg_triple: undefined,
  progress_ref: "3 3",
} as const;

const EDGE_WIDTH = {
  parent: 1.5,
  supersedes: 1.2,
  memory_ref: 2,
  tunnel: 1,
  kg_triple: 1,
  progress_ref: 1,
} as const;

// ── The lens (owner D15 A, 2026-11-27) ───────────────────────────────
//
// Measured: 841 nodes span ~9,600 flow px and fit whole only at 2 % zoom (cards
// 3–5 px dots). A big graph opens on its most connected nodes; the Dock's
// "Most connected" tool shows all of them. The picked node always stays in.

export const LENS_SIZE = 200;

export function lensOf<N extends { id: string }>(nodes: readonly N[], edges: readonly KnowledgeEdge[],
  keep: string | null | undefined, size = LENS_SIZE): { nodes: N[]; edges: KnowledgeEdge[] } {
  if (nodes.length <= size) return { nodes: [...nodes], edges: [...edges] };
  const ids = new Set(nodes.map((n) => n.id));
  const degree = new Map<string, number>();
  for (const e of edges) {
    if (!ids.has(e.source) || !ids.has(e.target)) continue;
    degree.set(e.source, (degree.get(e.source) ?? 0) + 1);
    degree.set(e.target, (degree.get(e.target) ?? 0) + 1);
  }
  // most connected first; ties keep the caller's order (stable sort)
  const ranked = nodes.map((n, i) => ({ n, i })).sort((a, b) => (degree.get(b.n.id) ?? 0) - (degree.get(a.n.id) ?? 0) || a.i - b.i);
  const kept = new Set(ranked.slice(0, size).map((r) => r.n.id));
  if (keep && ids.has(keep)) kept.add(keep);
  return {
    nodes: nodes.filter((n) => kept.has(n.id)),
    edges: edges.filter((e) => kept.has(e.source) && kept.has(e.target)),
  };
}

// ── Main component ───────────────────────────────────────────────────

export function UnifiedGraph({
  nodes: allNodes,
  edges: allEdges,
  onSelect,
  selectedId,
}: UnifiedGraphProps) {
  const [lens, setLens] = useState(true);
  const big = allNodes.length > LENS_SIZE;
  const { nodes, edges } = useMemo(
    () => (lens && big ? lensOf(allNodes, allEdges, selectedId) : { nodes: allNodes, edges: allEdges }),
    [lens, big, allNodes, allEdges, selectedId],
  );
  const graphColorMode = useGraphColorMode();
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  /** The key (what the colours and the lines mean): the Dock's Legend shows it. */
  const [legend, setLegend] = useState(false);
  // Stable signature of node ids so we only re-layout when the set changes.
  const idSig = useMemo(
    () => nodes.map((n) => n.id).sort().join("|"),
    [nodes],
  );

  const positions = useMemo(() => {
    const ids = idSig ? idSig.split("|") : [];
    return runForceLayout(ids, edges);
    // edges intentionally excluded from dep: layout settles on first run;
    // re-layout only when id-set changes. Edge churn within a fixed node set
    // (e.g. filter toggle that hides edges) does NOT move nodes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [idSig]);

  const rfNodes: Node[] = useMemo(
    () =>
      nodes.map((n) => {
        const p = positions.get(n.id) ?? { x: 0, y: 0 };
        return {
          id: n.id,
          type: "knowledge",
          position: p,
          data: n as unknown as Record<string, unknown>,
          selected: n.id === selectedId,
        };
      }),
    [nodes, positions, selectedId],
  );

  const rfEdges: Edge[] = useMemo(
    () =>
      edges.map((e) => ({
        id: e.id,
        source: e.source,
        target: e.target,
        type: "default",
        label: e.type === "kg_triple" || e.type === "tunnel" ? e.label ?? undefined : undefined,
        labelStyle: {
          fill: "var(--color-fg-tertiary)",
          fontSize: 9,
          fontFamily: "var(--font-mono, 'JetBrains Mono', ui-monospace, 'SF Mono', 'Cascadia Code', 'Roboto Mono', Menlo, Monaco, Consolas, 'Liberation Mono', 'Courier New', monospace)",
        },
        labelBgStyle: { fill: "var(--color-surface)" },
        labelBgPadding: [3, 1] as [number, number],
        style: {
          stroke: EDGE_COLOR[e.type] ?? "var(--color-border)",
          strokeWidth: EDGE_WIDTH[e.type] ?? 1,
          strokeDasharray: EDGE_DASH[e.type],
          opacity: 0.7,
        },
      })),
    [edges],
  );

  /* THE CALLER SIZES THE CANVAS, AND THE GROUND SHOWS THROUGH IT.
     Was `h-[leaf*0.68]` + `bg-surface-subtle`: measured 2026-11-02 the box
     stopped 300-670px short of its column (1440..2560 wide) and painted
     rgb(11,11,11) over a transparent chain — the only one of the seven
     <ReactFlow> mounts whose wrapper paints a ground. The `--xy-*` bridge
     (globals.css) already makes the canvas itself transparent. */
  return (
    <div ref={surfaceRef} className="relative h-full w-full overflow-hidden rounded-sm border border-border-subtle">
      <ReactFlowProvider>
        <ReactFlow
          nodes={rfNodes}
          edges={rfEdges}
          nodeTypes={nodeTypes}
          // no fitView here: the first fit is the Dock's useFirstFitInsideChrome, inside the chrome
          minZoom={0.1}
          maxZoom={2.5}
          proOptions={{ hideAttribution: true }}
          nodesDraggable
          nodesConnectable={false}
          elementsSelectable
          onNodeClick={(_, node) => onSelect?.(node.id)}
          onPaneClick={() => onSelect?.(null)}
          /* WAS THE LITERAL "dark", which is a D1 violation in the other
             direction: correct on the dark ground, wrong on the light one.
             `lib/graph-theme.ts` is the one place this question is
             answered now — see its header for the adoption ledger. */
          colorMode={graphColorMode}
        >
          <Background gap={32} size={1} color="var(--color-border-subtle)" />
          <Legend open={legend} />
          <LayerLegend nodes={nodes} />
          <FocusController selectedId={selectedId ?? null} positions={positions} />
        </ReactFlow>
        <GraphDock surfaceRef={surfaceRef} legend={legend} onLegend={() => setLegend((v) => !v)}
          lens={big ? { on: lens, shown: nodes.length, total: allNodes.length, toggle: () => setLens((v) => !v) } : null} />
      </ReactFlowProvider>
    </div>
  );
}

// ── The Dock ─────────────────────────────────────────────────────────
//
// Inside the provider (the zoom is this canvas's), beside React Flow's
// element in the graph's box: its home slot is the inset every Fit keeps clear.

function GraphDock({ surfaceRef, legend, onLegend, lens }: {
  surfaceRef: RefObject<HTMLDivElement | null>;
  legend: boolean;
  onLegend(): void;
  /** only on a graph bigger than the lens */
  lens: { on: boolean; shown: number; total: number; toggle(): void } | null;
}) {
  const zoom = useCanvasZoom();
  useFirstFitInsideChrome(0.15, { maxZoom: 1.25 });
  const { ref: coLens } = useCopresenceTarget("ui:knowledge.graph-lens", "Most connected");
  // the node set changed: frame the new one once React Flow has laid it out
  const lensOn = lens?.on;
  const fitRef = useRef(zoom.onFit);
  fitRef.current = zoom.onFit;
  const firstLens = useRef(true);
  useEffect(() => {
    if (firstLens.current) { firstLens.current = false; return undefined; }
    const t = window.setTimeout(() => fitRef.current(), 80);
    return () => window.clearTimeout(t);
  }, [lensOn]);
  const { ref: coDock } = useCopresenceTarget("ui:knowledge.graph-dock", "Graph tools");
  const { ref: coLegend } = useCopresenceTarget("ui:knowledge.graph-legend", "Legend");
  const { ref: coZoom } = useCopresenceTarget("ui:knowledge.graph-zoom", "Zoom");
  return (
    <Dock id="knowledge-graph" label="Graph tools" containerRef={surfaceRef} rootRef={coDock} canvasOverlay
      groups={[{ id: "view", items: [
        ...(lens ? [{ id: "lens", icon: Network, active: lens.on, memberRef: coLens, onSelect: lens.toggle,
          label: lens.on ? `Most connected — ${lens.shown} of ${lens.total}; tap to show all`
            : `All ${lens.total} shown — tap for the ${LENS_SIZE} most connected` }] : []),
        { id: "legend", icon: Info, active: legend, memberRef: coLegend, onSelect: onLegend,
          label: legend ? "Legend — shown; tap to hide it" : "Legend — what the colours and the lines mean" },
        dockZoomItem({ ...zoom, memberRef: coZoom }),
      ] }]} />
  );
}

// ── Focus controller ────────────────────────────────────────────────
//
// Animates the viewport to centre on the currently-selected node. Lives
// inside ReactFlowProvider so it can call useReactFlow(). Triggered by
// selectedId changes — covers both graph-click and TourPanel-click
// because both routes set the same state up in /knowledge.

function FocusController({
  selectedId,
  positions,
}: {
  selectedId: string | null;
  positions: Map<string, { x: number; y: number }>;
}) {
  const rf = useReactFlow();
  const lastFocused = useRef<string | null>(null);

  useEffect(() => {
    if (!selectedId || selectedId === lastFocused.current) return;
    const pos = positions.get(selectedId);
    if (!pos) return;
    rf.setCenter(pos.x, pos.y, { zoom: 1.4, duration: 400 });
    lastFocused.current = selectedId;
  }, [selectedId, positions, rf]);

  return null;
}

// ── Legend (the key; the Dock shows it) ──────────────────────────────

const LEGEND: Array<{ label: string; kind: "node" | "edge"; sample: KnowledgeNodeType | keyof typeof EDGE_COLOR }> = [
  { label: "memory", kind: "node", sample: "memory" },
  { label: "thought", kind: "node", sample: "thought" },
  { label: "artifact", kind: "node", sample: "artifact" },
  { label: "progress", kind: "node", sample: "progress" },
  { label: "kg entity", kind: "node", sample: "kg_entity" },
  { label: "parent", kind: "edge", sample: "parent" },
  { label: "supersedes", kind: "edge", sample: "supersedes" },
  { label: "ref", kind: "edge", sample: "memory_ref" },
  { label: "tunnel", kind: "edge", sample: "tunnel" },
];

/** The key, top-right (clear of the Dock at the bottom); the Dock's Legend shows and hides it. */
function Legend({ open }: { open: boolean }) {
  if (!open) return null;
  return (
    <div
      className="absolute right-3 top-3 z-10 max-w-[28rem] rounded-sm border border-border-subtle bg-surface-overlay px-2.5 py-2 text-2xs case-label tracking-wider text-tertiary backdrop-blur"
      data-testid="knowledge-legend"
    >
      <div className="space-y-1">
        {LEGEND.map((it) => (
          <div key={it.label} className="flex items-center gap-2">
            {it.kind === "node" ? (
              <span
                className={cn(
                  "inline-block h-2.5 w-2.5 rounded-sm",
                  TYPE_CLASS[it.sample as KnowledgeNodeType],
                )}
              />
            ) : (
              <span
                className="inline-block h-px w-5"
                style={{
                  background: EDGE_COLOR[it.sample as keyof typeof EDGE_COLOR],
                  borderTop: `1px ${
                    EDGE_DASH[it.sample as keyof typeof EDGE_DASH] ? "dashed" : "solid"
                  } ${EDGE_COLOR[it.sample as keyof typeof EDGE_COLOR]}`,
                }}
              />
            )}
            <span>{it.label}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

// ── Layer legend (only renders when at least one node has a layer) ───

function LayerLegend({ nodes }: { nodes: KnowledgeNode[] }) {
  const present = useMemo(() => {
    const counts = new Map<string, number>();
    for (const n of nodes) {
      if (n.type !== "kg_entity" || !n.layer) continue;
      counts.set(n.layer, (counts.get(n.layer) ?? 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]);
  }, [nodes]);

  if (present.length === 0) return null;

  return (
    <div className="absolute bottom-3 left-3 z-10 max-w-[28rem] rounded-sm border border-border-subtle bg-surface-overlay px-2.5 py-2 text-2xs case-label tracking-wider text-tertiary backdrop-blur">
      <div className="font-mono">layers</div>
      <div className="mt-1.5 grid grid-cols-2 gap-x-3 gap-y-1">
        {present.map(([layer, count]) => (
          <div key={layer} className="flex items-center gap-1.5">
            <span
              className="inline-block h-2.5 w-2.5 rounded-sm"
              style={{ background: LAYER_COLOR[layer] ?? LAYER_COLOR.unknown }}
            />
            <span className="truncate">{layer}</span>
            <span className="ml-auto font-mono text-fg-muted">{count}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

// Suppress unused-import warning when ref isn't needed in current code path.
void useRef;
void useEffect;
