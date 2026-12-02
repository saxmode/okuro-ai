// <!-- AGENT_HEADER
// role: code
// purpose: useElementDock — the page side of the Dock's ELEMENT MODE (owner 2026-11-27: an item
//   carries no action icons; a click picks it and the one Dock flies under or over it with that
//   item's functions). One call per surface instead of every page hand-rolling the same three
//   steps: useDockSelection on the surface, the picked key → its functions (`functionsOf`), and the
//   <Dock selection> built from both. A pick whose item has no functions (it left the page, its
//   kind has none) goes home. A page with no home tools mounts <Dock groups={[]}> permanently: the
//   Dock is invisible at home (data-dock-empty) and flies in from home on a pick.
//   A part the page does not own (a prism block, the slides asset panel) answers for its own keys:
//   the page wraps it in <DockFunctionsProvider value={host}>, the part calls useDockFunctions
//   (hooks/dock-functions.ts, re-exported here).
// index: ElementDock | useElementDock
// AGENT_HEADER_END -->
import * as React from "react";
import {
  useDockSelection,
  type DockItem,
  type DockSelection,
  type DockSelectionOptions,
} from "@/components/ui/dock";
import type { DockFunctionsHost, DockFunctionsOf } from "./dock-functions";

export { DockFunctionsProvider, useDockFunctions, type DockFunctionsHost } from "./dock-functions";

type FunctionsOf = DockFunctionsOf;

export interface ElementDock {
  /** useDockSelection's own handle: select / clear / pending */
  sel: ReturnType<typeof useDockSelection>;
  /** for <Dock selection={…}>: the picked item with its functions, or null (the bar at home) */
  selection: DockSelection | null;
  /** the picked item's key, while it has functions */
  key: string | null;
  /** for <DockFunctionsProvider value={host}> around parts that answer for their own keys */
  host: DockFunctionsHost;
  /** ref callbacks: the surface (the Dock renders in it and clamps to it) and its scroller */
  surface: (el: HTMLElement | null) => void;
  scroller: (el: HTMLElement | null) => void;
  /** for <Dock containerRef={…}>: the surface now */
  containerRef: React.RefObject<HTMLElement | null>;
}

/** `functionsOf(key)` = the picked item's Dock line (primary last), or nothing: then the parts under
 *  the page's provider are asked, and with no answer the pick goes home.
 *  The surface and its scroller come as REF CALLBACKS (`surface`, `scroller`), not ref objects:
 *  useDockSelection listens on the element its ref holds when it mounts, so a surface that mounts
 *  later (a page that loads first, a panel that opens) would never be listened to — a new element
 *  here is a new ref object, and the selection listens again (measured: Slides' editor mounts after
 *  its deck loads; with a plain ref no pick ever landed). */
export function useElementDock(functionsOf: FunctionsOf, opts?: DockSelectionOptions): ElementDock {
  const [surfaceEl, setSurfaceEl] = React.useState<HTMLElement | null>(null);
  const [scrollEl, setScrollEl] = React.useState<HTMLElement | null>(null);
  const containerRef = React.useMemo(() => ({ current: surfaceEl }), [surfaceEl]);
  const scrollerRef = React.useMemo(() => ({ current: scrollEl }), [scrollEl]);
  const surface = React.useCallback((el: HTMLElement | null) => setSurfaceEl(el), []);
  const scroller = React.useCallback((el: HTMLElement | null) => setScrollEl(el), []);
  const sel = useDockSelection(containerRef, scrollEl ? scrollerRef : null, opts);
  const { clear } = sel;
  const clearRef = React.useRef(clear);
  clearRef.current = clear;
  const parts = React.useRef(new Set<{ current: FunctionsOf }>());
  const [, bump] = React.useReducer((n: number) => n + 1, 0);
  const host = React.useMemo<DockFunctionsHost>(() => ({
    add(fn) {
      parts.current.add(fn);
      bump();
      return () => { parts.current.delete(fn); bump(); };
    },
    clear(how) { clearRef.current(how); },
  }), []);
  const picked = sel.selected;
  let items: DockItem[] = [];
  if (picked) {
    items = functionsOf(picked.key) ?? [];
    if (!items.length) {
      for (const p of parts.current) {
        const got = p.current(picked.key);
        if (got?.length) { items = got; break; }
      }
    }
  }
  const has = items.length > 0;
  React.useEffect(() => {
    if (picked && !has) clear("no functions");
  }, [picked, has, clear]);
  const selection: DockSelection | null = picked && has
    ? { key: picked.key, element: picked.element, items, onClear: (how) => clear(how) }
    : null;
  return { sel, selection, key: selection ? picked!.key : null, host, surface, scroller, containerRef };
}
