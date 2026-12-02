// SPDX-License-Identifier: Apache-2.0
// <!-- AGENT_HEADER
// role: code
// purpose: co-presence on a React Flow canvas — okuro's blob can go to a
//   canvas's nodes: the canvas registers itself (shell/chat/canvas.ts) so a node
//   panned out of sight is reached by an animated pan/zoom, never a scroll, and
//   (with a `scope`) every rendered node registers as `node:<view>.<doc>.<id>`
//   with its title, which the view packet lists and ui_point targets.
// AGENT_HEADER_END -->
//
// A CHILD OF <ReactFlow>, so it reads that canvas's own store. FlowCanvas
// mounts it for /flow, /workflows and the tasks gantt; any other React Flow
// mount gets the pan-to-reach by rendering `<CanvasCopresence />` inside it.
//
// OKURO'S CAMERA IS NOT THE DOCUMENT'S. A pan okuro makes is view state, like a
// scroll: it never marks a document dirty (no node changes) and it must never
// be WRITTEN as the document's viewport by the next real edit (/flow
// serialises `getViewport()` with every save). `userViewport(store)` is the
// viewport the user (or the page) last set while okuro's camera is still the
// current one — /flow's serialiser saves that instead.
import { useNodes, useReactFlow, useStore, useStoreApi, type Node, type Viewport } from "@xyflow/react";
import React from "react";

import { useIsPaneActive } from "@/lib/pane-active";
import { registerCanvas } from "@/shell/chat/canvas";
import { coTargetRef } from "@/shell/chat/copresence";
import { nodeKey, type NodeView } from "@/shell/chat/copresence-tools";
import { measureInsets } from "./canvas-insets";

/** How long okuro's pan to a node takes (0 with reduced motion). */
export const PAN_MS = 450;
/** The page has placed its canvas once its camera has been still this long
 *  (okuro's own moves do not count) — /flow fits, then sets the saved
 *  viewport 60 ms later; okuro lands after both. */
export const CANVAS_QUIET_MS = 300;
/** Room left around a node okuro brings into sight. */
const PAD = 24;

/** Which document a canvas draws, for its nodes' keys. No doc (an unsaved
 *  canvas) = the canvas still pans to reach, but its nodes are not keyed. */
export interface CanvasScope {
  view: NodeView;
  doc: string | null | undefined;
}

type Store = ReturnType<typeof useStoreApi>;

/** Per canvas: the viewport before okuro moved it, and where okuro left it.
 *  Keyed by the store's `getState` — `useStoreApi()` hands every component a
 *  fresh wrapper object, the store's own functions are the canvas's identity. */
const cameras = new WeakMap<Store["getState"], { before: Viewport; okuro: Viewport | null }>();

const same = (a: Viewport, b: Viewport) =>
  Math.abs(a.x - b.x) < 0.5 && Math.abs(a.y - b.y) < 0.5 && Math.abs(a.zoom - b.zoom) < 1e-4;

/**
 * The viewport to PERSIST for this canvas: the one in place before okuro moved
 * the camera, while okuro's is still the current one (moving, or where okuro
 * left it). Null when the camera is the user's or the page's — persist
 * `getViewport()` as always.
 */
export function userViewport(store: Store, current: Viewport): Viewport | null {
  const cam = cameras.get(store.getState);
  if (!cam) return null;
  if (cam.okuro === null || same(current, cam.okuro)) return cam.before;
  cameras.delete(store.getState);
  return null;
}

const titleOf = (n: Node): string | undefined => {
  const d = (n.data ?? {}) as Record<string, unknown>;
  for (const k of ["title", "label", "name"]) {
    const v = d[k];
    if (typeof v === "string" && v.trim()) return v.replace(/\s+/g, " ").trim().slice(0, 120);
  }
  return undefined;
};

const reducedMotion = () =>
  typeof window !== "undefined" &&
  typeof window.matchMedia === "function" &&
  window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Canvases whose camera okuro is moving right now (its own pans do not count
 *  as the page or the user moving the camera — see CanvasCopresence). */
const moving = new WeakSet<Store["getState"]>();

type RF = ReturnType<typeof useReactFlow>;

/**
 * Bring nodes into sight: PAN (and zoom OUT only if they do not fit — never
 * in) so their bounding box sits in the middle of the visible canvas. The
 * camera is okuro's, not the document's (see the header): a save keeps the
 * viewport the user left. One routine for okuro reaching a node it points at
 * and for the /flow reader keeping the nodes of the section being read in
 * sight; `onlyIfOut` = do nothing while every node is already visible, so a
 * reader scrolling within a section never jiggles the canvas.
 */
export async function bringIntoSight(
  rf: RF,
  store: Store,
  ids: readonly string[],
  opts: { onlyIfOut?: boolean } = {},
): Promise<boolean> {
  const domNode = store.getState().domNode;
  if (!domNode || !ids.length) return false;
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const id of ids) {
    const node = rf.getInternalNode(id);
    if (!node) continue;
    const w = node.measured?.width ?? node.width ?? 0;
    const h = node.measured?.height ?? node.height ?? 0;
    const p = node.internals.positionAbsolute;
    x0 = Math.min(x0, p.x);
    y0 = Math.min(y0, p.y);
    x1 = Math.max(x1, p.x + w);
    y1 = Math.max(y1, p.y + h);
  }
  if (!Number.isFinite(x0)) return false;
  const c = domNode.getBoundingClientRect();
  // The part of the canvas the window shows and its floating chrome leaves free (a dock,
  // a tool bar, the zoom controls: canvas-insets) — the target's middle goes to its middle.
  const ins = measureInsets(domNode);
  const left = Math.max(c.left + ins.left, 0);
  const top = Math.max(c.top + ins.top, 0);
  const right = Math.min(c.right - ins.right, window.innerWidth);
  const bottom = Math.min(c.bottom - ins.bottom, window.innerHeight);
  if (right - left < 1 || bottom - top < 1) return false;
  const now = rf.getViewport();
  if (opts.onlyIfOut) {
    // the box on screen, at the current camera
    const sx0 = c.left + now.x + x0 * now.zoom;
    const sy0 = c.top + now.y + y0 * now.zoom;
    const sx1 = c.left + now.x + x1 * now.zoom;
    const sy1 = c.top + now.y + y1 * now.zoom;
    if (sx0 >= left + PAD && sy0 >= top + PAD && sx1 <= right - PAD && sy1 <= bottom - PAD) return false;
  }
  const w = x1 - x0;
  const h = y1 - y0;
  // Never zoomed IN; out only as far as the nodes need to fit.
  const { minZoom } = store.getState();
  const fit = Math.min((right - left - 2 * PAD) / Math.max(w, 1), (bottom - top - 2 * PAD) / Math.max(h, 1));
  const zoom = Math.max(minZoom, Math.min(now.zoom, fit));
  const next: Viewport = {
    x: (left + right) / 2 - c.left - (x0 + w / 2) * zoom,
    y: (top + bottom) / 2 - c.top - (y0 + h / 2) * zoom,
    zoom,
  };
  await viewCamera(rf, store, next, PAN_MS);
  return true;
}

/** Move the camera as VIEW state (see the header): the next save keeps the
 *  viewport in place before it, and okuro's quiet-clock ignores it. */
async function viewCamera(rf: RF, store: Store, next: Viewport, ms: number): Promise<void> {
  const now = rf.getViewport();
  const cam = cameras.get(store.getState);
  if (!cam || (cam.okuro !== null && !same(now, cam.okuro))) cameras.set(store.getState, { before: now, okuro: null });
  else cam.okuro = null;
  moving.add(store.getState);
  try {
    await rf.setViewport(next, { duration: reducedMotion() ? 0 : ms });
  } finally {
    moving.delete(store.getState);
  }
  const after = cameras.get(store.getState);
  if (after) after.okuro = rf.getViewport();
}

/**
 * Resolves once the canvas has stopped changing size (the same box for a few
 * frames) or after `maxMs`. A node click opens the inspector beside the
 * canvas with a 260 ms width transition: a camera aimed at the canvas's
 * middle BEFORE that lands off-centre by half the panel (measured 2026-11-12:
 * 150 px at 1920x1080).
 */
export function canvasStill(store: Store, maxMs = 600): Promise<void> {
  return new Promise((resolve) => {
    const t0 = performance.now();
    let last = "";
    let same = 0;
    let frames = 0;
    const tick = () => {
      const el = store.getState().domNode;
      const r = el?.getBoundingClientRect();
      const key = r ? `${Math.round(r.left)},${Math.round(r.width)},${Math.round(r.height)}` : "";
      same = key === last ? same + 1 : 0;
      last = key;
      frames += 1;
      // at least 2 frames: the commit that opens a panel paints after this call
      if ((frames > 2 && same >= 3) || performance.now() - t0 >= maxMs) resolve();
      else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

/** A target taller than the canvas starts this far above the canvas's eye
 *  line (its vertical centre) — the reader's rule for a long section. */
export const ALIGN_ABOVE = 80;

/** How long a zoom-follow camera move takes (0 with reduced motion). */
export const FOLLOW_MS = 520;

/**
 * ZOOM-FOLLOW for a reader: frame `ids` (in reading order) so they are
 * LEGIBLE — unlike bringIntoSight this zooms IN as well as out.
 *
 * - They fit at `readable` zoom or more: fit them (zoom capped at
 *   `max(readable, maxZoom)` so one small node does not fill the screen).
 * - They do not: stay at `readable` and centre on the FIRST of them, the one
 *   the reader reaches first.
 *
 * `center`: one of `ids` to centre on when they do NOT all fit (a node the
 * user clicked); when they fit, the whole section is centred — the flow
 * element and its text stand side by side.
 *
 * A target taller than the canvas starts `alignAbove` (ALIGN_ABOVE) px above
 * the canvas's eye line instead of being centred — the reader's rule for a
 * long section, so the two starts stand side by side.
 *
 * A move smaller than a few pixels is skipped (no jitter while reading within
 * a section). View state only — never saved as the flow's viewport.
 * Returns whether the camera moved.
 */
export async function followNodes(
  rf: RF,
  store: Store,
  ids: readonly string[],
  opts: { readable: number; maxZoom?: number; center?: string; alignAbove?: number },
): Promise<boolean> {
  const domNode = store.getState().domNode;
  if (!domNode || !ids.length) return false;
  const boxes: { x0: number; y0: number; x1: number; y1: number }[] = [];
  let centre: (typeof boxes)[number] | null = null;
  for (const id of ids) {
    const node = rf.getInternalNode(id);
    if (!node) continue;
    const w = node.measured?.width ?? node.width ?? 0;
    const h = node.measured?.height ?? node.height ?? 0;
    const p = node.internals.positionAbsolute;
    boxes.push({ x0: p.x, y0: p.y, x1: p.x + w, y1: p.y + h });
    if (id === opts.center) centre = boxes[boxes.length - 1]!;
  }
  if (!boxes.length) return false;
  const c = domNode.getBoundingClientRect();
  const left = Math.max(c.left, 0);
  const top = Math.max(c.top, 0);
  const right = Math.min(c.right, window.innerWidth);
  const bottom = Math.min(c.bottom, window.innerHeight);
  if (right - left < 1 || bottom - top < 1) return false;
  const { minZoom, maxZoom: storeMax } = store.getState();
  const all = boxes.reduce((a, b) => ({
    x0: Math.min(a.x0, b.x0), y0: Math.min(a.y0, b.y0), x1: Math.max(a.x1, b.x1), y1: Math.max(a.y1, b.y1),
  }));
  const fit = Math.min(
    (right - left - 2 * PAD) / Math.max(all.x1 - all.x0, 1),
    (bottom - top - 2 * PAD) / Math.max(all.y1 - all.y0, 1),
  );
  const readable = Math.max(minZoom, Math.min(storeMax, opts.readable));
  const cap = Math.min(storeMax, Math.max(readable, opts.maxZoom ?? 1.25));
  const fits = fit >= readable;
  const zoom = fits ? Math.min(fit, cap) : readable;
  // the whole section centred whenever it fits; a clicked node (else the first
  // in reading order) only when the section is too big to be framed at once
  const target = fits ? all : (centre ?? boxes[0]!);
  const midY = (top + bottom) / 2;
  const tall = (target.y1 - target.y0) * zoom > bottom - top - 2 * PAD;
  const next: Viewport = {
    x: (left + right) / 2 - c.left - ((target.x0 + target.x1) / 2) * zoom,
    y: tall
      ? midY - (opts.alignAbove ?? ALIGN_ABOVE) - c.top - target.y0 * zoom
      : midY - c.top - ((target.y0 + target.y1) / 2) * zoom,
    zoom,
  };
  const now = rf.getViewport();
  if (Math.abs(now.zoom - zoom) / zoom < 0.02 && Math.abs(now.x - next.x) < 6 && Math.abs(now.y - next.y) < 6) return false;
  await viewCamera(rf, store, next, FOLLOW_MS);
  return true;
}

export function CanvasCopresence({ scope }: { scope?: CanvasScope }) {
  const rf = useReactFlow();
  const store = useStoreApi();
  const domNode = useStore((s) => s.domNode);
  const active = useIsPaneActive();

  // WHO MOVED THE CAMERA LAST: the page (a load, a fit) or the user — okuro's
  // own pans excluded. A canvas is settled once that has been still a while.
  const lastMove = React.useRef(0);
  React.useEffect(() => {
    lastMove.current = performance.now();
    return store.subscribe((s, prev) => {
      if (s.transform !== prev.transform && !moving.has(store.getState)) lastMove.current = performance.now();
    });
  }, [store]);

  // THE CANVAS: okuro reaches a node out of sight by panning to it.
  React.useEffect(() => {
    if (!domNode) return undefined;
    const reveal = async (el: HTMLElement): Promise<boolean> => {
      const id = el.closest<HTMLElement>(".react-flow__node")?.getAttribute("data-id");
      return id ? bringIntoSight(rf, store, [id]) : false;
    };
    // Read on every ask, too: a fit the subscription did not report (measured
    // live — okuro took the fitted view of a flow just opened for its place,
    // 60 ms before the page set the saved viewport) still restarts the clock,
    // and the first ask about a canvas waits for one quiet spell.
    let seen = "";
    const settled = () => {
      const now = performance.now();
      const t = store.getState().transform.join(",");
      if (t !== seen) {
        seen = t;
        if (!moving.has(store.getState)) lastMove.current = Math.max(lastMove.current, now);
      }
      return now - lastMove.current >= CANVAS_QUIET_MS;
    };
    return registerCanvas({ root: domNode, reveal, settled });
  }, [domNode, rf, store]);

  // Another document on this canvas: the camera okuro moved belonged to the last one.
  React.useEffect(() => () => void cameras.delete(store.getState), [store, scope?.doc]);

  // THE NODES: each rendered node is `node:<view>.<doc>.<id>`, with its title.
  const nodes = useNodes();
  const view = scope?.view;
  const doc = scope?.doc;
  const sig = nodes
    .filter((n) => !n.hidden)
    .map((n) => `${n.id}\u0001${titleOf(n) ?? ""}`)
    .join("\u0002");
  React.useEffect(() => {
    if (!view || !doc || !domNode || !active || !sig) return undefined;
    const entries = sig.split("\u0002").map((e) => e.split("\u0001") as [string, string]);
    const offs = new Map<string, () => void>();
    let raf = 0;
    let tries = 0;
    // React Flow draws the nodes after it has taken them in: attach as they appear.
    const attach = () => {
      let missing = 0;
      for (const [id, title] of entries) {
        const key = nodeKey(view, doc, id);
        if (offs.has(key)) continue;
        const el = domNode.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`);
        if (!el) {
          missing += 1;
          continue;
        }
        offs.set(key, coTargetRef(key, title || undefined)(el));
      }
      if (missing && tries++ < 30) raf = requestAnimationFrame(attach);
    };
    attach();
    return () => {
      cancelAnimationFrame(raf);
      for (const off of offs.values()) off();
    };
  }, [view, doc, domNode, active, sig]);

  return null;
}
