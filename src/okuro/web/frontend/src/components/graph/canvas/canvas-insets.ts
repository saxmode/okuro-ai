// <!-- AGENT_HEADER
// role: code
// purpose: THE CANVAS'S FLOATING CHROME AS INSETS — one answer to "which part of
//   the canvas can the camera use?" for every fit, centre and pan of the shared
//   graph canvas (owner order 2026-11-24, N8: Fit put a node's top dot under
//   Studio's floating dock). Chrome = React Flow's own panels (Controls,
//   minimap) and anything a view marks `data-canvas-overlay` beside the canvas
//   (Studio's dock, the editors' tool bar). Each one is an inset on the side it
//   hugs (the nearest edge), the largest per side wins. FlowCanvas reads it for
//   its first fit and the Controls' fit; a view frames with useInsetView().
// index: Insets | NO_INSETS | insetsOf | overlayRects | measureInsets | insetPadding |
//        visibleCentre | revealShift | useInsetView | useCanvasZoom | useFirstFitInsideChrome
// AGENT_HEADER_END -->
import { useStore, useStoreApi, useReactFlow, type FitViewOptions, type ReactFlowState } from "@xyflow/react";
import { useCallback, useEffect, useMemo, useRef } from "react";

export interface Insets { top: number; right: number; bottom: number; left: number }
export const NO_INSETS: Insets = { top: 0, right: 0, bottom: 0, left: 0 };

type Box = Pick<DOMRect, "left" | "top" | "right" | "bottom">;

/** The insets the chrome takes from the canvas (pure). An overlay that does not
 *  touch the canvas counts for nothing; one that does is pushed to the edge it is
 *  nearest to — a bar along the top is a top inset, one docked left a left inset. */
export function insetsOf(canvas: Box, overlays: readonly Box[]): Insets {
  const out = { ...NO_INSETS };
  for (const o of overlays) {
    if (o.right <= canvas.left || o.left >= canvas.right || o.bottom <= canvas.top || o.top >= canvas.bottom) continue;
    const take = {
      top: o.bottom - canvas.top, bottom: canvas.bottom - o.top,
      left: o.right - canvas.left, right: canvas.right - o.left,
    };
    const side = (Object.keys(take) as (keyof Insets)[]).reduce((a, b) => (take[b] < take[a] ? b : a));
    out[side] = Math.max(out[side], Math.max(0, take[side]));
  }
  return out;
}

/** The chrome floating over one React Flow canvas: its panels, what the view marked
 *  `data-canvas-overlay` beside it (never inside a node), and the shell's own chrome
 *  that floats over every page (`data-screen-overlay`: the corner action plate) —
 *  each only where it covers the canvas (insetsOf). */
export function overlayRects(flow: HTMLElement): DOMRect[] {
  const mine = [...flow.querySelectorAll<HTMLElement>(".react-flow__panel")];
  // every marked overlay on the page, not only the canvas's siblings: a Dock whose surface holds the
  // canvas from further out (Notes' graph) marks its home slot there. One that does not touch this
  // canvas counts for nothing (insetsOf).
  const marked = [...flow.ownerDocument.querySelectorAll<HTMLElement>("[data-canvas-overlay]")]
    .filter((el) => !el.closest(".react-flow__node"));
  const shell = [...flow.ownerDocument.querySelectorAll<HTMLElement>("[data-screen-overlay]")];
  return [...mine, ...marked, ...shell].filter((el) => el.getClientRects().length > 0).map((el) => el.getBoundingClientRect());
}

/** The insets of a mounted canvas now (zero when it is not on screen). */
export function measureInsets(flow: HTMLElement | null | undefined): Insets {
  if (!flow) return NO_INSETS;
  return insetsOf(flow.getBoundingClientRect(), overlayRects(flow));
}

/** A fit's padding with the chrome added: React Flow's own number padding, turned into
 *  px the way React Flow does it (@xyflow/system parsePadding: half of what 1 + p takes
 *  off the side), plus that side's inset. */
export function insetPadding(insets: Insets, size: { width: number; height: number }, fraction = 0.12): FitViewOptions["padding"] {
  const px = (n: number) => `${Math.round(n)}px` as const;
  const own = (side: number) => (side - side / (1 + fraction)) * 0.5;
  return {
    top: px(insets.top + own(size.height)), bottom: px(insets.bottom + own(size.height)),
    left: px(insets.left + own(size.width)), right: px(insets.right + own(size.width)),
  };
}

/** The middle of the part of the canvas the chrome leaves free, in screen px. */
export function visibleCentre(canvas: Box, insets: Insets): { x: number; y: number } {
  return { x: (canvas.left + insets.left + canvas.right - insets.right) / 2, y: (canvas.top + insets.top + canvas.bottom - insets.bottom) / 2 };
}

/** The smallest shift (screen px) that brings a screen box wholly into the free part:
 *  0 on an axis where it is inside already; a box larger than the free part puts its
 *  top / left edge on the free part's. What reveal() moves the camera by. */
export function revealShift(box: Box, free: Box): { dx: number; dy: number } {
  const axis = (a0: number, a1: number, f0: number, f1: number) =>
    a0 < f0 || a1 - a0 > f1 - f0 ? f0 - a0 : a1 > f1 ? f1 - a1 : 0;
  return { dx: axis(box.left, box.right, free.left, free.right), dy: axis(box.top, box.bottom, free.top, free.bottom) };
}

/**
 * The camera of the canvas this view sits in, inside the part its chrome leaves free:
 *   fit(options)        React Flow's fitView with the chrome's insets added to the padding
 *   centreOn(x, y)      setCenter so the flow point lands in the middle of the free part
 *                       (at the current zoom, or `zoom`)
 *   centre()            the free part's middle, in flow coordinates (where a new node goes)
 *   shows(box)          whether a flow box lies wholly inside the free part now
 *   reveal(box)         the SMALLEST pan that brings a flow box wholly into the free part
 *                       (nothing moves when it is there already; a box larger than the
 *                       free part keeps its top-left in view) — what an Add uses
 * Every Studio frame goes through it; any view inside a ReactFlowProvider can use it.
 */
export function useInsetView() {
  const rf = useReactFlow();
  const store = useStoreApi();
  const flowEl = useCallback(() => store.getState().domNode as HTMLElement | null, [store]);
  const fit = useCallback((opts: Omit<FitViewOptions, "padding"> & { padding?: number } = {}) => {
    const el = flowEl();
    const { padding, ...rest } = opts;
    if (!el) return rf.fitView({ ...rest, padding });
    const box = el.getBoundingClientRect();
    return rf.fitView({ ...rest, padding: insetPadding(measureInsets(el), box, padding ?? 0.12) });
  }, [rf, flowEl]);
  const centreOn = useCallback((x: number, y: number, opts: { duration?: number; zoom?: number } = {}) => {
    const el = flowEl();
    const zoom = opts.zoom ?? rf.getZoom();
    const ins = measureInsets(el);
    // the free part's middle is this far from the canvas's middle (screen px → flow units)
    const dx = (ins.left - ins.right) / 2 / zoom;
    const dy = (ins.top - ins.bottom) / 2 / zoom;
    return rf.setCenter(x - dx, y - dy, { zoom, ...opts });
  }, [rf, flowEl]);
  const centre = useCallback(() => {
    const el = flowEl();
    if (!el) return rf.screenToFlowPosition({ x: window.innerWidth / 2, y: window.innerHeight / 2 });
    return rf.screenToFlowPosition(visibleCentre(el.getBoundingClientRect(), measureInsets(el)));
  }, [rf, flowEl]);
  const shows = useCallback((b: { x: number; y: number; w: number; h: number }) => {
    const el = flowEl();
    if (!el) return true;
    const r = el.getBoundingClientRect();
    const ins = measureInsets(el);
    const a = rf.flowToScreenPosition({ x: b.x, y: b.y });
    const z = rf.flowToScreenPosition({ x: b.x + b.w, y: b.y + b.h });
    return a.x >= r.left + ins.left && a.y >= r.top + ins.top && z.x <= r.right - ins.right && z.y <= r.bottom - ins.bottom;
  }, [rf, flowEl]);
  const reveal = useCallback((b: { x: number; y: number; w: number; h: number }, opts: { duration?: number } = {}) => {
    const el = flowEl();
    if (!el) return Promise.resolve(false);
    const r = el.getBoundingClientRect();
    const ins = measureInsets(el);
    const a = rf.flowToScreenPosition({ x: b.x, y: b.y });
    const z = rf.flowToScreenPosition({ x: b.x + b.w, y: b.y + b.h });
    const { dx, dy } = revealShift({ left: a.x, top: a.y, right: z.x, bottom: z.y },
      { left: r.left + ins.left, top: r.top + ins.top, right: r.right - ins.right, bottom: r.bottom - ins.bottom });
    if (!dx && !dy) return Promise.resolve(false);
    const v = rf.getViewport();
    return rf.setViewport({ x: v.x + dx, y: v.y + dy, zoom: v.zoom }, opts);
  }, [rf, flowEl]);
  // one object for the view's life: an effect that depends on it never re-runs for nothing
  return useMemo(() => ({ fit, centreOn, centre, shows, reveal }), [fit, centreOn, centre, shows, reveal]);
}

/** A React Flow canvas's zoom for the Dock's one zoom tool (ui/dock dockZoomItem, owner K2B):
 *  the zoom now, a step that keeps the view centre, and Fit inside the part the chrome leaves free. */
export function useCanvasZoom(): { zoom: number; min: number; max: number; onZoom(z: number): void; onFit(): void } {
  const rf = useReactFlow();
  const view = useInsetView();
  const zoom = useStore((st) => st.transform[2]);
  // the canvas's own range: the zoom tool's steps stay inside it (a block fitted at 164 % can still zoom in)
  const min = useStore((st) => st.minZoom);
  const max = useStore((st) => st.maxZoom);
  const onZoom = useCallback((z: number) => { void rf.zoomTo(z, { duration: 200 }); }, [rf]);
  const onFit = useCallback(() => { void view.fit({ padding: 0.12, duration: 200 }); }, [view]);
  return useMemo(() => ({ zoom, min, max, onZoom, onFit }), [zoom, min, max, onZoom, onFit]);
}

/** Every node of the canvas measured in React Flow's own copies (a hidden one does not count). */
function allMeasured(s: ReactFlowState): boolean {
  if (!s.nodeLookup.size) return false;
  for (const n of s.nodeLookup.values()) {
    if (!n.hidden && !(n.measured?.width && n.measured?.height)) return false;
  }
  return true;
}

/** THE FIRST FIT INSIDE THE CHROME, for a canvas that is not a FlowCanvas (which does it itself):
 *  once every node is measured the graph is framed in the part its floating chrome leaves free —
 *  the Dock's home slot, the shell's corner plate — never under them. React Flow's own `fitView`
 *  prop knows nothing of that chrome. Call it inside the canvas's ReactFlowProvider.
 *  `maxZoom`: the cap the mount's own fitViewOptions carried (a small graph is not blown up).
 *  Done is marked when the fit RUNS, not when it is scheduled: an effect re-run (React's
 *  StrictMode mount, a dep change) cancels the frame and must not leave the canvas unfitted. */
export function useFirstFitInsideChrome(padding = 0.12, opts: { maxZoom?: number } = {}) {
  const view = useInsetView();
  const done = useRef(false);
  // ready = every node React Flow drew is measured, read off its OWN copies: xyflow's nodesInitialized
  // (useNodesInitialized) flips only when the nodes PROPS change, so a mount that never hands the
  // measured nodes back (no onNodesChange: Knowledge, a Prism graph block) waited for ever and was
  // never fitted (measured: Knowledge, 841 nodes measured, zoom still 1). Once fitted: a constant.
  const ready = useStore(useCallback((s: ReactFlowState) => done.current || allMeasured(s), []));
  const { maxZoom } = opts;
  useEffect(() => {
    if (!ready || done.current) return undefined;
    // one frame later: the Dock's home slot has its measured width by then
    const raf = window.requestAnimationFrame(() => {
      done.current = true;
      void view.fit({ padding, ...(maxZoom != null ? { maxZoom } : {}) });
    });
    return () => window.cancelAnimationFrame(raf);
  }, [ready, view, padding, maxZoom]);
}
