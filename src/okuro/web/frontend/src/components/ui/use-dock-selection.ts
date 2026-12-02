// <!-- AGENT_HEADER
// role: code
// purpose: THE DOCK'S ELEMENT SELECTION (plan e4390f7c §3.3): which element of a
//   surface the Dock is at. Marks it (`data-dock-selected`: outlined; `aria-current`: the pick, heard) and the
//   surface (`data-dock-focus`: every other `[data-dock-element]` dims to 0.42),
//   brings a half-visible element fully into view FIRST — its own scroller, or the
//   page's `reveal` on a canvas — and only then hands it over (the bar flies after
//   the scroll); re-finds the element by key after the page re-renders (React may
//   replace the node). `native` surfaces (the default) are run by the hook: a tap on
//   a `[data-dock-key]` element selects / deselects it, a tap on empty space, Esc and
//   the USER's scroll (its scroller, or any scroller around the surface — a phone page
//   scrolls as one) go home — a programmatic scroll never counts. A canvas page
//   (React Flow owns clicks, Esc and panning) passes `native: false`, calls select /
//   clear itself and clears on the user's pan.
// index: DockSelected | DockSelectionOptions | useDockSelection
// AGENT_HEADER_END -->
import * as React from "react";

export interface DockSelected { key: string; element: HTMLElement }

export interface DockSelectionOptions {
  /** the element of a key now (default: `[data-dock-key="<key>"]` in the container) */
  find?: (key: string) => HTMLElement | null;
  /** bring it fully into view (a canvas's camera); default: scroll `scrollerRef` */
  reveal?: (el: HTMLElement, key: string) => Promise<unknown> | void;
  /** the hook went home by itself (scroll · empty tap · Esc) — `how` says which */
  onClear?: (how: string) => void;
  /** false: the page owns clicks, Esc and the user's moves (a React Flow canvas) */
  native?: boolean;
}

const SETTLE = 120;
const CAP = 1000;

/** The smallest scroll that shows `el` whole inside `sc` (24 px clear), or null. */
/** Shown? The browser's own answer where it has one (a row in a closed <details> keeps its client rects —
 *  Work lane, measured 16 of 20 settings findings); else laid out at all. */
function shown(el: Element): boolean {
  const cv = (el as Element & { checkVisibility?: () => boolean }).checkVisibility;
  return typeof cv === "function" ? cv.call(el) : el.getClientRects().length > 0;
}

/** How many native selection hooks listen on each surface (one is the rule). */
const HOOKS_ON = new WeakMap<HTMLElement, number>();

function visibleDelta(el: HTMLElement, sc: HTMLElement): { dx: number; dy: number } | null {
  const s = sc.getBoundingClientRect();
  const r = el.getBoundingClientRect();
  const m = 8;
  let dx = 0;
  let dy = 0;
  if (r.top < s.top + m) dy = r.top - s.top - 24;
  else if (r.bottom > s.bottom - m) dy = Math.min(r.bottom - s.bottom + 24, r.top - s.top - 24);
  if (r.left < s.left + m) dx = r.left - s.left - 24;
  else if (r.right > s.right - m) dx = Math.min(r.right - s.right + 24, r.left - s.left - 24);
  return Math.abs(dx) > 1 || Math.abs(dy) > 1 ? { dx, dy } : null;
}

export function useDockSelection(
  containerRef: React.RefObject<HTMLElement | null>,
  scrollerRef?: React.RefObject<HTMLElement | null> | null,
  opts: DockSelectionOptions = {},
) {
  const { native = true } = opts;
  const optsRef = React.useRef(opts);
  optsRef.current = opts;
  const [key, setKey] = React.useState<string | null>(null);
  const [ready, setReady] = React.useState(false);
  const [element, setElement] = React.useState<HTMLElement | null>(null);
  const programmatic = React.useRef(false);
  const keyRef = React.useRef(key);
  keyRef.current = key;

  const findEl = React.useCallback((k: string) => {
    const f = optsRef.current.find;
    if (f) return f(k);
    const box = containerRef.current;
    if (box?.getAttribute("data-dock-key") === k) return box; // a row that is its own surface
    return box?.querySelector<HTMLElement>(`[data-dock-key="${CSS.escape(k)}"]`) ?? null;
  }, [containerRef]);

  const clear = React.useCallback((how = "deselect") => {
    if (keyRef.current == null) return;
    keyRef.current = null;
    setKey(null);
    setReady(false);
    optsRef.current.onClear?.(how);
  }, []);

  // ONE PICK PER PAGE: a pick on one surface lets go of the pick on every other (chat: the list and the
  // conversation are two surfaces — two bars at once was the gap). Canvases (native: false) keep theirs:
  // their pick is the editor's state, not only the bar's
  const self = React.useId();
  const select = React.useCallback((k: string, el?: HTMLElement | null) => {
    if (keyRef.current === k) return;
    keyRef.current = k;
    setKey(k);
    window.dispatchEvent(new CustomEvent("okuro:dock-pick", { detail: self }));
    setReady(false);
    const target = el ?? findEl(k);
    if (!target) { setReady(true); return; }
    const reveal = optsRef.current.reveal;
    const done = () => { if (keyRef.current === k) setReady(true); };
    if (reveal) { void Promise.resolve(reveal(target, k)).finally(done); return; }
    const sc = scrollerRef?.current;
    const d = sc ? visibleDelta(target, sc) : null;
    if (!sc || !d) { done(); return; }
    // the scroll first, THEN the bar flies; this scroll is ours, not the person's
    programmatic.current = true;
    let reduced = false;
    try { reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches; } catch { /* fine */ }
    sc.scrollBy({ left: d.dx, top: d.dy, behavior: reduced ? "auto" : "smooth" });
    let settle = 0;
    let cap = 0;
    const finish = () => {
      sc.removeEventListener("scroll", onScroll);
      window.clearTimeout(settle);
      window.clearTimeout(cap);
      const d2 = visibleDelta(target, sc);
      if (d2) { sc.scrollLeft += d2.dx; sc.scrollTop += d2.dy; }
      window.setTimeout(() => { programmatic.current = false; done(); }, 30);
    };
    const onScroll = () => { window.clearTimeout(settle); settle = window.setTimeout(finish, SETTLE); };
    sc.addEventListener("scroll", onScroll, { passive: true });
    settle = window.setTimeout(finish, SETTLE + 40);
    cap = window.setTimeout(finish, CAP);
  }, [findEl, scrollerRef, self]);
  React.useEffect(() => {
    if (!native) return undefined;
    const other = (e: Event) => { if ((e as CustomEvent).detail !== self && keyRef.current) clear("another pick"); };
    window.addEventListener("okuro:dock-pick", other);
    return () => window.removeEventListener("okuro:dock-pick", other);
  }, [native, self, clear]);

  // the element of the key, found again after every render, and the marks: written ONLY where
  // what is marked changed. Never taken off and put back by a render that keeps them — a layout
  // read between the two (this effect's own, or any other in the commit) lets the browser resolve
  // the surface unmarked: every other element jumped to full opacity and faded back to 0.42, on
  // every render (the Studio flicker, measured 2026-11-27: during a node drag the other nodes stood
  // at 1.0 in 104 of 131 frames, during a zoom in 52 of 85).
  const marked = React.useRef<{ el: HTMLElement; box: HTMLElement } | null>(null);
  // THE PICK, TO ASSISTIVE TECH (B16): aria-current="true" on the picked element — valid on any role,
  // where aria-selected is not. Only ever taken off where this hook put it: an element whose page set
  // its own aria-current (a nav link's "page") keeps it.
  const ownCurrent = React.useRef<HTMLElement | null>(null);
  const mark = React.useCallback((next: { el: HTMLElement; box: HTMLElement } | null) => {
    const m = marked.current;
    if (m?.el !== next?.el) {
      m?.el.removeAttribute("data-dock-selected");
      if (m?.el && ownCurrent.current === m.el) { m.el.removeAttribute("aria-current"); ownCurrent.current = null; }
      next?.el.setAttribute("data-dock-selected", "");
      if (next?.el && !next.el.hasAttribute("aria-current")) { next.el.setAttribute("aria-current", "true"); ownCurrent.current = next.el; }
    }
    if (m?.box !== next?.box) {
      m?.box.removeAttribute("data-dock-focus");
      next?.box.setAttribute("data-dock-focus", "");
    }
    marked.current = next;
  }, []);
  React.useLayoutEffect(() => {
    const box = containerRef.current;
    const el = key ? findEl(key) : null;
    if (el !== element) setElement(el);
    // the picked item is gone from the page (a row replaced by its opened view): the pick goes with it,
    // so the bar never comes back to a later row with the same key (Produce lane: Lists, Close)
    if (key && ready && !el && element) {
      mark(null);
      clear("gone");
      return;
    }
    // the picked item is no longer shown (opening it hid its list, a fold closed): home. Only where the
    // surface itself is laid out — jsdom lays nothing out and keeps its picks
    if (el && ready && box && shown(box) && !shown(el)) {
      mark(null);
      clear("hidden");
      return;
    }
    mark(box && el ? { el, box } : null);
  });
  // the surface goes: it keeps no mark
  React.useLayoutEffect(() => () => mark(null), [mark]);

  // native surfaces: taps on elements, empty taps, Esc and the person's scroll
  // the surface (and its scroller) as they are NOW: one that mounts after the hook — a dialog's body,
  // a tab panel, a list shown later — gets its listeners when it appears (Know lane: Add-files dialog)
  const [liveBox, setLiveBox] = React.useState<HTMLElement | null>(null);
  const [liveSc, setLiveSc] = React.useState<HTMLElement | null>(null);
  const readSurface = () => {
    if (containerRef.current !== liveBox) setLiveBox(containerRef.current);
    const sc0 = scrollerRef?.current ?? null;
    if (sc0 !== liveSc) setLiveSc(sc0);
  };
  React.useLayoutEffect(readSurface);
  // …and again once the whole tree is committed: a box rendered by a PARENT of the hook's component gets
  // its ref after this component's layout effects (Produce lane: a dialog's body, a page's surface div)
  React.useEffect(readSurface);
  React.useEffect(() => {
    if (!native) return undefined;
    const box = liveBox;
    const sc = liveSc;
    if (!box) return undefined;
    // ONE SURFACE, ONE HOOK (Work lane, measured: two lists each with their own hook on one page box
    // fought under one-pick-per-page and only the last kept the pick — no bar on Scheduled, run page).
    // Lists that share a box take one selection: components/ui/dock-surface (useDockSurfaceRoot).
    const n = (HOOKS_ON.get(box) ?? 0) + 1;
    HOOKS_ON.set(box, n);
    if (n > 1 && import.meta.env?.DEV) {
      console.warn("[dock] two selection hooks on one surface — share one via components/ui/dock-surface", box);
    }
    // THE PICK COMES AFTER THE PAGE'S OWN CLICK (Deliver lane, measured): picking inside a listener on the
    // surface re-rendered the item before React dispatched the same click — a replaced node lost its
    // onClick (Assets: the card picked but never opened). So the press is read on the way down (capture,
    // the DOM still as clicked) and the pick is made on the way up at the document, after React's own
    // handlers; a handler that stops the click keeps it from picking.
    let down: { key: string | null; hit: HTMLElement | null } | null = null;
    const clickDown = (e: MouseEvent) => {
      down = null;
      const t = e.target as HTMLElement | null;
      if (!t || !box.contains(t) || t.closest("[data-dock]") || t.closest('[contenteditable="true"]')) return;
      const hit = t.closest<HTMLElement>("[data-dock-key]");
      down = hit && box.contains(hit) ? { key: hit.getAttribute("data-dock-key"), hit } : { key: null, hit: null };
    };
    const click = () => {
      const d = down;
      down = null;
      if (!d) return;
      if (!d.key) { clear("tap empty space"); return; }
      if (keyRef.current === d.key) { clear("tap it again"); return; }
      const el = d.hit?.isConnected ? d.hit : findEl(d.key);
      if (el) select(d.key, el);
    };
    // Esc lets go of the pick from the surface, from the bar, or from nowhere (focus fell to the body when
    // a tool closed — Deliver lane); never from a field, which owns its Esc. Heard EARLY (document capture):
    // a page overlay that closes on Esc (the health panel) must see it already taken — the first Esc lets
    // go of the pick, the next closes the overlay. (The Dock's own tools take Esc earlier still, at window.)
    const escape = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || !keyRef.current) return;
      const t = e.target as HTMLElement | null;
      if (!t) return;
      // an Esc pressed IN the picked surface is the pick's first, even when an overlay around it already
      // marked it (a dialog told to wait while a pick is inside — measured: question modal, brand logos,
      // stuck: neither the pick nor the dialog let go). Elsewhere a marked Esc belongs to whoever marked it.
      if (e.defaultPrevented && !box.contains(t)) return;
      const nowhere = t === document.body || t === document.documentElement;
      const field = !!t.closest("textarea, select, [contenteditable='true'], [role='textbox'], input:not([type='checkbox']):not([type='radio']):not([type='button']):not([type='submit'])");
      if (!field && (nowhere || box.contains(t))) { e.preventDefault(); clear("Esc"); }
    };
    const keydown = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t) return;
      if (!box.contains(t)) return;
      if (t?.isContentEditable) return;
      // WHO OWNS A KEY INSIDE AN ELEMENT (Know lane, gaps 2 + 6):
      // - text entry (a text input, textarea, select, contenteditable, role=textbox) owns every key;
      // - a button, link or checkbox owns only the keys that activate it — Enter and Space;
      // - Esc (above) and j / k / ↑ / ↓ stay the pick's, so a click that left the focus on a row's own
      //   button still lets Esc go home and j / k walk
      const text = t.closest("textarea, select, [role='textbox'], input:not([type='checkbox']):not([type='radio']):not([type='button']):not([type='submit'])");
      if (text && !text.hasAttribute("data-dock-key")) return;
      const control = t.closest("button, a[href], input, [role='button'], [role='checkbox'], [role='switch']");
      if (control && !control.hasAttribute("data-dock-key") && (e.key === "Enter" || e.key === " ")) return;
      const hit = t?.closest?.<HTMLElement>("[data-dock-key]");
      // j / k and ↓ / ↑ walk the picked item through the surface's elements (fast triage, Q1 A);
      // never from a field, never without a row focused or picked
      const step = e.key === "ArrowDown" || e.key === "j" ? 1 : e.key === "ArrowUp" || e.key === "k" ? -1 : 0;
      if (step && !e.altKey && !e.ctrlKey && !e.metaKey && !/^(INPUT|TEXTAREA|SELECT)$/.test(t?.tagName ?? "")
        && ((hit && box.contains(hit)) || keyRef.current)) {
        const rows = [...box.querySelectorAll<HTMLElement>("[data-dock-key]")].filter((r) => shown(r));
        const at = rows.findIndex((r) => r.getAttribute("data-dock-key") === (keyRef.current ?? hit?.getAttribute("data-dock-key")));
        const next = rows[Math.min(rows.length - 1, Math.max(0, (at < 0 ? (step > 0 ? -1 : rows.length) : at) + step))];
        if (next) {
          e.preventDefault();
          next.focus({ preventScroll: true });
          select(next.getAttribute("data-dock-key")!, next);
        }
        return;
      }
      if (hit && box.contains(hit) && (e.key === "Enter" || e.key === " ")) {
        const k = hit.getAttribute("data-dock-key")!;
        // a LINK that is the element (Files' row): Enter follows it — the browser's own activation —
        // and keeps it picked, as a click does; Space stays the pick's
        if (e.key === "Enter" && hit.matches("a[href]")) { if (keyRef.current !== k) select(k, hit); return; }
        e.preventDefault();
        // a row whose click opens it: Enter opens (the row's own handler) and keeps it picked
        if (e.key === "Enter" && hit.hasAttribute("data-dock-open")) { if (keyRef.current !== k) select(k, hit); return; }
        if (keyRef.current === k) clear(e.key === "Enter" ? "Enter" : "Space");
        else select(k, hit);
      }
    };
    // the person's scroll — of the surface's own scroller, or of any scroller AROUND it (a phone
    // scrolls the whole page as one) — goes home; the hook's own scroll-in never counts
    const scroll = (e: Event) => {
      if (programmatic.current || !keyRef.current) return;
      // only the PERSON's scroll: a wheel, a touch drag, a scroll key or a scrollbar press just before it —
      // never the page scrolling by itself (content shrinking, the scroller clamping, scroll anchoring;
      // Know lane, measured: a saved view's refetch scrolled .ph-main 398→361→398 and dropped the pick)
      if (performance.now() - intent > 600) return;
      const t = e.target === document ? document.documentElement : e.target;
      if (!(t instanceof Element)) return;
      if (t === sc || (t !== box && t.contains(box))) clear("scroll");
    };
    let intent = -Infinity;
    const meant = () => { intent = performance.now(); };
    const meantKey = (e: KeyboardEvent) => {
      if (/^(PageUp|PageDown|Home|End|ArrowUp|ArrowDown| )$/.test(e.key)) meant();
    };
    const meantPress = (e: PointerEvent) => {
      // a press on a scroller's own bar (the target is the scroller, the point beyond its content box)
      const t = e.target as HTMLElement | null;
      if (t && (e.offsetX > t.clientWidth || e.offsetY > t.clientHeight)) meant();
    };
    // right-click / long-press (contextmenu) picks an element without opening it — the way to an item's
    // functions where a click leaves the list (goes to its page)
    const context = (e: MouseEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t || !box.contains(t) || t.closest("[data-dock]") || t.closest('[contenteditable="true"]')) return;
      const hit = t.closest<HTMLElement>("[data-dock-key]");
      if (!hit || !box.contains(hit)) return;
      e.preventDefault();
      const k = hit.getAttribute("data-dock-key")!;
      if (keyRef.current !== k) select(k, hit);
    };
    document.addEventListener("click", clickDown, true);
    document.addEventListener("click", click);
    document.addEventListener("contextmenu", context);
    document.addEventListener("keydown", escape, true);
    document.addEventListener("keydown", keydown);
    document.addEventListener("scroll", scroll, { capture: true, passive: true });
    document.addEventListener("wheel", meant, { capture: true, passive: true });
    document.addEventListener("touchmove", meant, { capture: true, passive: true });
    document.addEventListener("keydown", meantKey, true);
    document.addEventListener("pointerdown", meantPress, true);
    return () => {
      HOOKS_ON.set(box, (HOOKS_ON.get(box) ?? 1) - 1);
      document.removeEventListener("click", clickDown, true);
      document.removeEventListener("click", click);
      document.removeEventListener("contextmenu", context);
      document.removeEventListener("keydown", escape, true);
      document.removeEventListener("keydown", keydown);
      document.removeEventListener("scroll", scroll, { capture: true });
      document.removeEventListener("wheel", meant, { capture: true });
      document.removeEventListener("touchmove", meant, { capture: true });
      document.removeEventListener("keydown", meantKey, true);
      document.removeEventListener("pointerdown", meantPress, true);
    };
  }, [native, liveBox, liveSc, select, clear, findEl]);

  // A PICK MOVES FROM ONE ELEMENT TO THE NEXT, NEVER THROUGH HOME (owner 2026-11-27): while the next
  // one is still brought into view (pending), the one before stays the selection, so the bar goes
  // A → B in one move. Measured before: Notes 1440 home for 369 ms between two rows, 390 for 249 ms.
  const now: DockSelected | null = key && element && ready ? { key, element } : null;
  const last = React.useRef<DockSelected | null>(null);
  if (now) last.current = now;
  else if (!key) last.current = null;
  const held = !now && key && !ready && last.current && last.current.key !== key && last.current.element.isConnected
    ? last.current : null;
  const selected = now ?? held;
  return { selected, select, clear, pending: !!key && !ready };
}
