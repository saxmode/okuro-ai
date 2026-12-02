// flow-canvas — presentational ReactFlow shell, extracted from flow-designer.
// purpose: one canvas engine, two consumers — the free flow editor and the
// WORK gantt. Provider-free: each page supplies its own <ReactFlowProvider>
// (the flow editor's lives in pages/flow.tsx). B1 extraction is behavior-
// preserving for mode="flow"; mode="gantt" is wired in B2.

import {
  Background,
  BackgroundVariant,
  Controls,
  MiniMap,
  ReactFlow,
  useNodesInitialized,
  useReactFlow,
  useStore,
  useStoreApi,
  type ReactFlowState,
  type Edge,
  type EdgeMouseHandler,
  type EdgeTypes,
  type FitViewOptions,
  type IsValidConnection,
  type Node,
  type NodeMouseHandler,
  type NodeTypes,
  type OnConnect,
  type OnConnectEnd,
  type OnEdgesChange,
  type OnNodesChange,
  type OnNodeDrag,
  type OnMove,
  type OnNodesDelete,
} from "@xyflow/react";
import React from "react";
// the canvas brings its own sheets: the vendor sheet (handles, edges, controls)
// and the graph module's (media node, fd-*). A mount that forgot them got
// unstyled nodes with 0-px handles (Studio, measured 2026-11-24).
import "@xyflow/react/dist/style.css";
import "../graph.css";

import { CanvasCopresence, type CanvasScope } from "./canvas-copresence";
import { insetPadding, measureInsets, useInsetView } from "./canvas-insets";
import { type GanttZoom, LANE_HEIGHT, PX_PER_DAY, SNAP_DAYS } from "./gantt-scale";
import { useGraphColorMode } from "@/lib/graph-theme";

interface FlowCanvasProps {
  mode?: "flow" | "gantt";
  nodes: Node[];
  edges: Edge[];
  nodeTypes: NodeTypes;
  edgeTypes: EdgeTypes;
  accent: string;
  // gantt mode only:
  ganttZoom?: GanttZoom;
  onNodesChange: OnNodesChange;
  onEdgesChange: OnEdgesChange;
  onConnect: OnConnect;
  /** A connection drag ends, made or not (React Flow's own): a view that takes a drop
   *  on a node's body (Studio: its first free input that fits) reads it here. */
  onConnectEnd?: OnConnectEnd;
  onNodesDelete: OnNodesDelete;
  /** React Flow's own: the node let go, and every node that moved with it. */
  onNodeDragStop: OnNodeDrag;
  onNodeClick: NodeMouseHandler;
  onPaneClick: (event: React.MouseEvent) => void;
  onEdgeClick?: EdgeMouseHandler;
  onEdgeDoubleClick: EdgeMouseHandler;
  onNodeDoubleClick: NodeMouseHandler;
  onNodeMouseEnter?: NodeMouseHandler;
  onNodeMouseLeave?: NodeMouseHandler;
  /** May the viewer CHANGE the graph — drag nodes, draw connections, delete?
   *
   *  Independent of `interactive` on purpose. The three views this canvas
   *  serves need three different combinations, and a single `readOnly` flag
   *  could only express two of them:
   *
   *    /flow, /workflows   editable + interactive   author freely
   *    orchestrator run    interactive only         navigate a live run, never author
   *    slide / deck embed  neither                  a fitted, frozen picture
   *
   *  The middle row is the one a single flag cannot say, and it is exactly what
   *  a 30-subtask run view needs: pan and zoom to read it, but nothing an
   *  operator does may edit a graph the engine owns. */
  editable?: boolean;
  /** May the viewer NAVIGATE — pan, zoom, select, use the Controls?
   *
   *  Selection lives here rather than under `editable` because clicking a node
   *  to read it is inspection, not authoring. A read-only view still needs it. */
  interactive?: boolean;
  /** Tablet multi-select mode: one-finger drag draws a selection box instead
   *  of panning. Pinch-zoom and two-finger pan stay active in both modes. */
  multiSelect?: boolean;
  /** Which wires may be drawn (okuro-studio: a port takes only its medium).
   *  Absent = any. */
  isValidConnection?: IsValidConnection;
  /** How the canvas frames the graph when it opens. Absent = the whole graph,
   *  any zoom from 0.1 (the flow editor, the gantt). PRODUCE · Studio opens at
   *  100 % on one node instead: its text stays readable (design 092fe06a W9).
   *  The Controls' fit button always fits the whole graph. */
  fitViewOptions?: FitViewOptions;
  /** Which document this canvas draws, so okuro can point at its nodes
   *  (`node:<view>.<doc>.<id>`, canvas-copresence.tsx). Absent = okuro still
   *  pans to reach what is on it, but its nodes are not keyed. */
  copresence?: CanvasScope;
  /** A camera move begins. `event` is null when code moved it (a fit, okuro,
   *  zoom-follow) and set when the USER panned or zoomed. */
  onMoveStart?: OnMove;
  /** Draw a minimap (bottom-right, above the zoom controls; click / drag
   *  navigates). `nodeColor` paints each node — engine tokens only. Absent =
   *  no minimap (/workflows, the gantt, a frozen embed). */
  minimap?: { nodeColor: (node: Node) => string } | null;
  /** Frame the graph once when it is first drawn — once EVERY node is measured, inside the
   *  part the floating chrome leaves free (not React Flow's own `fitView`, which frames
   *  only the nodes measured first). Default
   *  true. PRODUCE · Studio frames it itself, inside the part of the canvas its
   *  floating chrome leaves free. */
  fitOnInit?: boolean;
  /** The Controls' fit button: called after React Flow's own fit, so a page that
   *  frames the graph itself queues its own fit last (that one is the one applied). */
  onFitView?: () => void;
  /** Draw React Flow's zoom Controls in the corner. Default FALSE: zoom is a view tool of the
   *  page's Dock on every canvas (component.dock, owner K2B; dockZoomItem + useCanvasZoom), and
   *  __tests__/correctness/one-dock.test.ts keeps it that way. */
  controls?: boolean;
}

const FIT_ALL: FitViewOptions = { padding: 0.12 };

// Shared canvas. All graph state + handlers stay in the consumer and arrive as
// props — this component owns rendering only, no local graph state.
export function FlowCanvas({
  mode = "flow",
  nodes,
  edges,
  nodeTypes,
  edgeTypes,
  onNodesChange,
  onEdgesChange,
  onConnect,
  onConnectEnd,
  onNodesDelete,
  onNodeDragStop,
  onNodeClick,
  onPaneClick,
  onEdgeClick,
  onEdgeDoubleClick,
  onNodeDoubleClick,
  onNodeMouseEnter,
  onNodeMouseLeave,
  ganttZoom = "week",
  editable = true,
  interactive = true,
  multiSelect = false,
  isValidConnection,
  fitViewOptions = FIT_ALL,
  copresence,
  onMoveStart,
  minimap = null,
  controls = false,
  fitOnInit = true,
  onFitView,
}: FlowCanvasProps) {
  // R6 (372ccdb2): ONE theme bridge for every `@xyflow/react` mount in okuro.
  // The vendor sheet carries its own light and dark blocks and defaults to
  // `light`, so a mount without this draws a light canvas on the dark ground —
  // which is what made PEOPLE's nodes near-invisible circles before
  // `lib/graph-theme.ts` existed. Read ONCE into a const here: a hook called
  // inline in JSX sits one refactor away from a conditional-hook violation,
  // which is the trap the p4 DELIVER pane-gate adoption hit out loud.
  const graphColorMode = useGraphColorMode();
  const gantt = mode === "gantt";
  // THE CHROME IS NOT CANVAS (N8): the first fit and the Controls' fit frame the graph in
  // the part the floating chrome leaves free — React Flow's panels and anything the view
  // marks data-canvas-overlay (canvas-insets). Measured before the first paint, so React
  // Flow's own first fit already has it, and kept current as the chrome moves or wraps.
  const flowRef = React.useRef<HTMLDivElement>(null);
  const [fitOptions, setFitOptions] = React.useState<FitViewOptions>(fitViewOptions);
  React.useLayoutEffect(() => {
    const el = flowRef.current;
    if (!el) return undefined;
    const fraction = typeof fitViewOptions.padding === "number" ? fitViewOptions.padding : 0.12;
    const update = () => {
      const next = { ...fitViewOptions, padding: insetPadding(measureInsets(el), el.getBoundingClientRect(), fraction) };
      setFitOptions((prev) => (JSON.stringify(prev) === JSON.stringify(next) ? prev : next));
    };
    update();
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(update);
    ro.observe(el);
    el.ownerDocument.querySelectorAll<HTMLElement>("[data-canvas-overlay]").forEach((o) => ro.observe(o));
    return () => ro.disconnect();
  }, [fitViewOptions]);
  // THE FIRST FIT, ONCE EVERY NODE IS MEASURED. React Flow's own (the `fitView` prop) runs
  // on its FIRST node measurement (store.updateNodeInternals resolves the queued fit), so it
  // framed only the nodes measured by then — measured 2026-11-24 on a reloaded Studio flow:
  // one Text node framed at zoom 1.11, the other three above the canvas. A node that calls
  // updateNodeInternals on mount (the media node does) makes that first batch one node.
  const rf = useReactFlow();
  const measured = useNodesInitialized();
  const framed = React.useRef(false);
  const fitRef = React.useRef(fitOptions);
  fitRef.current = fitOptions;
  // …and it KEEPS framing them while they settle (lead, closing N8's class): a node that
  // grows after the first fit (a picture's properties arrive, a reading lands) re-runs the
  // same fit, debounced — the nodes of the first fit only, and only until the person takes
  // the canvas over (moves or zooms it, presses or types in it). Then the view is his.
  const storeApi = useStoreApi();
  const framedIds = React.useRef<Set<string> | null>(null);
  const tookOver = React.useRef(false);
  const lastSizes = React.useRef("");
  const sizesOf = (s: ReactFlowState) => {
    let key = "";
    for (const id of framedIds.current ?? []) {
      const n = s.nodeLookup.get(id);
      key += `${id}:${Math.round(n?.measured.width ?? 0)}x${Math.round(n?.measured.height ?? 0)}|`;
    }
    return key;
  };
  React.useLayoutEffect(() => {
    if (!fitOnInit || framed.current || !measured) return;
    framed.current = true;
    framedIds.current = new Set(rf.getNodes().map((n) => n.id));
    lastSizes.current = sizesOf(storeApi.getState());
    void rf.fitView(fitRef.current);
  }, [fitOnInit, measured, rf, storeApi]); // eslint-disable-line react-hooks/exhaustive-deps
  const sizes = useStore((s) => (framedIds.current ? sizesOf(s) : ""));
  React.useEffect(() => {
    if (!sizes || tookOver.current || sizes === lastSizes.current) return undefined;
    const t = window.setTimeout(() => {
      if (tookOver.current) return;
      lastSizes.current = sizes;
      void rf.fitView({ ...fitRef.current, duration: 160 });
    }, 150);
    return () => window.clearTimeout(t);
  }, [sizes, rf]);
  React.useEffect(() => {
    const el = flowRef.current;
    if (!el) return undefined;
    const mine = () => { tookOver.current = true; };
    el.addEventListener("pointerdown", mine, true);
    el.addEventListener("wheel", mine, { capture: true, passive: true });
    el.addEventListener("keydown", mine, true);
    return () => {
      el.removeEventListener("pointerdown", mine, true);
      el.removeEventListener("wheel", mine, true);
      el.removeEventListener("keydown", mine, true);
    };
  }, []);
  // A node the keyboard focuses is brought into the FREE part (N8's class, every camera move
  // through the inset-aware helper): React Flow's own autoPanOnNodeFocus centres it in the
  // whole canvas — under a dock or a tool bar — and only when it is wholly off screen. Its rule
  // is kept (a keyboard focus of the node itself, not a click); the move is the smallest pan.
  const insetView = useInsetView();
  const onFocusCapture = (e: React.FocusEvent<HTMLDivElement>) => {
    const el = e.target as HTMLElement;
    if (!el.classList?.contains("react-flow__node") || !el.matches(":focus-visible")) return;
    const n = storeApi.getState().nodeLookup.get(el.dataset.id ?? "");
    if (!n) return;
    const { x, y } = n.internals.positionAbsolute;
    void insetView.reveal({ x, y, w: n.measured.width ?? 0, h: n.measured.height ?? 0 }, { duration: 200 });
  };
  // gantt: snap x to the zoom's day-cell, y to the lane height (vertical lock).
  const snapGrid: [number, number] = [SNAP_DAYS[ganttZoom] * PX_PER_DAY[ganttZoom], LANE_HEIGHT];

  return (
    <ReactFlow
      ref={flowRef}
      onFocusCapture={onFocusCapture}
      autoPanOnNodeFocus={false}
      colorMode={graphColorMode}
      className={"fd-canvas-" + mode}
      nodes={nodes}
      edges={edges}
      nodeTypes={nodeTypes}
      edgeTypes={edgeTypes}
      onNodesChange={onNodesChange}
      onEdgesChange={onEdgesChange}
      onConnect={onConnect}
      onConnectEnd={onConnectEnd}
      isValidConnection={isValidConnection}
      onNodesDelete={onNodesDelete}
      onNodeDragStop={onNodeDragStop}
      onNodeClick={onNodeClick}
      onPaneClick={onPaneClick}
      onEdgeClick={onEdgeClick}
      onEdgeDoubleClick={onEdgeDoubleClick}
      onNodeDoubleClick={onNodeDoubleClick}
      onNodeMouseEnter={onNodeMouseEnter}
      onNodeMouseLeave={onNodeMouseLeave}
      onMoveStart={(event, viewport) => {
        if (event) tookOver.current = true;      // the person moved or zoomed the view
        onMoveStart?.(event, viewport);
      }}
      // Inspection follows `interactive`; only graph MUTATION follows `editable`.
      edgesFocusable={interactive}
      elementsSelectable={interactive}
      nodesDraggable={editable}
      nodesConnectable={editable}
      zoomOnScroll={interactive}
      zoomOnPinch={interactive}
      zoomOnDoubleClick={interactive}
      // Touch-first defaults: one-finger drag pans, two fingers pinch-zoom/pan.
      // Multi-select mode flips one-finger drag to box-select (pinch stays on).
      // gantt keeps pan-on-drag; Space+drag still pans on desktop in flow mode.
      panOnDrag={gantt ? interactive : interactive && !multiSelect}
      selectionOnDrag={!gantt && interactive && multiSelect}
      panActivationKeyCode={interactive ? "Space" : undefined}
      defaultEdgeOptions={{ interactionWidth: 24 }}
      fitView={false}
      fitViewOptions={fitOptions}
      minZoom={0.1}
      maxZoom={2}
      snapToGrid={gantt}
      snapGrid={snapGrid}
      deleteKeyCode={editable ? ["Backspace", "Delete"] : null}
      proOptions={{ hideAttribution: true }}
    >
      {gantt ? (
        // vertical day gridlines via RF's own Background (reliable layering);
        // the huge y-gap suppresses horizontal lines. Date labels = TimeRuler
        // overlay in the page. ganttOrigin is consumed by that ruler.
        //
        // The colour was a pinned `rgba(255,255,255,0.08)` — WHITE, so the day
        // grid was invisible on the light ground, while the dot-grid branch
        // three lines down already used the engine name correctly. Same name
        // now, so the gantt's days are visible in both appearances.
        <Background variant={BackgroundVariant.Lines} gap={[PX_PER_DAY[ganttZoom], 100000]} lineWidth={1} color="var(--color-border-subtle)" />
      ) : (
        <Background color="var(--color-border-subtle)" gap={26} size={1.4} />
      )}
      {interactive && controls && <Controls position="bottom-right" orientation="horizontal" fitViewOptions={fitOptions} onFitView={onFitView} />}
      {interactive && !gantt && minimap && (
        <MiniMap
          className="fd-minimap"
          position="bottom-right"
          pannable
          zoomable
          ariaLabel="Minimap — click or drag to move the view"
          nodeColor={minimap.nodeColor}
          nodeStrokeWidth={0}
          nodeBorderRadius={6}
          maskStrokeColor="var(--color-accent)"
          maskStrokeWidth={2}
          data-testid="fd-minimap"
          style={{ width: 176, height: 116 }}
        />
      )}
      <CanvasCopresence scope={copresence} />
    </ReactFlow>
  );
}
