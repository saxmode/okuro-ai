// <!-- AGENT_HEADER
// role: code
// purpose: Where the Studio canvas OPENS, and that it never shows a step cut in
//   half (coordinator review F1, option C, 2026-11-22).
//   - The view opens at 100 % on the step that ran last (design W9). That step
//     lies WHOLE in the free part of the canvas together with its wired inputs
//     (one hop upstream): the group is centred when it fits, else left-aligned
//     at the free start with the step whole.
//   - No step is ever cut by the free part's edge: a step that cannot be shown
//     whole lies entirely outside it.
//   - edgeCounts says how many steps lie out on each side, for studio-tab's
//     "‹ 1 more" hints; bringIn pans the nearest of them in.
//   Pure geometry: steps in flow units, the free part in px from the canvas's
//   top left.
// index: Rect | Viewport | Side | openingFrame | bringIn | edgeCounts
// AGENT_HEADER_END -->
import type { Box } from "./studio-place";

/** A rectangle in px from the canvas's top left. */
export interface Rect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}
export interface Viewport {
  x: number;
  y: number;
  zoom: number;
}
export type Side = "left" | "right" | "top" | "bottom";
export type Step = Box & { id: string };

interface Seen { l: number; t: number; r: number; b: number }
const EPS = 0.5;
const seen = (n: Box, x: number, y: number, z: number): Seen =>
  ({ l: x + n.x * z, t: y + n.y * z, r: x + (n.x + n.w) * z, b: y + (n.y + n.h) * z });
const within = (s: Seen, a: Rect) => s.l >= a.left - EPS && s.t >= a.top - EPS && s.r <= a.right + EPS && s.b <= a.bottom + EPS;
const apart = (s: Seen, a: Rect) => s.r <= a.left + EPS || s.l >= a.right - EPS || s.b <= a.top + EPS || s.t >= a.bottom - EPS;
const hull = (bs: readonly Box[]): Box => {
  const l = Math.min(...bs.map((b) => b.x)), t = Math.min(...bs.map((b) => b.y));
  return { x: l, y: t, w: Math.max(...bs.map((b) => b.x + b.w)) - l, h: Math.max(...bs.map((b) => b.y + b.h)) - t };
};
/** Above this many steps the search below is skipped (its cost grows with the cube). */
const SEARCH_MAX = 60;

/** The view nearest (x0, y0) at zoom `z` in which every `must` step lies whole inside
 *  `inner`, and every step lies either whole inside `inner` or wholly outside `free`:
 *  never cut by the free part's edge, never under the hints' band between the two.
 *  Of those views, the one with the most `prefer` steps inside wins. The candidates
 *  are the views that put some step's edge on an edge of `inner` or of `free`.
 *  Null when no view qualifies. */
function settle(steps: readonly Step[], must: ReadonlySet<string>, prefer: ReadonlySet<string>,
  x0: number, y0: number, z: number, free: Rect, inner: Rect): { x: number; y: number } | null {
  if (steps.length > SEARCH_MAX) return null;
  const xs = new Set([x0]), ys = new Set([y0]);
  for (const n of steps) {
    xs.add(inner.left - n.x * z).add(inner.right - (n.x + n.w) * z).add(free.left - (n.x + n.w) * z).add(free.right - n.x * z);
    ys.add(inner.top - n.y * z).add(inner.bottom - (n.y + n.h) * z).add(free.top - (n.y + n.h) * z).add(free.bottom - n.y * z);
  }
  let best: { x: number; y: number } | null = null;
  let bestKept = -1, bestMove = Infinity;
  for (const x of xs) {
    for (const y of ys) {
      let ok = true, kept = 0;
      for (const n of steps) {
        const s = seen(n, x, y, z);
        const inside = within(s, inner);
        if ((must.has(n.id) && !inside) || (!inside && !apart(s, free))) {
          ok = false;
          break;
        }
        if (inside && prefer.has(n.id)) kept += 1;
      }
      if (!ok) continue;
      const move = Math.abs(x - x0) + Math.abs(y - y0);
      if (kept > bestKept || (kept === bestKept && move < bestMove - 1e-6)) {
        best = { x, y };
        bestKept = kept;
        bestMove = move;
      }
    }
  }
  return best;
}

const innerOf = (free: Rect, inset: { x: number; y: number }): Rect =>
  ({ left: free.left + inset.x, top: free.top + inset.y, right: free.right - inset.x, bottom: free.bottom - inset.y });

/** WHERE THE CANVAS OPENS (option C). The zoom is 100 % (W9). `focus` (studio-tab
 *  openingFocus) and its wired inputs, one hop upstream (`wires`, from → to), lie whole
 *  inside the free part, kept `inset` in: the group is centred if it fits, else
 *  left-aligned at the free start with the focus whole. Every other step is whole
 *  inside or wholly outside, never cut.
 *  A FREE PART SMALLER THAN THE STEP at 100 % (1280 × 800 beside the side panel: 672 ×
 *  355 px under the guide) cannot hold it whole at 100 %. Then the focus opens whole at
 *  the largest zoom from `minZoom` (Lens size S) at which it fits, as on a phone. If
 *  no view qualifies even so, the preferred position stands. `maxZoom` is the lowest
 *  zoom reached while the opening settles: a step's size follows the zoom (Lens size M
 *  from 0.8, S from 0.45), so a settling opening never zooms in again. */
export function openingFrame(steps: readonly Step[], wires: readonly { from: string; to: string }[],
  focus: string | undefined, free: Rect, inset: { x: number; y: number }, minZoom = 0.45, maxZoom = 1): Viewport | null {
  const inner = innerOf(free, inset);
  const w = inner.right - inner.left, h = inner.bottom - inner.top;
  if (!steps.length || w <= 0 || h <= 0) return null;
  const f = steps.find((n) => n.id === focus) ?? steps[0]!;
  const z = Math.max(minZoom, Math.min(1, maxZoom, w / f.w, h / f.h));
  const inputs = steps.filter((n) => n.id !== f.id && wires.some((e) => e.to === f.id && e.from === n.id));
  const g = hull([f, ...inputs]);
  let x = g.w * z <= w ? inner.left + (w - g.w * z) / 2 - g.x * z : inner.left - g.x * z;
  // the focus whole: when the group is wider than the free part, its inputs run off to the left
  if (x + (f.x + f.w) * z > inner.right) x = inner.right - (f.x + f.w) * z;
  if (f.w * z > w) x = inner.left - f.x * z;
  const y = g.h * z <= h ? inner.top + (h - g.h * z) / 2 - g.y * z
    : f.h * z <= h ? inner.top + (h - f.h * z) / 2 - f.y * z : inner.top - f.y * z;
  const at = settle(steps, new Set([f.id]), new Set(inputs.map((n) => n.id)), x, y, z, free, inner);
  return { ...(at ?? { x, y }), zoom: z };
}

/** Which side of the free part a step lies wholly beyond (null: in view, or cut). */
function sideOf(s: Seen, free: Rect): Side | null {
  if (s.r <= free.left + EPS) return "left";
  if (s.l >= free.right - EPS) return "right";
  if (s.b <= free.top + EPS) return "top";
  if (s.t >= free.bottom - EPS) return "bottom";
  return null;
}

/** How many steps lie wholly outside the free part, by side, in the view `vp`. */
export function edgeCounts(steps: readonly Step[], vp: Viewport, free: Rect): Record<Side, number> {
  const out: Record<Side, number> = { left: 0, right: 0, top: 0, bottom: 0 };
  for (const n of steps) {
    const side = sideOf(seen(n, vp.x, vp.y, vp.zoom), free);
    if (side) out[side] += 1;
  }
  return out;
}

/** What a "‹ 1 more" hint does: the nearest step out on `side` comes in at that side,
 *  whole, at the zoom of `vp`, and still no step is cut. Null when nothing lies out
 *  there. */
export function bringIn(steps: readonly Step[], side: Side, vp: Viewport, free: Rect,
  inset: { x: number; y: number }): { x: number; y: number } | null {
  const inner = innerOf(free, inset);
  const z = vp.zoom;
  const out = steps.map((n) => ({ n, s: seen(n, vp.x, vp.y, z) })).filter(({ s }) => sideOf(s, free) === side);
  if (!out.length) return null;
  const near = out.reduce((a, b) => {
    if (side === "left") return b.s.r > a.s.r ? b : a;
    if (side === "right") return b.s.l < a.s.l ? b : a;
    if (side === "top") return b.s.b > a.s.b ? b : a;
    return b.s.t < a.s.t ? b : a;
  });
  let x = vp.x, y = vp.y;
  if (side === "left") x += inner.left - near.s.l;
  if (side === "right") x += inner.right - near.s.r;
  if (side === "top") y += inner.top - near.s.t;
  if (side === "bottom") y += inner.bottom - near.s.b;
  return settle(steps, new Set([near.n.id]), new Set(), x, y, z, free, inner) ?? { x, y };
}
