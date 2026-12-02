// <!-- AGENT_HEADER
// role: code
// purpose: THE DOCK'S LAYOUT, PURE (the okuro-action-bar, plan e4390f7c §2.3–2.5,
//   §3.1): no DOM, no React — widths in, positions out, so every number the owner
//   decided is unit-tested. One line: bar 64 · buttons 48 · pad 8 · gap 8 · 20 px
//   from the surface's edge · 10 px from an element (his artifact E). A home line
//   that does not fit folds its `fold` groups into ONE ⋯ Tools (A3A); a line that
//   still does not fit SWIPES — the right cluster (anchor, reset, ✓) stays, the
//   middle scrolls, partly visible slots are clipped (A1A). The bar sits home
//   bottom-centre, or below / above / at the bottom of a selected element, centred
//   on it and held 20 px inside (A2A). The state of an open tool is a path of
//   drilled levels; Esc / the pressed icon go one level up, ✓ / outside close all.
// index: DOCK | Slot | chipWidth | rowWidth | foldLine | LineLayout | layoutLine |
//        Rect | placeBar | DockState | DockAction | DOCK_HOME | dockReducer | levelUp
// AGENT_HEADER_END -->

/** His artifact's sizes (prototype E), in px. The one source: dock.tsx positions
 *  from these and dock.css carries none of them. */
export const DOCK = {
  BAR: 64,
  BTN: 48,
  PAD: 8,
  GAP: 8,
  EDGE: 20,
  NEAR: 10,
  FADE: 24,
  SEARCH: 320,
} as const;

/** One slot of the line, already measured. `fold` = may go into ⋯ Tools (home only);
 *  `chosen` = the value to scroll into view when a swiping level opens. */
export interface Slot {
  id: string;
  kind: "icon" | "chip" | "sep" | "input";
  w: number;
  fold?: boolean;
  chosen?: boolean;
}

/** A value chip: 12 px of padding each side, the words, 7 px + the count, 20 px for ✓. */
export function chipWidth(text: string, count: number | null | undefined, chosen: boolean, measure: (t: string) => number): number {
  let w = 24 + measure(text);
  if (count != null) w += 7 + measure(String(count));
  if (chosen) w += 20;
  return Math.ceil(w);
}

export function rowWidth(slots: readonly Slot[]): number {
  return slots.reduce((w, s, i) => w + s.w + (i ? DOCK.GAP : 0), 0);
}

/** A3A: a home line too wide for `inner` (the bar's width less its padding) puts every
 *  `fold` slot into one ⋯ at the first folded position. A hairline folds with it only
 *  when it is itself marked `fold` (it sits between two folded groups). */
export function foldLine(mid: readonly Slot[], right: readonly Slot[], inner: number, toolsId: string):
  { mid: Slot[]; folded: string[] } {
  if (rowWidth([...mid, ...right]) <= inner || !mid.some((s) => s.fold && s.kind !== "sep")) return { mid: [...mid], folded: [] };
  const out: Slot[] = [];
  const folded: string[] = [];
  let placed = false;
  for (const s of mid) {
    if (!s.fold) { out.push(s); continue; }
    if (s.kind !== "sep") folded.push(s.id);
    if (!placed) { out.push({ id: toolsId, kind: "icon", w: DOCK.BTN }); placed = true; }
  }
  // a hairline never ends the line or sits beside ⋯ twice
  const clean = out.filter((s, i) => !(s.kind === "sep" && (i === out.length - 1 || out[i + 1]?.kind === "sep")));
  return { mid: clean, folded };
}

export interface LineLayout {
  /** the bar's width */
  total: number;
  mode: "fit" | "swipe";
  /** each slot's left and width inside the bar; `clip` = px cut off [left, right] */
  pos: Record<string, { x: number; w: number; clip?: [number, number] }>;
  /** the swiping window, in bar px, and how far the middle is scrolled */
  swipe: { wl: number; wr: number; maxOff: number; off: number } | null;
}

/** The line in a bar at most `max` wide. `off` = the middle's scroll (null: the first
 *  view of this line — a chosen slot is scrolled into the middle of the window). */
export function layoutLine(mid: readonly Slot[], right: readonly Slot[], max: number, off: number | null): LineLayout {
  const inner = max - 2 * DOCK.PAD;
  const rightW = rowWidth(right);
  const swipe = rowWidth([...mid, ...right]) > inner;
  const total = swipe ? max : rowWidth([...mid, ...right]) + 2 * DOCK.PAD;
  const pos: LineLayout["pos"] = {};
  const wl = DOCK.PAD;
  const wr = total - DOCK.PAD - (right.length ? rightW + DOCK.GAP : 0);
  let x = 0;
  for (const s of mid) { pos[s.id] = { x: wl + x, w: s.w }; x += s.w + DOCK.GAP; }
  const content = Math.max(0, x - DOCK.GAP);
  let rx = wr + (right.length ? DOCK.GAP : 0);
  for (const s of right) { pos[s.id] = { x: rx, w: s.w }; rx += s.w + DOCK.GAP; }
  if (!swipe) return { total, mode: "fit", pos, swipe: null };
  const win = wr - wl;
  const maxOff = Math.max(0, content - win);
  let o = off;
  if (o == null) {
    const c = mid.find((s) => s.chosen);
    const p = c ? pos[c.id] : undefined;
    o = p ? p.x - wl - (win - p.w) / 2 : 0;
  }
  o = Math.max(0, Math.min(maxOff, o));
  for (const s of mid) {
    const p = pos[s.id]!;
    p.x -= o;
    p.clip = [Math.max(0, wl - p.x), Math.max(0, p.x + p.w - wr)];
  }
  return { total, mode: "swipe", pos, swipe: { wl, wr, maxOff, off: o } };
}

export interface Rect { left: number; top: number; width: number; height: number }

/** Where the bar goes (§2.4), in surface px. Home: centred, 20 px over the bottom.
 *  At an element: below it (10 px) if that stays 20 px above the bottom, else above
 *  it if that stays 20 px below the top, else the home bottom; centred on it,
 *  held between 20 px and the far edge less 20 px (A2A).
 *  `avoid`: the shell's layers floating over the surface — its chrome (`data-screen-overlay`,
 *  the corner action plate, on every page) and the toasts on screen. The bar never sits
 *  under one: a spot that would is lifted to 20 px above it, and "below the element"
 *  counts it as the bottom. */
export function placeBar(surface: { width: number; height: number; left?: number; top?: number }, total: number, at?: Rect | null,
  avoid: readonly Rect[] = [], prefer?: "below" | "above"): { left: number; top: number; where: "home" | "below" | "above" | "beside" | "bottom" } {
  // the surface's VISIBLE part (left/top/width/height, in surface px): a surface taller than the
  // screen (a phone page that scrolls as one) keeps its home on screen, at the visible bottom
  const fl = surface.left ?? 0;
  const ft = surface.top ?? 0;
  const fr = fl + surface.width;
  const fb = ft + surface.height;
  const meets = (left: number, top: number) => avoid.some((a) => left < a.left + a.width && left + total > a.left
    && top < a.top + a.height + DOCK.EDGE && top + DOCK.BAR + DOCK.EDGE > a.top);
  const lift = (left: number, top: number) => avoid.reduce((t, a) => (left < a.left + a.width && left + total > a.left
    && t < a.top + a.height && t + DOCK.BAR + DOCK.EDGE > a.top ? Math.min(t, a.top - DOCK.EDGE - DOCK.BAR) : t), top);
  const bottom = fb - DOCK.BAR - DOCK.EDGE;
  if (!at) {
    const left = Math.round(fl + (surface.width - total) / 2);
    return { left, top: Math.round(lift(left, bottom)), where: "home" };
  }
  const lo = fl + DOCK.EDGE;
  const hi = Math.max(lo, fr - DOCK.EDGE - total);
  // BESIDE (owner 2026-11-27): an item shorter than the bar (a list row) gets the bar on its own line,
  // right-aligned inside it — under it, the bar covered the next 1–2 rows and their clicks (measured:
  // chat list). Not for a text selection (prefer "above"); not when the row cannot hold the bar.
  if (!prefer && at.height < DOCK.BAR && at.width >= total + 2 * DOCK.PAD) {
    const bl = Math.round(Math.min(hi, Math.max(lo, at.left + at.width - DOCK.PAD - total)));
    const bt = Math.round(Math.min(fb - DOCK.BAR, Math.max(ft, at.top + at.height / 2 - DOCK.BAR / 2)));
    if (!meets(bl, bt)) return { left: bl, top: bt, where: "beside" };
  }
  const left = Math.round(Math.min(hi, Math.max(lo, at.left + at.width / 2 - total / 2)));
  const b = at.top + at.height;
  const below = b + DOCK.NEAR + DOCK.BAR <= fb - DOCK.EDGE && !meets(left, b + DOCK.NEAR) ? b + DOCK.NEAR : null;
  const above = at.top - DOCK.NEAR - DOCK.BAR >= ft + DOCK.EDGE && !meets(left, at.top - DOCK.NEAR - DOCK.BAR)
    ? at.top - DOCK.NEAR - DOCK.BAR : null;
  // a text selection asks for above first: below, the bar would cover the lines after it
  const order: ("below" | "above")[] = prefer === "above" ? ["above", "below"] : ["below", "above"];
  for (const w of order) {
    const t = w === "below" ? below : above;
    if (t != null) return { left, top: Math.round(t), where: w };
  }
  return { left, top: Math.round(lift(left, bottom)), where: "bottom" };
}

/** An open tool: its item id, the path of levels drilled into it ("a/b"), and the tool
 *  it was opened from (⋯ Tools on a narrow line: Esc goes back there). */
export interface DockState { tool: string | null; level: string | null; parent: string | null }
export type DockAction =
  | { type: "open"; tool: string; parent?: string | null }
  | { type: "drill"; level: string }
  | { type: "up" }
  | { type: "close" };

export const DOCK_HOME: DockState = { tool: null, level: null, parent: null };

/** One level up a drilled path: "a/b" → "a", "a" → null. */
export function levelUp(level: string | null): string | null {
  if (!level) return null;
  const i = level.lastIndexOf("/");
  return i < 0 ? null : level.slice(0, i);
}

export function dockReducer(s: DockState, a: DockAction): DockState {
  switch (a.type) {
    case "open":
      return { tool: a.tool, level: null, parent: a.parent ?? null };
    case "drill":
      return s.tool ? { ...s, level: s.level ? `${s.level}/${a.level}` : a.level } : s;
    case "up":
      if (!s.tool) return s;
      if (s.level) return { ...s, level: levelUp(s.level) };
      if (s.parent) return { tool: s.parent, level: null, parent: null };
      return DOCK_HOME;
    case "close":
      return s.tool ? DOCK_HOME : s;
    default:
      return s;
  }
}
