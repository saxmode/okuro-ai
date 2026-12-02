// <!-- AGENT_HEADER
// role: code
// purpose: THE DOCK — the okuro-action-bar (rulebook component.dock; plan e4390f7c
//   §2–3; owner 2026-11-26 09111745 + A1A–A7A). ONE component, every dock an
//   instance. One line of icons: go · find · act · tools · view, a hairline between
//   groups, exactly one primary, rightmost; home bottom-centre of its surface. A
//   tapped tool glides to the right end and stays pressed (the anchor); its choices
//   appear to its left in the same line (values with counts, sub-icons, a field);
//   the primary becomes ✓. ✓ or a click outside closes all (the outside click never
//   also selects what it hit), Esc or the anchor go one level up; a one-answer tool
//   closes on the answer. A selected element sends the WHOLE bar to it, holding only
//   its functions. Narrow: `fold` groups go into one ⋯ Tools in the same line; a
//   line that still does not fit swipes. Items keep their id across lines, so the
//   same id GLIDES (magic move), new ones come in staggered after the old are out.
//   Owns position, width, motion, fold, swipe, outside-click, Esc, tooltips and the
//   toast — never a page. Motion = the engine's --motion-dock-* (reduced motion:
//   none); every size = dock-layout.ts (his artifact E).
// files: dock.tsx (this; the one import path, it re-exports useDockSelection and DOCK),
//   dock-layout.ts (pure), use-dock-selection.ts, dock.css — flat in components/ui like
//   every primitive, so the codex census counts it (catalog.test.ts reads ui/*.tsx)
// index: DockGroupId | DockValue | DockLevel | DockItem | DockGroup | DockReset |
//        DockSelection | DockProps | Dock | useDockToast
// AGENT_HEADER_END -->
import { Check, Ellipsis, FilterX, LoaderCircle, Minus, Percent, Plus, Scan, ZoomIn, type LucideIcon } from "lucide-react";
import * as React from "react";
import { Tooltip, TooltipContent, TooltipProvider, TooltipTrigger } from "@/components/ui/tooltip";
import { toast } from "@/components/ui/toast";
import { cn } from "@/lib/utils";
import {
  DOCK, DOCK_HOME, chipWidth, dockReducer, foldLine, layoutLine, placeBar, type Rect, type Slot,
} from "./dock-layout";
import "./dock.css";

export { useDockSelection } from "./use-dock-selection";
export { dockRow, DOCK_GRID, DOCK_LIST, DOCK_OPTION_OFF, type DockRowOptions, type DockRowShape } from "./dock-row";
export type { DockSelected, DockSelectionOptions } from "./use-dock-selection";
export { DOCK } from "./dock-layout";

export type DockGroupId = "go" | "find" | "act" | "tools" | "view";
/** A ref the Dock attaches to one of its elements: an object ref, or a callback
 *  (okuro's co-presence targets return their own cleanup). */
export type DockRef = React.Ref<HTMLElement> | ((el: HTMLElement | null) => void | (() => void));

/** One value of an open tool: words + count; `drill` = picking it opens its own level. */
export interface DockValue {
  id: string;
  label: string;
  /** a short word after the label (e.g. "New") */
  tag?: string;
  count?: number | null;
  selected?: boolean;
  disabled?: boolean;
  drill?: boolean;
}

/** What an open tool shows in the line. */
export type DockLevel =
  | { kind: "values"; values: DockValue[]; onPick(id: string): void; closeOnAnswer?: boolean }
  | { kind: "items"; items: DockItem[] }
  | { kind: "search"; value: string; placeholder: string; label?: string; onChange(v: string): void; onSubmit?(v: string): void };

export interface DockItem {
  /** STABLE across lines — the same id glides (magic move) */
  id: string;
  icon: LucideIcon;
  /** the tooltip and the accessible name */
  label: string;
  /** words instead of the icon: a value chip inside an open tool (a flow, "70 %") */
  text?: string;
  /** a chip's chosen state (✓ + accent ring) */
  selected?: boolean;
  primary?: boolean;
  /** "set": a 2 px accent ring */
  active?: boolean;
  badge?: number | null;
  /** a number under the icon (a category's count) */
  count?: number | null;
  disabled?: boolean;
  /** an element action running: a spinner, the other functions disabled */
  busy?: boolean;
  /** a plain action … (on a tool: runs as it opens — a page refreshes what the tool lists) */
  onSelect?(): void;
  /** … or a tool: opens in the line; `level` = the drilled path ("a/b") or null */
  open?: (level: string | null) => DockLevel;
  closeOnAnswer?: boolean;
  /** co-presence of this control */
  memberRef?: DockRef;
  /** the co-presence group it belongs to (data-okuro-member), its words as the value */
  member?: string;
  /** may go into ⋯ Tools on a narrow line (overrides its group's `fold`): the least-used */
  fold?: boolean;
  /** more words for okuro's guide (data-okuro-detail), e.g. a model's size */
  detail?: string;
}

export interface DockGroup { id: DockGroupId; items: DockItem[]; fold?: boolean }
/** Shown right of the filter item (`after`, default "filter") while filters or search are set, and in
 *  the right cluster of any open tool of that item's group (the filter, the search). */
export interface DockReset { active: boolean; label: string; onReset(): void; after?: string; memberRef?: DockRef; member?: string }
/** What the bar can fly to: an element, or anything with a box — a text selection's range,
 *  the union of several picked nodes (People's circle). */
export interface DockAnchor { getBoundingClientRect(): DOMRect }
/** The selected element: the bar flies to `element` and holds `items` (primary last). */
export interface DockSelection {
  key: string; element: HTMLElement | DockAnchor | null; items: DockItem[]; onClear(how: string): void;
  /** "above": try above the element first (a text selection — below, the bar covers the next lines) */
  prefer?: "below" | "above";
}

export interface DockProps {
  /** test id + co-presence scope (`data-dock`) */
  id: string;
  /** the toolbar's name */
  label: string;
  /** the surface it centres in and clamps to; the Dock renders inside it */
  containerRef: React.RefObject<HTMLElement | null>;
  /** the home line; exactly one item primary across the groups */
  groups: DockGroup[];
  reset?: DockReset | null;
  selection?: DockSelection | null;
  /** co-presence of the bar itself */
  rootRef?: DockRef;
  /** on a graph canvas: an invisible HOME SLOT marked data-canvas-overlay, so every fit
   *  keeps the bottom clear — the travelling bar itself is never an inset (plan §3.5) */
  canvasOverlay?: boolean;
  /** an editor's Dock: a press on it never takes the focus (the text selection stays) */
  keepFocus?: boolean;
  className?: string;
}

const OK = "dock:ok";
const TOOLS = "dock:tools";
const RESET = "dock:reset";

/** THE ZOOM TOOL (owner K2B: zoom is a view tool in the Dock, never canvas-corner controls) —
 *  one for every canvas: − · % (the zoom now under it; tap = 100 %) · + · Fit, in the line; ✓
 *  closes it. Five buttons wide, so it fits a phone canvas without swiping (328 px measured).
 *  `zoom` is the canvas's zoom now (1 = 100 %); `onZoom` sets one, `onFit` frames everything;
 *  the steps stay inside the canvas's own [min, max]. */
export const DOCK_ZOOMS = [0.25, 0.4, 0.55, 0.7, 0.85, 1, 1.25, 1.5, 2, 3, 4] as const;
export function dockZoomItem(o: { zoom: number; onZoom(z: number): void; onFit(): void; memberRef?: DockRef;
  min?: number; max?: number; steps?: readonly number[]; fold?: boolean }): DockItem {
  const lo = o.min ?? 0.1;
  const hi = o.max ?? 2;
  const steps = (o.steps ?? DOCK_ZOOMS).filter((z) => z >= lo - 0.001 && z <= hi + 0.001);
  const pct = Math.round(o.zoom * 100);
  return {
    id: "zoom", icon: ZoomIn, label: `Zoom — ${pct} %`, memberRef: o.memberRef, fold: o.fold,
    open: () => {
      const lower = steps.filter((z) => z < o.zoom - 0.001);
      const higher = steps.find((z) => z > o.zoom + 0.001);
      return { kind: "items", items: [
        { id: "zoom:out", icon: Minus, label: "Zoom out", disabled: !lower.length, onSelect: () => o.onZoom(lower[lower.length - 1]!) },
        { id: "zoom:pct", icon: Percent, count: pct, label: `${pct} % — tap for 100 %`, disabled: pct === 100 || hi < 1 || lo > 1,
          onSelect: () => o.onZoom(1) },
        { id: "zoom:in", icon: Plus, label: "Zoom in", disabled: higher == null, onSelect: () => { if (higher != null) o.onZoom(higher); } },
        { id: "zoom:fit", icon: Scan, label: "Fit everything", onSelect: o.onFit },
      ] };
    },
  };
}

/** The Dock's toast (component.toast): 6 s with an action (its way back), 3.2 s without. */
export function useDockToast() {
  return React.useCallback((text: string, opts: { action?: { label: string; onClick(): void }; onGone?(how: "undone" | "ended"): void } = {}) => {
    // `onGone` runs once: "undone" when its action was pressed, "ended" when it timed out or was closed —
    // the moment a page sends what the toast held back (a delete, a "not now")
    let done = false;
    const gone = (how: "undone" | "ended") => { if (!done) { done = true; opts.onGone?.(how); } };
    toast(text, {
      duration: opts.action ? 6000 : 3200,
      ...(opts.action ? { action: { label: opts.action.label, onClick: () => { gone("undone"); opts.action!.onClick(); } } } : {}),
      onAutoClose: () => gone("ended"),
      onDismiss: () => gone("ended"),
    });
  }, []);
}

/** One thing in the line, ready to draw. */
interface Spec {
  id: string;
  kind: Slot["kind"];
  label: string;
  icon?: LucideIcon;
  text?: string;
  count?: number | null;
  badge?: number | null;
  primary?: boolean;
  anchor?: boolean;
  ring?: boolean;
  chosen?: boolean;
  zero?: boolean;
  disabled?: boolean;
  busy?: boolean;
  fold?: boolean;
  act?: () => void;
  memberRef?: DockRef;
  member?: string;
  detail?: string;
  tag?: string;
  input?: { value: string; placeholder: string; onChange(v: string): void; onSubmit(): void };
}

/** `foldable`: a home line or an element's line — its `fold` items go into ⋯ when it does not fit (A3A) */
interface Line { name: string; home: boolean; foldable?: boolean; mid: Spec[]; right: Spec[]; folded: Spec[] }

function attach(ref: DockRef | undefined, el: HTMLElement | null): (() => void) | void {
  if (!ref) return undefined;
  if (typeof ref === "function") return (ref as (e: HTMLElement | null) => void | (() => void))(el) ?? undefined;
  (ref as React.RefObject<HTMLElement | null>).current = el;
  return () => { (ref as React.RefObject<HTMLElement | null>).current = null; };
}

/** The part of `el` on screen, in `el`'s own px: cut by the viewport and by every ancestor that
 *  clips (overflow other than visible). jsdom lays nothing out: its client size stands in. */
function visibleFrame(el: HTMLElement): { left: number; top: number; width: number; height: number } {
  const r = el.getBoundingClientRect();
  if (!r.width && !r.height) return { left: 0, top: 0, width: el.clientWidth, height: el.clientHeight };
  let l = Math.max(r.left, 0);
  let t = Math.max(r.top, 0);
  let rr = Math.min(r.right, window.innerWidth);
  let b = Math.min(r.bottom, window.innerHeight);
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const cs = getComputedStyle(p);
    if (cs.overflowX === "visible" && cs.overflowY === "visible") continue;
    const pr = p.getBoundingClientRect();
    l = Math.max(l, pr.left); t = Math.max(t, pr.top); rr = Math.min(rr, pr.right); b = Math.min(b, pr.bottom);
  }
  const width = Math.max(0, Math.round(rr - l));
  const height = Math.max(0, Math.round(b - t));
  // a surface wholly on screen keeps its own box exactly (no rounding drift); one whose visible part
  // cannot hold the bar (below the fold, nearly scrolled away) keeps the bar at its OWN bottom — never
  // above the surface on something else (measured: Knowledge at 390, the bar on the phone foot)
  const whole = { left: 0, top: 0, width: el.clientWidth, height: el.clientHeight };
  if (Math.abs(width - r.width) < 1 && Math.abs(height - r.height) < 1) return whole;
  if (height < DOCK.BAR + 2 * DOCK.EDGE || width < DOCK.BTN + 2 * DOCK.PAD + 2 * DOCK.EDGE) return whole;
  return { left: Math.round(l - r.left), top: Math.round(t - r.top), width, height };
}

/** The room an ITEM's line may use (Know lane, measured: a one-corpus list 155 px tall put the bar ON its
 *  row). The surface's own visible part horizontally; vertically the visible room of the clipping
 *  ancestors / the window, when the surface itself does not clip — a short list keeps the bar below or
 *  above the item, never on it. Home stays in the surface. */
function roomFrame(el: HTMLElement, f: { left: number; top: number; width: number; height: number }) {
  const cs = getComputedStyle(el);
  if (cs.overflowX !== "visible" || cs.overflowY !== "visible") return f;
  const r = el.getBoundingClientRect();
  if (!r.width && !r.height) return f;
  let t = 0;
  let b = window.innerHeight;
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const ps = getComputedStyle(p);
    if (ps.overflowX === "visible" && ps.overflowY === "visible") continue;
    const pr = p.getBoundingClientRect();
    t = Math.max(t, pr.top);
    b = Math.min(b, pr.bottom);
  }
  const top = Math.round(t - r.top);
  const bottom = Math.round(b - r.top);
  if (bottom - top <= f.height) return f;
  return { left: f.left, top, width: f.width, height: bottom - top };
}

const reduced = () => {
  try { return window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { return false; }
};

/** Text width in the chips' own face (the `type-small` role, read off a probe once the fonts are in). */
function useMeasure(probe: React.RefObject<HTMLSpanElement | null>) {
  const [font, setFont] = React.useState("");
  React.useLayoutEffect(() => {
    const read = () => { const el = probe.current; if (el) setFont(getComputedStyle(el).font); };
    read();
    let gone = false;
    void document.fonts?.ready.then(() => { if (!gone) read(); });
    return () => { gone = true; };
  }, [probe]);
  return React.useMemo(() => {
    let ctx: CanvasRenderingContext2D | null = null;
    try { ctx = document.createElement("canvas").getContext("2d"); } catch { ctx = null; }
    if (ctx && font) ctx.font = font;
    const cache = new Map<string, number>();
    return (t: string) => {
      const hit = cache.get(t);
      if (hit != null) return hit;
      const w = ctx && font ? Math.ceil(ctx.measureText(t).width) : t.length * 8;
      cache.set(t, w);
      return w;
    };
  }, [font]);
}

// ---- SETTLED (data-dock-settled on the bar): nothing the Dock knows of is about to move it — no
// re-read pending (a scroll's late read: data-following), what it rendered against is what a fresh
// read of its surroundings says (no slid chrome, no toast, no resize left unread), no glide of its
// own (or of its items) in flight, and the bar's box held still for two frames. While it is off,
// data-dock-busy names why. A live gate waits for this mark, never a fixed delay: under load the
// late read and the glide outlast any number of ms (todo 057f829d: +87..128 px mid-scroll at 390).
// A DOM mark no style reads, written only when it flips — never by a render.
function readKey(f: Rect, rf: Rect, whole: { width: number; height: number }, over: Rect[]): string {
  const k = (r: Rect) => `${r.left},${r.top},${r.width},${r.height}`;
  return `${k(f)}|${k(rf)}|${whole.width},${whole.height}|${over.map(k).join(";")}`;
}

function gliding(el: Element): boolean {
  if (typeof el.getAnimations !== "function") return false;
  // a finite animation still running (a spinner's infinite one is not a glide)
  return el.getAnimations({ subtree: true }).some((a) => a.playState === "running"
    && (a.effect?.getComputedTiming().endTime ?? 0) !== Infinity);
}

function useSettledMark(barRef: React.RefObject<HTMLDivElement | null>, following: boolean) {
  const followingRef = React.useRef(following);
  followingRef.current = following;
  const [mark] = React.useState(() => {
    const m = {
      fresh: null as null | (() => string),
      rendered: "",
      frame: 0,
      quiet: 0,
      box: "",
      tries: 0,
      busy: (why: string) => {
        const bar = barRef.current;
        if (!bar) return;
        if (bar.hasAttribute("data-dock-settled")) bar.removeAttribute("data-dock-settled");
        if (bar.dataset.dockBusy !== why) bar.dataset.dockBusy = why;
      },
      tick: () => {
        m.frame = 0;
        const bar = barRef.current;
        if (!bar) return;
        const r = bar.getBoundingClientRect();
        const box = `${r.left},${r.top},${r.width},${r.height}`;
        const why = followingRef.current ? "following"
          : m.fresh && m.fresh() !== m.rendered ? "read"
            : gliding(bar) ? "glide"
              : box !== m.box ? "moving" : "";
        m.box = box;
        m.quiet = why ? 0 : m.quiet + 1;
        if (!why && m.quiet >= 2) {
          delete bar.dataset.dockBusy;
          bar.setAttribute("data-dock-settled", "");
          return;
        }
        m.busy(why || "settling");
        // a Dock that never settles (a read nothing re-reads) stops checking after ~10 s; the next kick resumes
        if (++m.tries < 600) m.frame = window.requestAnimationFrame(m.tick);
      },
      // anything that may move the bar takes the mark off at once, before the next frame looks
      kick: () => {
        m.quiet = 0;
        m.tries = 0;
        m.busy("pending");
        if (m.frame || typeof window === "undefined" || typeof window.requestAnimationFrame !== "function") return;
        m.frame = window.requestAnimationFrame(m.tick);
      },
    };
    return m;
  });
  React.useEffect(() => () => { if (mark.frame) window.cancelAnimationFrame(mark.frame); mark.frame = 0; }, [mark]);
  return mark;
}

export function Dock({ id, label, containerRef, groups, reset, selection, rootRef, canvasOverlay, keepFocus, className }: DockProps) {
  const [state, dispatch] = React.useReducer(dockReducer, DOCK_HOME);
  const barRef = React.useRef<HTMLDivElement | null>(null);
  const probeRef = React.useRef<HTMLSpanElement | null>(null);
  const measure = useMeasure(probeRef);
  // the surface's VISIBLE part in its own px: a surface taller than the screen (a phone page that
  // scrolls as one) keeps the bar on screen; clipped by the viewport and by every clipping ancestor
  const [surface, setSurface] = React.useState({ left: 0, top: 0, width: 0, height: 0 });
  // the surface's WHOLE box: the canvas-inset slot marks where the bar sits once the canvas is in view
  const [whole, setWhole] = React.useState({ width: 0, height: 0 });
  const [room, setRoom] = React.useState({ left: 0, top: 0, width: 0, height: 0 });
  const [at, setAt] = React.useState<Rect | null>(null);
  // the shell's chrome floating over the surface (the corner action plate): the bar keeps clear of it
  const [chrome, setChrome] = React.useState<Rect[]>([]);
  const [swipe, setSwipe] = React.useState<{ name: string; off: number } | null>(null);
  const [swiping, setSwiping] = React.useState(false);
  // while the page scrolls the bar keeps to the visible bottom without flying (no lag behind the page)
  const [following, setFollowing] = React.useState(false);
  const [boot, setBoot] = React.useState(true);
  const [focusId, setFocusId] = React.useState<string | null>(null);
  const settled = useSettledMark(barRef, following);

  // ---- the surface's size. A passive effect: the surface is an ANCESTOR, and React
  // attaches an ancestor's ref only after its children's layout effects ran
  React.useEffect(() => {
    const el = containerRef.current ?? barRef.current?.parentElement ?? null;
    if (!el) return undefined;
    // what the Dock reads of its surroundings; put() renders it, the settled mark compares a fresh read
    const read = () => {
      const f = visibleFrame(el);
      const rf = roomFrame(el, f);
      const box = el.getBoundingClientRect();
      const modal = el.closest<HTMLElement>('[role="dialog"][aria-modal="true"], [data-slot="dialog-content"]');
      // the shell's floating layers: its chrome (the corner plate) and the toasts on screen —
      // a toast's Undo and the bar it belongs to are both reachable, never one over the other
      const over = [...document.querySelectorAll<HTMLElement>(
        '[data-screen-overlay], [data-sonner-toast]:not([data-visible="false"]):not([data-removed="true"])')]
        .filter((o) => o.getClientRects().length > 0)
        // a Dock inside a dialog avoids only what is ABOVE the dialog (toasts): the shell's chrome sits
        // under the dialog's scrim (Produce lane: the lightbox's bar lifted ~150 px over a hidden phone foot)
        .filter((o) => !modal || o.matches("[data-sonner-toast]") || modal.contains(o))
        .map((o) => o.getBoundingClientRect())
        .filter((r) => r.right > box.left && r.left < box.right && r.bottom > box.top && r.top < box.bottom)
        .map((r) => ({ left: r.left - box.left, top: r.top - box.top, width: r.width, height: r.height }));
      return { f, rf, whole: { width: el.clientWidth, height: el.clientHeight }, over };
    };
    const put = () => {
      const { f, rf, whole: wh, over } = read();
      setSurface((s) => (s.left === f.left && s.top === f.top && s.width === f.width && s.height === f.height ? s : f));
      setRoom((s) => (s.left === rf.left && s.top === rf.top && s.width === rf.width && s.height === rf.height ? s : rf));
      setWhole((w) => (w.width === wh.width && w.height === wh.height ? w : wh));
      setChrome((prev) => (JSON.stringify(prev) === JSON.stringify(over) ? prev : over));
      settled.kick();
    };
    settled.fresh = () => { const r = read(); return readKey(r.f, r.rf, r.whole, r.over); };
    put();
    if (typeof ResizeObserver === "undefined") return undefined;
    const ro = new ResizeObserver(put);
    ro.observe(el);
    document.querySelectorAll<HTMLElement>("[data-screen-overlay]").forEach((o) => ro.observe(o));
    window.addEventListener("resize", put);
    // a Dock inside a page that scrolls (a Prism document, a repo page) meets the corner plate as
    // the page moves: any scroll re-reads it, once per frame
    let frame = 0;
    let still = 0;
    const scrolled = () => {
      settled.kick();
      setFollowing(true);
      window.clearTimeout(still);
      // …and once more when the scroll ended: the shell's chrome may still be sliding (the phone foot
      // hides on scroll over ~300 ms — measured: the bar stayed 118 px high for a foot that was gone)
      still = window.setTimeout(() => { setFollowing(false); put(); }, 400);
      if (!frame) frame = window.requestAnimationFrame(() => { frame = 0; put(); });
    };
    window.addEventListener("scroll", scrolled, { capture: true, passive: true });
    // a piece of the shell's chrome that finished moving (a transform transition) is read again
    const moved = (e: TransitionEvent) => {
      if (e.target instanceof HTMLElement && e.target.matches("[data-screen-overlay]")) put();
    };
    document.addEventListener("transitionend", moved, true);
    // a toast comes and goes (and slides in): measured when the toaster changes, and once it settled
    const later: number[] = [];
    const mo = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => {
      put();
      // sonner slides a toast in over 400 ms and restacks the others: read again once it settled
      later.push(window.setTimeout(put, 450), window.setTimeout(put, 900));
    });
    // sonner's live region is always there; its list of toasts comes and goes inside it
    document.querySelectorAll('section[aria-label^="Notifications"]').forEach((t) => mo?.observe(t, {
      childList: true, subtree: true, attributes: true, attributeFilter: ["data-visible", "data-removed", "data-mounted"] }));
    return () => {
      ro.disconnect(); mo?.disconnect(); later.forEach((t) => window.clearTimeout(t)); window.cancelAnimationFrame(frame); window.clearTimeout(still);
      window.removeEventListener("resize", put); window.removeEventListener("scroll", scrolled, { capture: true });
      document.removeEventListener("transitionend", moved, true);
      settled.fresh = null;
    };
  }, [containerRef, settled]);
  // the first placement jumps; motion starts after it (and after the fonts re-measure)
  React.useEffect(() => {
    if (!surface.width) return undefined;
    const t = window.setTimeout(() => setBoot(false), 60);
    return () => window.clearTimeout(t);
  }, [surface.width]);
  // every commit: what this render placed the bar against, then check again (a DOM mark, no style reads it)
  React.useLayoutEffect(() => {
    settled.rendered = readKey(surface, room, whole, chrome);
    settled.kick();
  });

  // ---- filters never change while the bar is at an element: a selection closes any tool
  // …and an element's own tool goes with it: any change of the selection closes what is open (else the
  // tool's outside-press guard would eat the next click on a page whose element is gone)
  const selKey = selection?.key ?? null;
  const firstSel = React.useRef(true);
  React.useEffect(() => {
    if (firstSel.current) { firstSel.current = false; return; }
    dispatch({ type: "close" });
  }, [selKey]);

  // ---- the selected element's box, in surface px, followed while it moves or grows
  const element = selection?.element ?? null;
  React.useLayoutEffect(() => {
    const box = containerRef.current ?? barRef.current?.parentElement ?? null;
    if (!element || !box) { setAt(null); return undefined; }
    let raf = 0;
    const read = () => {
      const s = box.getBoundingClientRect();
      const r = element.getBoundingClientRect();
      const next = { left: r.left - s.left, top: r.top - s.top, width: r.width, height: r.height };
      setAt((p) => (p && Math.abs(p.left - next.left) < 0.5 && Math.abs(p.top - next.top) < 0.5
        && Math.abs(p.width - next.width) < 0.5 && Math.abs(p.height - next.height) < 0.5 ? p : next));
      raf = window.requestAnimationFrame(read);
    };
    read();
    return () => window.cancelAnimationFrame(raf);
  }, [element, containerRef]);

  const close = React.useCallback(() => dispatch({ type: "close" }), []);
  const up = React.useCallback(() => dispatch({ type: "up" }), []);

  // ---- the line
  const allItems = [...groups.flatMap((g) => g.items), ...(selection?.items ?? [])];
  const find = (tid: string | null) => (tid ? allItems.find((i) => i.id === tid) ?? null : null);
  // …and an open tool that is on no line any more closes too: its element stayed but its functions
  // changed (todo 653d86c3 gap 1) — else the line shows home while the tool's outside-press guard,
  // still armed, eats the next press on the page
  const toolGone = !!state.tool && state.tool !== TOOLS && !find(state.tool);
  React.useEffect(() => { if (toolGone) dispatch({ type: "close" }); }, [toolGone]);
  const toolOf = (it: DockItem, parent: string | null) => () => {
    if (state.tool === it.id && !state.level) { up(); return; }
    it.onSelect?.();
    dispatch({ type: "open", tool: it.id, parent });
  };
  const spec = (it: DockItem, extra: Partial<Spec> = {}): Spec => ({
    id: it.id, kind: it.text != null ? "chip" : "icon", label: it.label, icon: it.icon, text: it.text, chosen: it.selected,
    count: it.count, badge: it.badge, primary: it.primary,
    ring: it.active, disabled: it.disabled, busy: it.busy, memberRef: it.memberRef, member: it.member, detail: it.detail, ...extra,
  });
  const resetSpec = (r: DockReset): Spec => ({ id: RESET, kind: "icon", label: r.label, icon: FilterX, act: () => r.onReset(),
    memberRef: r.memberRef, member: r.member });
  const okSpec: Spec = { id: OK, kind: "icon", label: "Done — close", icon: Check, primary: true, act: close };

  const homeLine = (): Line => {
    const mid: Spec[] = [];
    let prevFold: boolean | null = null;
    for (const g of groups) {
      const items = g.items.filter((i) => !i.primary);
      if (!items.length) continue;
      if (mid.length) mid.push({ id: `sep:${g.id}`, kind: "sep", label: "", fold: !!(prevFold && g.fold) });
      for (const it of items) {
        mid.push(spec(it, { fold: it.fold ?? !!g.fold, act: it.open ? toolOf(it, null) : () => it.onSelect?.() }));
        if (reset?.active && it.id === (reset.after ?? "filter")) mid.push(resetSpec(reset));
      }
      prevFold = !!g.fold;
    }
    const primary = groups.flatMap((g) => g.items).find((i) => i.primary);
    const right = primary ? [spec(primary, { act: primary.open ? toolOf(primary, null) : () => primary.onSelect?.() })] : [];
    return { name: "home", home: true, foldable: true, mid, right, folded: mid.filter((s) => s.fold && s.kind !== "sep") };
  };

  const levelSpecs = (tool: DockItem, lvl: DockLevel, inner: number): Spec[] => {
    if (lvl.kind === "values") {
      return lvl.values.map((v) => ({
        id: `v:${v.id}`, kind: "chip" as const, label: v.tag ? `${v.label} — ${v.tag}` : v.label, text: v.label, tag: v.tag, count: v.count, chosen: v.selected,
        zero: v.count === 0, disabled: v.disabled,
        act: v.drill ? () => dispatch({ type: "drill", level: v.id }) : () => {
          lvl.onPick(v.id);
          if (lvl.closeOnAnswer ?? tool.closeOnAnswer) close();
        },
      }));
    }
    if (lvl.kind === "items") {
      return lvl.items.map((sub) => spec(sub, {
        act: sub.open ? () => { sub.onSelect?.(); dispatch({ type: "drill", level: sub.id }); } : () => {
          sub.onSelect?.();
          if (sub.closeOnAnswer ?? tool.closeOnAnswer) close();
        },
      }));
    }
    const submit = () => { lvl.onSubmit?.(lvl.value); close(); };
    return [{ id: `in:${tool.id}`, kind: "input", label: lvl.label ?? tool.label, w: Math.max(DOCK.BTN * 2, Math.min(DOCK.SEARCH, inner)),
      input: { value: lvl.value, placeholder: lvl.placeholder, onChange: lvl.onChange, onSubmit: submit } } as Spec & { w: number }];
  };

  const max = Math.max(DOCK.BTN + 2 * DOCK.PAD, surface.width - 2 * DOCK.EDGE);
  // an element's line: its functions, primary last; the least-used may fold into ⋯ like a home line's (A3A)
  const elementLine = (sel: DockSelection): Line => {
    const busy = sel.items.some((i) => i.busy);
    const mk = (it: DockItem) => spec(it, {
      disabled: it.disabled || (busy && !it.busy), fold: !!it.fold,
      act: it.open ? toolOf(it, null) : () => it.onSelect?.(),
    });
    const mid = sel.items.filter((i) => !i.primary).map(mk);
    return { name: `el:${sel.key}`, home: false, foldable: true, folded: mid.filter((s) => s.fold),
      mid, right: sel.items.filter((i) => i.primary).map(mk) };
  };

  const buildLine = (): Line => {
    const home = homeLine();
    if (state.tool === TOOLS) {
      const base = selection ? elementLine(selection) : home;
      return { name: "tool:tools", home: false, folded: [],
        mid: base.folded.map((s) => ({ ...s, act: (() => { const it = find(s.id); return it?.open ? () => dispatch({ type: "open", tool: it.id, parent: TOOLS }) : s.act; })() })),
        right: [{ id: TOOLS, kind: "icon", label: "Tools — tap to close", icon: Ellipsis, anchor: true, act: up }, okSpec] };
    }
    const tool = find(state.tool);
    if (state.tool && tool?.open) {
      const segs = state.level ? state.level.split("/") : [];
      let anchor: Spec = spec(tool, { anchor: true, ring: false, primary: false, busy: false, label: `${tool.label} — tap to close`, act: up });
      for (let i = 0; i < segs.length; i++) {
        const parent = tool.open(i ? segs.slice(0, i).join("/") : null);
        const seg = segs[i]!;
        if (parent.kind === "values") {
          const v = parent.values.find((x) => x.id === seg);
          if (v) anchor = { id: `v:${v.id}`, kind: "chip", label: `${v.label} — tap to go back`, text: v.label, chosen: v.selected, anchor: true, act: up };
        } else if (parent.kind === "items") {
          const sub = parent.items.find((x) => x.id === seg);
          if (sub) anchor = spec(sub, { anchor: true, ring: false, label: `${sub.label} — tap to go back`, act: up });
        }
      }
      const lvl = tool.open(state.level);
      const resetGroup = reset ? groups.find((g) => g.items.some((i) => i.id === (reset.after ?? "filter"))) : undefined;
      const resetHere = !!reset?.active && (tool.id === (reset.after ?? "filter") || !!resetGroup?.items.some((i) => i.id === tool.id));
      const cluster = [anchor, ...(resetHere && reset ? [resetSpec(reset)] : [])];
      // one id, one slot: a level that lists its own anchor again shows it once, as the anchor
      const taken = new Set(cluster.map((c) => c.id));
      const okHere = lvl.kind === "search" && lvl.onSubmit ? { ...okSpec, label: "Done — save", act: () => { lvl.onSubmit?.(lvl.value); close(); } } : okSpec;
      const right = [...cluster, okHere];
      const inner = max - 2 * DOCK.PAD - right.length * (DOCK.BTN + DOCK.GAP);
      return { name: `tool:${tool.id}/${state.level ?? ""}`, home: false, folded: [],
        mid: levelSpecs(tool, lvl, inner).filter((x) => !taken.has(x.id)), right };
    }
    if (selection) return elementLine(selection);
    return home;
  };
  const line = buildLine();

  // ---- measure, fold, lay out
  const widthOf = (s: Spec) => (s.kind === "sep" ? 1 : s.kind === "chip" ? chipWidth(s.text ?? "", s.count, !!s.chosen && !s.anchor, measure) + (s.tag ? 7 + measure(s.tag) : 0)
    : s.kind === "input" ? (s as Spec & { w?: number }).w ?? DOCK.SEARCH : DOCK.BTN);
  const slot = (s: Spec): Slot => ({ id: s.id, kind: s.kind, w: widthOf(s), fold: s.fold, chosen: s.chosen });
  let mid = line.mid;
  if (line.foldable) {
    const f = foldLine(mid.map(slot), line.right.map(slot), max - 2 * DOCK.PAD, TOOLS);
    if (f.folded.length) {
      const ids = new Set(f.mid.map((s) => s.id));
      mid = [...mid.filter((s) => ids.has(s.id))];
      const at0 = f.mid.findIndex((s) => s.id === TOOLS);
      mid.splice(at0, 0, { id: TOOLS, kind: "icon", icon: Ellipsis,
        label: `Tools — ${line.folded.map((s) => s.label.split(" — ")[0]).join(" · ")}`, act: () => dispatch({ type: "open", tool: TOOLS }) });
    }
  }
  const off = swipe && swipe.name === line.name ? swipe.off : null;
  const lay = layoutLine(mid.map(slot), line.right.map(slot), max, off);
  const place = placeBar(selection && room.width ? room : surface, lay.total, selection ? at : null, chrome, selection?.prefer);
  const homeW = line.home ? lay.total : (() => {
    const h = homeLine();
    const f = foldLine(h.mid.map(slot), h.right.map(slot), max - 2 * DOCK.PAD, TOOLS);
    return layoutLine(f.mid, h.right.map(slot), max, 0).total;
  })();
  const shown = [...mid, ...line.right];
  // A PAGE WITH NOTHING AT HOME (its tools live elsewhere; only its items use the Dock): no empty pill
  // at home — the bar is invisible there and flies in from home when an item is picked (PRODUCE lane)
  const homeEmpty = (() => { const h = line.home ? line : homeLine(); return !h.mid.length && !h.right.length; })();
  const empty = line.home && !shown.length;
  // THE ROOM THE HOME BAR TAKES, published on the surface as --dock-room (from the bar's top to the
  // surface's bottom, lift over the shell's chrome included; 0 when home is empty). A page ends its
  // lists and text there — a row can never sit under the bar (measured: Notes 1440 with the chat open,
  // ten short-list rows under it, which no inner padding could move)
  const homeRoom = homeEmpty || !surface.height ? 0
    : Math.max(0, Math.round(surface.top + surface.height - placeBar(surface, homeW, null, chrome).top));
  React.useEffect(() => {
    const box = containerRef.current;
    if (!box) return undefined;
    if (homeRoom) box.style.setProperty("--dock-room", `${homeRoom}px`);
    else box.style.removeProperty("--dock-room");
    return () => { box.style.removeProperty("--dock-room"); };
  }, [homeRoom, containerRef]);

  // ---- entering items: a delay each, fixed at first sight (after the old ones are out, + stagger each)
  const prevIds = React.useRef<Set<string>>(new Set());
  const delays = React.useRef(new Map<string, string>());
  const gone = [...prevIds.current].some((x) => !shown.some((s) => s.id === x));
  let k = 0;
  for (const s of shown) {
    if (prevIds.current.has(s.id) || delays.current.has(s.id)) continue;
    delays.current.set(s.id, `calc(var(--motion-dock-out) * ${gone ? 1 : 0} + var(--motion-dock-stagger) * ${k++})`);
  }
  // ---- leaving items: kept, shrinking out, where they were
  const last = React.useRef(new Map<string, { s: Spec; x: number; w: number }>());
  const [ghosts, setGhosts] = React.useState<{ key: string; s: Spec; x: number; w: number }[]>([]);
  React.useLayoutEffect(() => {
    const ids = new Set(shown.map((s) => s.id));
    const out = [...last.current.entries()].filter(([gid]) => !ids.has(gid));
    if (out.length && !boot && !reduced()) {
      const stamp = Date.now();
      setGhosts((g) => [...g.filter((x) => !ids.has(x.s.id)), ...out.map(([gid, v]) => ({ key: `${gid}@${stamp}`, ...v }))]);
    } else if (ghosts.some((x) => ids.has(x.s.id))) {
      setGhosts((g) => g.filter((x) => !ids.has(x.s.id)));
    }
    for (const d of [...delays.current.keys()]) if (!ids.has(d)) delays.current.delete(d);
    prevIds.current = ids;
    last.current = new Map(shown.map((s) => [s.id, { s, x: lay.pos[s.id]?.x ?? 0, w: lay.pos[s.id]?.w ?? DOCK.BTN }]));
  });
  React.useEffect(() => {
    if (!ghosts.length) return undefined;
    const t = window.setTimeout(() => setGhosts([]), 700);
    return () => window.clearTimeout(t);
  }, [ghosts]);

  // ---- a click outside an open tool only closes it: decided at pointerdown, the click it makes swallowed
  React.useEffect(() => {
    if (!state.tool) return undefined;
    const doc = document;
    // inside = the bar, or a toast (its Undo must work while a tool is open). Read off the
    // event's path at pointerdown: a re-rendered chip detaches e.target before a click
    // reaches the document (prototype trap, memory 63abbdf0)
    const inside = (e: Event) => e.composedPath().some((n) => n === barRef.current
      || (n instanceof HTMLElement && n.hasAttribute("data-sonner-toaster")));
    const down = (e: PointerEvent) => {
      if (inside(e)) return;
      e.stopPropagation();
      dispatch({ type: "close" });
      // the rest of this press (mousedown for a drag, the click) closes only: it never
      // also selects or opens what it hit. Its own listeners, so they outlive this effect.
      const eat = (ev: Event) => { ev.stopPropagation(); ev.preventDefault(); };
      const eatClick = (ev: Event) => { eat(ev); stop(); };
      const stop = () => {
        doc.removeEventListener("mousedown", eat, true);
        doc.removeEventListener("touchstart", eat, true);
        doc.removeEventListener("click", eatClick, true);
      };
      doc.addEventListener("mousedown", eat, true);
      doc.addEventListener("touchstart", eat, { capture: true, passive: false });
      doc.addEventListener("click", eatClick, true);
      window.setTimeout(stop, 600);
    };
    doc.addEventListener("pointerdown", down, true);
    return () => doc.removeEventListener("pointerdown", down, true);
  }, [state.tool]);
  // ---- Esc: one level up, before anything on the page hears it
  React.useEffect(() => {
    if (!state.tool) return undefined;
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      dispatch({ type: "up" });
    };
    window.addEventListener("keydown", key, true);
    return () => window.removeEventListener("keydown", key, true);
  }, [state.tool]);

  // ---- swipe: wheel (vertical maps to horizontal) or drag; a drag swallows its click
  const layRef = React.useRef(lay);
  layRef.current = lay;
  const nameRef = React.useRef(line.name);
  nameRef.current = line.name;
  const swipeTimer = React.useRef(0);
  const scrollBy = React.useCallback((d: number, from?: number) => {
    const w = layRef.current.swipe;
    if (!w) return;
    setSwiping(true);
    window.clearTimeout(swipeTimer.current);
    swipeTimer.current = window.setTimeout(() => setSwiping(false), 140);
    setSwipe({ name: nameRef.current, off: Math.max(0, Math.min(w.maxOff, (from ?? w.off) + d)) });
  }, []);
  React.useEffect(() => {
    const bar = barRef.current;
    if (!bar) return undefined;
    const wheel = (e: WheelEvent) => {
      if (!layRef.current.swipe) return;
      const d = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY;
      if (!d) return;
      e.preventDefault();
      scrollBy(d);
    };
    bar.addEventListener("wheel", wheel, { passive: false });
    return () => bar.removeEventListener("wheel", wheel);
  }, [scrollBy]);
  const drag = React.useRef<{ x0: number; off0: number; on: boolean; id: number } | null>(null);
  const dragged = React.useRef(false);
  const onPointerDown = (e: React.PointerEvent) => {
    dragged.current = false;
    const w = lay.swipe;
    const bar = barRef.current;
    if (!w || !bar) return;
    const x = e.clientX - bar.getBoundingClientRect().left;
    if (x < w.wl || x > w.wr) return;
    drag.current = { x0: e.clientX, off0: w.off, on: false, id: e.pointerId };
  };
  const onPointerMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d || e.pointerId !== d.id) return;
    const dx = e.clientX - d.x0;
    if (!d.on && Math.abs(dx) > 5) {
      d.on = true;
      dragged.current = true;
      try { barRef.current?.setPointerCapture(e.pointerId); } catch { /* fine */ }
    }
    if (d.on) scrollBy(-dx, d.off0);
  };
  const endDrag = () => { drag.current = null; };

  // ---- Enter on the picked item runs its line's primary (fast triage: j / k walk, Enter answers);
  // Enter on an item not yet picked still picks it (the selection hook)
  const primaryRef = React.useRef<(() => void) | null>(null);
  primaryRef.current = (() => {
    if (!selection || line.home) return null;
    const p = line.right.find((r) => r.kind !== "sep" && !r.disabled && !!r.act);
    return p?.act ?? null;
  })();
  const selEl = selection?.element instanceof HTMLElement ? selection.element : null;
  React.useEffect(() => {
    if (!selEl) return undefined;
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Enter" || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey || e.defaultPrevented) return;
      const t = e.target as Node | null;
      if (!t || !(t === selEl || selEl.contains(t))) return;
      if (selEl.hasAttribute("data-dock-open")) return; // Enter opens that row, as its click does
      if (t instanceof HTMLElement && /^(INPUT|TEXTAREA|SELECT|BUTTON|A)$/.test(t.tagName) && t !== selEl) return;
      const run = primaryRef.current;
      if (!run) return;
      e.preventDefault();
      e.stopPropagation();
      run();
    };
    document.addEventListener("keydown", key, true);
    return () => document.removeEventListener("keydown", key, true);
  }, [selEl]);

  // ---- one tab stop, arrows inside (WAI-ARIA toolbar)
  const focusable = shown.filter((s) => s.kind !== "sep" && !s.disabled);
  const tabId = focusable.some((s) => s.id === focusId) ? focusId : focusable[0]?.id ?? null;
  const onKeyDown = (e: React.KeyboardEvent) => {
    if ((e.target as HTMLElement).tagName === "INPUT") return;
    const order = [...focusable].sort((a, b) => (lay.pos[a.id]?.x ?? 0) - (lay.pos[b.id]?.x ?? 0));
    const i = order.findIndex((s) => s.id === tabId);
    const step: Record<string, number> = { ArrowRight: 1, ArrowLeft: -1, Home: -i, End: order.length - 1 - i };
    if (!(e.key in step) || i < 0) return;
    e.preventDefault();
    e.stopPropagation();
    const next = order[Math.max(0, Math.min(order.length - 1, i + step[e.key]!))];
    if (!next) return;
    setFocusId(next.id);
    barRef.current?.querySelector<HTMLElement>(`[data-dock-item="${CSS.escape(next.id)}"]`)?.focus();
  };

  // ---- the bar's own ref + co-presence
  const setBar = React.useCallback((el: HTMLDivElement | null) => {
    barRef.current = el;
    const off2 = attach(rootRef, el);
    return () => { barRef.current = null; if (typeof off2 === "function") off2(); };
  }, [rootRef]);

  const where = selection && at ? place.where : "home";
  return (
    <TooltipProvider delayDuration={350}>
      {canvasOverlay && !homeEmpty && (() => {
        // where the bar lives at home (lifted over the corner plate where they meet), as one inset
        // never the visible part: a canvas half scrolled away would fit against a slot in its middle
        const h = placeBar(whole, homeW, null, chrome);
        return <div className="dock-home-slot" data-canvas-overlay aria-hidden="true"
          style={{ left: h.left, top: h.top, width: homeW, height: whole.height ? whole.height - h.top : DOCK.BAR + DOCK.EDGE }} />;
      })()}
      <div
        ref={setBar}
        role="toolbar"
        aria-label={label}
        data-dock={id}
        data-okuro-members="button"
        data-dock-where={where}
        data-dock-line={line.name}
        data-boot={boot || !surface.width ? "" : undefined}
        data-swiping={swiping ? "" : undefined}
        data-following={following ? "" : undefined}
        data-dock-empty={empty ? "" : undefined}
        aria-hidden={empty || undefined}
        // a boolean: React 19 reads `inert=""` as false and drops it (measured 2026-11-27 — every empty
        // bar on the page was focusable and counted as shown by co-presence)
        inert={empty}
        className={cn("dock ds-blur-background ds-elevated-blurred", className)}
        // its place is a translate from the surface's corner, never left/top: a left/top glide is a layout shift (dock.css)
        style={{ transform: `translate(${place.left}px, ${place.top}px)`, width: lay.total, height: DOCK.BAR, visibility: surface.width ? undefined : "hidden" }}
        onKeyDown={onKeyDown}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerCancel={endDrag}
        onMouseDown={keepFocus ? (e) => { if ((e.target as HTMLElement).tagName !== "INPUT") e.preventDefault(); } : undefined}
        onClickCapture={(e) => { if (dragged.current) { dragged.current = false; e.stopPropagation(); e.preventDefault(); } }}
      >
        <span ref={probeRef} className="dock-probe type-small" aria-hidden="true">Mg</span>
        {shown.map((s) => {
          const p = lay.pos[s.id];
          if (!p) return null;
          return <DockSlot key={s.id} s={s} x={p.x} w={p.w} clip={p.clip} delay={delays.current.get(s.id)}
            tab={s.id === tabId} onFocusItem={setFocusId} />;
        })}
        {ghosts.map((g) => (
          <span key={g.key} className={cn("dock-item is-leaving", g.s.kind === "sep" && "is-sep", g.s.kind === "chip" && "is-chip",
            g.s.primary && "is-primary")} aria-hidden="true"
            style={{ left: g.x, width: g.w, top: g.s.kind === "sep" ? (DOCK.BAR - 24) / 2 : DOCK.PAD, height: g.s.kind === "sep" ? 24 : DOCK.BTN }}
            onAnimationEnd={() => setGhosts((all) => all.filter((x) => x.key !== g.key))}>
            <Face s={g.s} />
          </span>
        ))}
        {lay.swipe && (
          <>
            <span className="dock-fade is-left" aria-hidden="true" data-on={lay.swipe.off > 1 ? "" : undefined}
              style={{ left: lay.swipe.wl, top: DOCK.PAD, height: DOCK.BTN, width: DOCK.FADE }} />
            <span className="dock-fade is-right" aria-hidden="true" data-on={lay.swipe.off < lay.swipe.maxOff - 1 ? "" : undefined}
              style={{ left: lay.swipe.wr - DOCK.FADE, top: DOCK.PAD, height: DOCK.BTN, width: DOCK.FADE }} />
          </>
        )}
      </div>
    </TooltipProvider>
  );
}

/** What a slot shows: an icon (crossfading when it changes), a chip's words + count. */
function Face({ s }: { s: Spec }) {
  if (s.kind === "sep" || s.kind === "input") return null;
  if (s.kind === "chip") {
    return (
      <span className="dock-face">
        {s.chosen && !s.anchor && <Check className="dock-check" aria-hidden="true" />}
        <span className="dock-chip-text type-small">{s.text}</span>
        {s.count != null && <span className="dock-chip-count type-small">{s.count}</span>}
        {s.tag && <span className="dock-chip-tag type-small">{s.tag}</span>}
      </span>
    );
  }
  const Icon = s.busy ? LoaderCircle : s.icon;
  return (
    <span key={s.busy ? "busy" : s.icon?.displayName ?? s.label} className={cn("dock-face", s.busy && "is-spinning")}>
      {Icon && <Icon className="dock-icon" aria-hidden="true" />}
    </span>
  );
}

function DockSlot({ s, x, w, clip, delay, tab, onFocusItem }: {
  s: Spec; x: number; w: number; clip?: [number, number]; delay?: string; tab: boolean; onFocusItem(id: string): void;
}) {
  // a count that changed tints for 600 ms — no change is silent
  const [tick, setTick] = React.useState(false);
  const seen = React.useRef(s.count);
  React.useEffect(() => {
    if (seen.current === s.count) return undefined;
    seen.current = s.count;
    setTick(true);
    const t = window.setTimeout(() => setTick(false), 600);
    return () => window.clearTimeout(t);
  }, [s.count]);
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  React.useEffect(() => { if (s.kind === "input") inputRef.current?.focus(); }, [s.kind]);
  const memberRef = s.memberRef;
  const setEl = React.useCallback((el: HTMLElement | null) => {
    const off = attach(memberRef, el);
    return () => { if (typeof off === "function") off(); };
  }, [memberRef]);

  const hidden = clip ? clip[0] + clip[1] >= w - 1 : false;
  const style: React.CSSProperties = {
    left: x, width: w,
    top: s.kind === "sep" ? (DOCK.BAR - 24) / 2 : DOCK.PAD,
    height: s.kind === "sep" ? 24 : DOCK.BTN,
    clipPath: clip ? `inset(0 ${clip[1]}px 0 ${clip[0]}px)` : undefined,
    visibility: hidden ? "hidden" : undefined,
    animationDelay: delay,
  };
  const cls = cn("dock-item", s.kind === "sep" && "is-sep", s.kind === "chip" && "is-chip", s.kind === "input" && "is-input",
    s.primary && "is-primary", s.anchor && "is-anchor", s.ring && "is-ring", s.chosen && "is-chosen", s.zero && "is-zero",
    s.count != null && s.kind === "icon" && "has-count", tick && "is-tick");
  if (s.kind === "sep") return <span className={cls} style={style} aria-hidden="true" />;
  if (s.kind === "input" && s.input) {
    const inp = s.input;
    return (
      <span className={cls} style={style}>
        <input ref={inputRef} type="search" autoComplete="off" spellCheck={false} className="dock-input type-small"
          aria-label={s.label} placeholder={inp.placeholder} value={inp.value} data-dock-item={s.id}
          onChange={(e) => inp.onChange(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); inp.onSubmit(); } }} />
      </span>
    );
  }
  const name = s.kind === "chip" && s.count != null ? `${s.label} — ${s.count}` : s.count != null ? `${s.label} — ${s.count}` : s.label;
  const button = (
    <button ref={setEl} type="button" className={cls} style={style} data-dock-item={s.id}
      aria-label={name} aria-pressed={s.anchor || s.ring || s.chosen ? true : undefined}
      aria-busy={s.busy || undefined} disabled={s.disabled || s.busy} tabIndex={tab ? 0 : -1}
      data-okuro-member={s.member} data-okuro-value={s.member ? s.label : undefined} data-okuro-detail={s.detail}
      onFocus={() => onFocusItem(s.id)} onClick={(e) => { e.stopPropagation(); s.act?.(); }}>
      <Face s={s} />
      {s.badge ? <span className="dock-badge type-label">{s.badge}</span> : null}
      {s.count != null && s.kind === "icon" && <span className="dock-count type-label">{s.count}</span>}
    </button>
  );
  if (s.kind === "chip") return button;
  return (
    <Tooltip>
      <TooltipTrigger asChild>{button}</TooltipTrigger>
      <TooltipContent>{s.label}</TooltipContent>
    </Tooltip>
  );
}
