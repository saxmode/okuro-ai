// SPDX-License-Identifier: Apache-2.0
/**
 * CANVASES — what okuro goes to that lives on a pannable graph canvas (React
 * Flow: /flow, /workflows, the tasks gantt, the people graph …).
 *
 * A canvas node is never SCROLLED to. It sits in a transformed layer inside an
 * overflow-hidden box: laid out (so `shown()`) even far outside that box, and
 * `scrollIntoView` on it scrolls the overflow-hidden box itself — the canvas
 * then slides under its own viewport and clicks land beside the nodes. So a
 * canvas registers itself (`registerCanvas`: its box and how it brings a node
 * into sight — an animated pan/zoom, components/graph/canvas/canvas-copresence)
 * and co-presence asks:
 *
 *   onCanvas(el)        the layer never scrolls it (CopresenceLayer)
 *   inSight(el)         inside the part of its canvas the user sees — always
 *                       true for anything not on a canvas
 *   bringIntoSight(el)  its canvas pans to it; resolves when the move is over
 *   settled(el)         its canvas is not being placed by its page right now
 *                       (a flow just opened fits itself, then sets its saved
 *                       viewport 60 ms later — measured: okuro landed on the
 *                       fitted node, then the page moved it out of sight)
 *
 * DOM only, no React Flow: the store (copresence.ts) and the watch read this.
 */

export interface CanvasEntry {
  /** The canvas's box (React Flow's `.react-flow` root). */
  root: HTMLElement;
  /** Bring `el` (a node, or something inside one) into sight. True = moved there. */
  reveal: (el: HTMLElement) => Promise<boolean>;
  /** False while the PAGE is still moving the camera (not okuro). Absent = settled. */
  settled?: () => boolean;
}

/** How far inside its canvas's box a thing must be to count as in sight. */
export const SIGHT_INSET = 8;

const canvases = new Set<CanvasEntry>();

/** A canvas is mounted; the returned function says it left. */
export function registerCanvas(entry: CanvasEntry): () => void {
  canvases.add(entry);
  return () => {
    canvases.delete(entry);
  };
}

/** The innermost registered canvas `el` is drawn on, if any. */
export function canvasOf(el: Element): CanvasEntry | null {
  let best: CanvasEntry | null = null;
  for (const c of canvases) {
    if (c.root === el || !c.root.contains(el)) continue;
    if (!best || best.root.contains(c.root)) best = c;
  }
  return best;
}

/** On a registered canvas: brought into sight by its pan, never a scroll. */
export function onCanvas(el: Element): boolean {
  return !!canvasOf(el);
}

/** The part of the canvas's box the window shows, inset. Null: nothing shows. */
function sightBox(root: HTMLElement): { left: number; top: number; right: number; bottom: number } | null {
  const c = root.getBoundingClientRect();
  const w = typeof window === "undefined" ? c.right : window.innerWidth;
  const h = typeof window === "undefined" ? c.bottom : window.innerHeight;
  const box = {
    left: Math.max(c.left, 0) + SIGHT_INSET,
    top: Math.max(c.top, 0) + SIGHT_INSET,
    right: Math.min(c.right, w) - SIGHT_INSET,
    bottom: Math.min(c.bottom, h) - SIGHT_INSET,
  };
  return box.right > box.left && box.bottom > box.top ? box : null;
}

/**
 * IN SIGHT: wholly inside the part of its canvas the user sees — or, for a
 * node bigger than that part, covering its middle (it can never fit). Anything
 * not on a canvas is in sight here (the layer scrolls it, as it always did).
 */
export function inSight(el: HTMLElement): boolean {
  const canvas = canvasOf(el);
  if (!canvas) return true;
  const box = sightBox(canvas.root);
  if (!box) return false;
  const r = el.getBoundingClientRect();
  const fitsX = r.width <= box.right - box.left;
  const fitsY = r.height <= box.bottom - box.top;
  const cx = (box.left + box.right) / 2;
  const cy = (box.top + box.bottom) / 2;
  const okX = fitsX ? r.left >= box.left && r.right <= box.right : r.left <= cx && r.right >= cx;
  const okY = fitsY ? r.top >= box.top && r.bottom <= box.bottom : r.top <= cy && r.bottom >= cy;
  return okX && okY;
}

/** Not on a canvas, or its canvas's page has stopped placing it. */
export function settled(el: HTMLElement): boolean {
  const canvas = canvasOf(el);
  return !canvas?.settled || canvas.settled();
}

/** Ask `el`'s canvas to bring it into sight. False when it is on none. */
export async function bringIntoSight(el: HTMLElement): Promise<boolean> {
  const canvas = canvasOf(el);
  if (!canvas) return false;
  try {
    return await canvas.reveal(el);
  } catch {
    return false;
  }
}

/** Tests only. */
export function _resetCanvases(): void {
  canvases.clear();
}
