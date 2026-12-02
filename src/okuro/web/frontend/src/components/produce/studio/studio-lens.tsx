// <!-- AGENT_HEADER
// role: code
// purpose: THE LENS — the one node shell of okuro-studio's canvas (owner,
//   2026-11-20: "A with okuro-ds, start building the Lens node"; hi-fi spec
//   artifact 677b565b, node system 02e3f82e). The medium is the hero: at rest a
//   node shows ONLY its medium; hover whispers its name above it, shows its port
//   dots and, with more than one take, ‹ n / N › to flip them; a click or Enter opens
//   the lens; Esc, its × or a click anywhere outside it closes it. Open, edge scrims darken the medium and the
//   recipe sits on the engine's glass (.ds-blur-background + .ds-elevated-
//   blurred, primary ink only). With no medium yet the recipe IS the node's face.
//   No popups: the node itself is the editing surface — its extra controls open
//   inside it ("More"), scrolling without a native bar (fade masks + a slim
//   thumb, owner rule 2026-11-20).
//   GEOMETRY (studio-lens.css): the box at rest is the medium's own shape,
//   capped at the canvas height; the input rail is a sibling with the same rest
//   geometry, its React Flow handles inside each input — so an input's port
//   sits at the same height open or closed and the wires never move. Size by
//   zoom: M (--field-md) from 80 %, S (--field-sm) from 45 %, a collapsed row
//   below that. Making: shimmer, percent on glass, a progress line; a new take
//   crossfades in. Takes: ‹ › (on hover, and in the open lens) or ←/→ on it.
//   DRAG: a drag on any part of a node moves it, closed or open, every kind —
//   only a real control (CONTROL) or words being edited keep the press.
//   PORTS (owner, 2026-11-21: they could not be grabbed): the engine's icon size on a
//   pin, over the input's thumbnail; while a wire is drawn every port it may land on
//   shows itself (LensWiring); a port that carries nothing yet says why. The
//   interaction contract is gated by a real mouse: tests/web/test_studio_canvas_*_live.py.
//   A TASK TAKES THE NODE (owner rule 5, 2026-11-23): a chooser opened in a node (LensTask)
//   draws in the face's task slot; while it is open only the title row (with × = back) and
//   the task are on the face, the node grows to it up to its room, and Esc, × or a pick
//   ends it — the face returns as it was. The rail is untouched, so ports never move.
//   ICON BUTTONS (owner rule 4): a node's actions are LensIconButton — icon, tooltip, name.
// index: LensApi | useLens | LensWiring | Lens | LensIn | LensOut | ScrollBox | Crossfade | useLensSize | LensTask | LensIconButton
// AGENT_HEADER_END -->
import "./studio-lens.css";
import { createContext, forwardRef, useCallback, useContext, useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { Handle, Position, useNodeId, useStore } from "@xyflow/react";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** What the parts of a lens share: whether it is open, editing its words, or showing More. */
export interface LensApi {
  open: boolean;
  setOpen: (open: boolean) => void;
  editing: boolean;
  setEditing: (on: boolean) => void;
  more: boolean;
  setMore: (on: boolean) => void;
  /** no medium yet: the recipe is the node's face (always shown) */
  empty: boolean;
  /** A TASK TAKES THE NODE (owner rule 5, 2026-11-23): the chooser the user opened in this
   *  node (its LensTask id) — while it is open, only the title row and the task are on the
   *  face, and the node grows to the task up to its room. Null: no task. */
  task: string | null;
  setTask: (task: string | null) => void;
  /** where a LensTask draws itself (a slot in the face, beside the title row) */
  taskSlot: HTMLElement | null;
}

const LensContext = createContext<LensApi | null>(null);

export function useLens(): LensApi {
  const ctx = useContext(LensContext);
  if (!ctx) throw new Error("a lens part outside a lens");
  return ctx;
}

export type LensSize = "m" | "s" | "row";

/** THE ROOM AN OPEN STEP HAS (owner rule, 2026-11-22: "opened means full text; the cap
 *  is the free area, not a fixed height"): the height, in screen px, of the part of the
 *  canvas Studio's chrome leaves free (studio-tab's seenArea, less the bands the opening
 *  keeps clear). Null where no workspace measures it: the canvas's own height is the cap. */
export const LensRoom = createContext<number | null>(null);

/** The node's size, chosen by the canvas zoom (M · S · a collapsed row); the tallest a
 *  node may be at rest (`max`: the canvas's own height in flow units), and the tallest
 *  its open face may be (`room`: the free area's height in flow units — past it a text
 *  ends in whole lines, "…" and Read all, and a step's words scroll in the step). */
export function useLensSize(): { size: LensSize; max: number | null; room: number | null } {
  const zoom = useStore((s) => s.transform[2]);
  const height = useStore((s) => s.height);
  const free = useContext(LensRoom);
  const size: LensSize = zoom >= 0.8 ? "m" : zoom >= 0.45 ? "s" : "row";
  // a step is never taller than the canvas (with room for its whisper above it)
  const max = height > 0 && zoom > 0 ? Math.floor((height / zoom) * 0.86) : null;
  // ...and open, never taller than the free part of it: wholly seen once it is in view
  const room = free && free > 0 && zoom > 0 ? Math.floor(free / zoom) : max;
  return { size, max, room: max && room ? Math.min(max, room) : room };
}

/** The colour of a medium: one category slot per medium, everywhere. */
export function mediaColour(slot: string): string {
  return `var(--${slot})`;
}

/** MORE THAN A TEXT BOX SHOWS (F2, 2026-11-22). Sets `data-more` while its words overflow
 *  it, and `--lens-lines` to the whole lines it holds: in studio-lens.css the fade says
 *  "more" only when there is more (a fade over words that fit reads as cut), and a text
 *  medium at rest shows whole lines ending in "…", never a line cut through its glyphs.
 *  `key`: what changes its words without an input event (a new result); `onMore`: told
 *  whether there is more after each measure (a control shown only then — Read all). */
export function useMore<T extends HTMLElement>(key?: unknown, onMore?: (more: boolean) => void): RefObject<T | null> {
  const ref = useRef<T>(null);
  const tell = useRef(onMore);
  tell.current = onMore;
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const measure = () => {
      // measured WHOLE, in the full frame: the clamp itself shrinks the box it measures
      el.removeAttribute("data-more");
      const text = el instanceof HTMLTextAreaElement ? el.value : el.textContent;
      const more = !!text && el.scrollHeight > el.clientHeight + 1;
      if (more && !(el instanceof HTMLTextAreaElement)) {
        // the whole lines that fit: counted on the laid-out lines themselves (a line height of
        // "normal" has no number to compute with)
        const cs = getComputedStyle(el);
        const r = el.getBoundingClientRect();
        const scale = el.offsetHeight ? r.height / el.offsetHeight : 1;
        const bottom = r.top + (el.clientTop + el.clientHeight - parseFloat(cs.paddingBottom || "0")) * scale;
        const range = document.createRange();
        range.selectNodeContents(el);
        const tops = new Set<number>();
        for (const line of range.getClientRects()) if (line.height > 0 && line.bottom <= bottom + 0.5) tops.add(Math.round(line.top));
        el.style.setProperty("--lens-lines", String(Math.max(1, tops.size)));
      }
      el.toggleAttribute("data-more", more);
      tell.current?.(more);
    };
    measure();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    el.addEventListener("input", measure);
    return () => {
      ro?.disconnect();
      el.removeEventListener("input", measure);
    };
  }, [key]);
  return ref;
}

/** A scrolling region of a node: no native bar — the edge that holds more
 *  fades out, and a slim thumb in the kit's secondary ink shows the position
 *  while scrolling or on hover. FLAT on purpose: the scroller is the region
 *  itself and the thumb its sibling, placed against the scroller's own box
 *  (its parent must be positioned) — every wrapper level is a level jsdom's
 *  computed style pays for steeply (measured 2026-11-20: one ground read at
 *  depth 27 took 19 s). */
export function ScrollBox({ children, className, label, whole }: {
  children: ReactNode; className?: string; label?: string;
  /** WHOLE ROWS: where it holds more than it shows, it ends between two rows — never
   *  through one (a list's "whole lines"); the fade over its end says there is more */
  whole?: boolean;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const thumb = useRef<HTMLElement>(null);
  const timer = useRef<number | null>(null);
  const measure = useCallback((resized?: boolean) => {
    const el = scroller.current;
    const t = thumb.current;
    if (!el || !t) return;
    if (whole && resized) endBetweenRows(el);
    const max = el.scrollHeight - el.clientHeight;
    el.toggleAttribute("data-up", el.scrollTop > 1);
    el.toggleAttribute("data-down", max - el.scrollTop > 1);
    t.toggleAttribute("data-can", max > 1);
    if (max > 1) {
      const h = Math.max(16, (el.clientHeight * el.clientHeight) / el.scrollHeight);
      t.style.height = `${h}px`;
      t.style.top = `${el.offsetTop + ((el.clientHeight - h) * el.scrollTop) / max}px`;
      t.style.left = `${el.offsetLeft + el.offsetWidth}px`;
    }
  }, [whole]);
  useEffect(() => {
    measure(true);
    const el = scroller.current;
    if (!el) return;
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(() => measure(true));
    ro?.observe(el);
    const mo = typeof MutationObserver === "undefined" ? null : new MutationObserver(() => measure(true));
    mo?.observe(el, { childList: true, subtree: true, characterData: true });
    return () => {
      ro?.disconnect();
      mo?.disconnect();
    };
  }, [measure]);
  useEffect(() => () => {
    if (timer.current) window.clearTimeout(timer.current);
  }, []);
  return (
    <>
      <div ref={scroller} className={`lens-scroll nowheel ${className ?? ""}`} aria-label={label} role={label ? "region" : undefined}
        onPointerEnter={() => measure()}
        onScroll={() => {
          measure();
          thumb.current?.setAttribute("data-scrolling", "");
          if (timer.current) window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => thumb.current?.removeAttribute("data-scrolling"), 700);
        }}>
        {children}
      </div>
      <i ref={thumb} className="lens-thumb" aria-hidden="true" />
    </>
  );
}

/** What a WHOLE-ROWS scroller never cuts through: a chip, a slot's head, a reference's row,
 *  a question's words, a field, a note. */
const ROWS = ".lens-chip, .lens-slot-head, .lens-row, .lens-ask > p, .lens-slot-field, .lens-slot-locked, [role=alert], [role=status]";

/** Ends `el` between two rows: its full height is measured first (its own max-height
 *  dropped), then lowered to the top of the first row its edge would cut. In local px
 *  (a node is drawn under the canvas's zoom). */
function endBetweenRows(el: HTMLElement): void {
  el.style.maxHeight = "";
  if (el.scrollHeight <= el.clientHeight + 1) return;
  const r = el.getBoundingClientRect();
  const scale = el.offsetHeight ? r.height / el.offsetHeight : 1;
  const top = r.top + el.clientTop * scale;
  let edge = top + el.clientHeight * scale;
  for (let i = 0; i < 8; i += 1) {
    let cut = Infinity;
    for (const k of el.querySelectorAll<HTMLElement>(ROWS)) {
      const q = k.getBoundingClientRect();
      if (q.height > 0 && q.top < edge - 0.5 && q.bottom > edge + 0.5) cut = Math.min(cut, q.top);
    }
    if (cut === Infinity || cut <= top) break;
    edge = cut;
  }
  const h = Math.floor((edge - top) / scale);
  if (h < el.clientHeight) el.style.maxHeight = `${Math.max(0, h)}px`;
}

/** One layer of a crossfade: what to draw for a key, and whether it is the one shown. */
export interface Layer {
  key: string;
  node: ReactNode;
}

/** The medium's takes, crossfading: the one shown fades in, the one before it
 *  fades out (and leaves after the kit's --motion-2). `dir` slides it in from
 *  the side the takes moved to. */
export function Crossfade({ layer, dir = 0 }: { layer: Layer | null; dir?: number }) {
  const [layers, setLayers] = useState<{ l: Layer; on: boolean }[]>(() => (layer ? [{ l: layer, on: true }] : []));
  const key = layer?.key ?? null;
  const latest = useRef(layer);
  latest.current = layer;
  useEffect(() => {
    const now = latest.current;
    setLayers((cur) => {
      if (!now) return cur.map((x) => ({ ...x, on: false }));
      if (cur.some((x) => x.l.key === now.key && x.on)) return cur.map((x) => (x.l.key === now.key ? { l: now, on: true } : x));
      return [...cur.filter((x) => x.l.key !== now.key).map((x) => ({ ...x, on: false })), { l: now, on: true }];
    });
    const t = window.setTimeout(() => setLayers((cur) => cur.filter((x) => x.on)), 700);
    return () => window.clearTimeout(t);
  }, [key]);
  // the shown layer re-renders with its newest node (a query that answered)
  useEffect(() => {
    if (!layer) return;
    setLayers((cur) => cur.map((x) => (x.l.key === layer.key ? { l: layer, on: x.on } : x)));
  }, [layer]);
  return (
    <>
      {layers.map(({ l, on }) => (
        <div key={l.key} className="lens-take" data-on={on ? "" : undefined}
          data-from={on || !dir ? undefined : dir > 0 ? "right" : "left"}>
          {l.node}
        </div>
      ))}
    </>
  );
}

/** The ports a wire being drawn can land on, as `node|handle` (studio-tab decides
 *  them with the canvas's own wire rule) — null while no wire is drawn. A port in
 *  it shows itself wherever it is, open or at rest, hovered or not. */
export const LensWiring = createContext<ReadonlySet<string> | null>(null);

/** Is this port of this node one the wire being drawn can land on? */
function useLit(handle: string): boolean {
  const node = useNodeId();
  const lit = useContext(LensWiring);
  return !!node && !!lit?.has(`${node}|${handle}`);
}

/** A port: the React Flow handle on its PIN. The pin carries the engine's size
 *  class (.ds-icon-size-smaller) and the handle fills it — a handle that sizes
 *  itself loses to React Flow's own 6 px or, with `width: auto`, to nothing
 *  (measured live 2026-11-21: every port 4 x 4 px, so no two nodes could be
 *  wired). The pin sits ABOVE the input's thumbnail, so the pointer at the
 *  port's centre is the port. */
export function Port({ type, id, connectable, label, colour, why, chip }: {
  type: "source" | "target"; id: string; connectable: boolean; label: string; colour: string;
  /** what to know before wiring from here — why no wire can be drawn yet, or where a
   *  wire from it goes: said on the port's hover and while one is dragged from it
   *  (a drop that makes no wire is said again on the canvas — studio-tab) */
  why?: string | null;
  /** a Thing's chip (studio-thing): the port sits INSIDE its row's right end, always
   *  shown — a scrolling sheet clips anything past its edge (live 2026-11-21: the
   *  whole-Thing handle sat 18 px outside it, unseen and ungrabbable) */
  chip?: boolean;
}) {
  const lit = useLit(id);
  return (
    <span className={`lens-pin ds-icon-size-smaller${type === "source" ? " lens-out" : ""}${chip ? " lens-chip-port" : ""}`}
      data-out={type === "source" ? "" : undefined}>
      <Handle type={type} position={type === "source" ? Position.Right : Position.Left} id={id} isConnectable={connectable || !!why}
        aria-label={why && !chip ? `${label} — ${why}` : label /* a chip's name already says where it goes */} data-ok={lit ? "" : undefined} data-why={why ? "" : undefined}
        className="lens-port" style={{ color: colour }} />
      {why && <span className="lens-why lens-pill lens-glass lens-ink ds-blur-background ds-elevated-blurred type-label" aria-hidden="true">{capitalised(why)}</span>}
    </span>
  );
}

const capitalised = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** One input on the rail: its thumbnail ringed in its medium's colour, its
 *  role on hover, and its React Flow port at the node's left edge. */
export function LensIn({ port, colour, big, missing, tag, label, thumb, connectable = true }: {
  /** the React Flow handle id */
  port: string;
  colour: string;
  /** wired or needed: a full thumbnail; an optional port with nothing yet is a dot */
  big: boolean;
  missing?: boolean;
  /** its role, on hover (on glass) */
  tag: string;
  /** the port's accessible name */
  label: string;
  thumb?: ReactNode;
  connectable?: boolean;
}) {
  const lit = useLit(port);
  return (
    <div className={`lens-in ${big ? "ds-container-size" : "ds-icon-size-smaller"}`} data-big={big ? "" : undefined}
      data-missing={missing ? "" : undefined} data-port={port} data-ok={lit ? "" : undefined} style={{ ["--lens-c" as string]: colour }}>
      <Port type="target" id={port} connectable={connectable} label={label} colour={colour} />
      {/* THE WHOLE INPUT TAKES THE WIRE — its thumbnail and its row, not only the pin
          (owner, 2026-11-21: "the big thumbnail is the natural target"). A second handle
          of the SAME id that only ENDS a connection: React Flow gives it the pointer only
          while a wire is drawn (.connectionindicator), so at rest it never covers the
          medium, and the pin stays first in the DOM, so wires still attach at the pin. */}
      <Handle type="target" position={Position.Left} id={port} isConnectable={connectable} isConnectableStart={false}
        className="lens-drop" aria-hidden="true" />
      {big && <span className="lens-in-thumb" aria-hidden="true">{thumb}</span>}
      {big && <span className="lens-tag lens-pill lens-glass lens-ink ds-blur-background ds-elevated-blurred type-label" aria-hidden="true">{tag}</span>}
    </div>
  );
}

/** The node's output port: right edge, middle of the medium at rest. `why`: it carries
 *  nothing yet — the port still answers the pointer, and says why. */
export function LensOut({ colour, label, connectable, why }: { colour: string; label: string; connectable: boolean; why?: string | null }) {
  return <Port type="source" id="out" connectable={connectable} label={label} colour={colour} why={why} />;
}

export interface LensProps {
  /** the node's accessible name ("Draw node") */
  label: string;
  /** the step's name, whispered on hover */
  name: string;
  /** what the medium is: picture · clip · sound · words · 3d · mask · depth (null: nothing yet) */
  medium: string | null;
  /** the medium itself (null: nothing yet — the recipe is the node's face) */
  hero: ReactNode;
  /** a placeholder icon while there is no medium */
  placeholder?: ReactNode;
  /** width / height of the medium at rest */
  ratio: number;
  /** the step's state word (needs · ready · not-live · waiting · running · failed · stale · done …) */
  state: string;
  /** a state that needs you, at rest: one dot */
  att?: "warn" | "error" | null;
  /** making: its percent (null = not said), the words for the glass, still loading the model */
  making?: { pct: number | null; text: string; loading?: boolean } | null;
  /** the takes control shown on hover at rest (‹ n / N ›) — a DRAG never flips takes:
   *  dragging a node's body always moves the node (owner, 2026-11-22) */
  takes?: ReactNode;
  /** takes: ←/→ on the focused node flip them */
  onFlip?: ((dir: 1 | -1) => void) | null;
  /** ⌘↵ / Ctrl+Enter: Make */
  onMake?: (() => void) | null;
  /** the input rail (LensIn items) — empty for nodes that take nothing */
  rail?: ReactNode;
  /** the output port (LensOut) */
  out?: ReactNode;
  /** the face: the open lens (or the recipe while there is no medium) */
  face: ReactNode;
  /** the collapsed row's words (far zoom) */
  rowText?: string;
  /** a typed medium (a Words node, a typed Thing): a click puts the caret in its words
   *  (editing); at rest a drag on them moves the node like any other */
  live?: boolean;
}

/** Interactive things inside a node: a click on one never opens or closes the lens, and a
 *  press on one never moves the node (the one exception to "a drag on a node moves it"). */
const CONTROL = "button, a, input, textarea, select, label, [role=button], [role=menu], [role=menuitem], [role=option], [role=listbox], [role=slider], [contenteditable=true], .react-flow__handle";

/** A field of words: it keeps the press only while it is being edited (focused). */
const WORDS = "textarea, input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit]):not([type=range]), [contenteditable=true]";

/** A scrolling region that holds more than it shows: a touch on it scrolls, never drags. */
const SCROLLS = ".lens-scroll[data-up], .lens-scroll[data-down]";

/** What a node opens over the page: a click in it is a click in the node. */
const LAYER = "[role=dialog], [role=alertdialog], [role=menu], [role=listbox], [data-radix-popper-content-wrapper]";

/** How far a press may travel and still be a click (a pan or a drag moves further). */
const CLICK_SLOP = 4;

/** The Lens: the node's root. Its parts read its state through useLens(). */
export function Lens(p: LensProps) {
  const { size, max, room } = useLensSize();
  const [open, setOpenState] = useState(false);
  const [editing, setEditing] = useState(false);
  const [more, setMore] = useState(false);
  const [task, setTask] = useState<string | null>(null);
  const [taskSlot, setTaskSlot] = useState<HTMLDivElement | null>(null);
  const root = useRef<HTMLDivElement>(null);
  const lensId = useId();
  // CO-PRESENCE: a step is one target; the controls on it are its members
  const { ref: coLensRef } = useCopresenceTarget("ui:studio.lens", "A step");
  const empty = !p.hero;
  const running = p.state === "running" || p.state === "waiting";
  const setOpen = useCallback((on: boolean) => {
    setOpenState(on);
    if (!on) {
      setEditing(false);
      setMore(false);
      setTask(null);
    } else {
      // one lens open at a time on a canvas
      root.current?.closest(".react-flow")?.dispatchEvent(new CustomEvent("lens:open", { detail: lensId }));
    }
  }, [lensId]);
  useEffect(() => {
    const flow = root.current?.closest(".react-flow");
    if (!flow) return;
    const other = (e: Event) => {
      if ((e as CustomEvent).detail !== lensId) {
        setOpenState(false);
        setEditing(false);
        setMore(false);
        setTask(null);
      }
    };
    flow.addEventListener("lens:open", other);
    return () => flow.removeEventListener("lens:open", other);
  }, [lensId]);
  // AN OPEN LENS CLOSES ON A CLICK OUTSIDE IT — the empty canvas, another node, anything else
  // on the page (live 2026-11-21: only Esc or another lens opening closed it). A CLICK: a pan
  // of the canvas or a wire drawn into this node also starts outside it, and those move.
  // What a node opens over the page (a dialog, a menu) counts as inside it.
  const shut = open || editing || more || !!task;
  useEffect(() => {
    if (!shut) return;
    let down: { x: number; y: number } | null = null;
    const outside = (t: EventTarget | null) => t instanceof Node && !root.current?.contains(t)
      && !(t instanceof Element && t.closest(LAYER));
    const press = (e: PointerEvent) => {
      down = e.button === 0 && outside(e.target) ? { x: e.clientX, y: e.clientY } : null;
    };
    const release = (e: PointerEvent) => {
      const d = down;
      down = null;
      if (d && outside(e.target) && Math.hypot(e.clientX - d.x, e.clientY - d.y) <= CLICK_SLOP) setOpen(false);
    };
    document.addEventListener("pointerdown", press, true);
    document.addEventListener("pointerup", release, true);
    return () => {
      document.removeEventListener("pointerdown", press, true);
      document.removeEventListener("pointerup", release, true);
    };
  }, [shut, setOpen]);
  // a task's trigger steps aside when the task opens, and the focus with it: Esc on the page
  // (nothing focused) still ends the task
  useEffect(() => {
    if (!task) return undefined;
    const esc = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || (document.activeElement && document.activeElement !== document.body)) return;
      setTask(null);
      root.current?.focus();
    };
    document.addEventListener("keydown", esc);
    return () => document.removeEventListener("keydown", esc);
  }, [task]);
  const api: LensApi = { open: open && !empty, setOpen, editing, setEditing, more, setMore, empty, task, setTask, taskSlot };
  const shownOpen = api.open && !running;
  return (
    <LensContext.Provider value={api}>
      <div ref={(el) => {
        root.current = el;
        return coLensRef(el);
      }} data-okuro-members="button" className="lens" role="group" aria-label={p.label} tabIndex={0}
        aria-roledescription="step"
        data-size={size} data-state={p.state} data-medium={p.medium ?? undefined}
        data-open={shownOpen ? "" : undefined} data-empty={empty && !running ? "" : undefined}
        data-editing={editing ? "" : undefined} data-more={more ? "" : undefined} data-task={task ? "" : undefined}
        data-running={running ? "" : undefined} data-loading={p.making?.loading ? "" : undefined}
        data-att={p.att ?? undefined} data-live={p.live ? "" : undefined}
        style={{
          // never taller than the canvas: a tall medium makes the node NARROWER, never cropped
          // or letterboxed — the frame keeps the medium's own shape at every size
          ...(max && size !== "row" ? { maxWidth: Math.floor(max * p.ratio) } : {}),
          ...(p.making?.pct != null ? { ["--lens-p" as string]: `${Math.max(0, Math.min(100, p.making.pct))}%` } : {}),
        }}

        // A DRAG ON A NODE MOVES IT — closed or open, every kind (owner, 2026-11-22: "a lot of
        // nodes aren't draggable"; the Lens had given the drag to takes, scrubbing, words and
        // its whole face). The one exception: a press on a real control, or in words being
        // edited. React Flow skips a drag that starts inside `.nodrag`, so whether the pressed
        // element keeps the press is decided the moment it is pressed (capture: before React
        // Flow's own listener on the node). Words NOT being edited are body: a press puts the
        // caret there, a drag from it moves the node. A touch on a region that scrolls scrolls.
        onPointerDownCapture={(e) => {
          const t = e.target as HTMLElement;
          const control = t.closest(CONTROL);
          if (control) control.classList.toggle("nodrag", !control.matches(WORDS) || control === document.activeElement);
          const scroller = t.closest<HTMLElement>(".lens-scroll");
          if (scroller) scroller.classList.toggle("nodrag", e.pointerType !== "mouse" && !!t.closest(SCROLLS));
        }}
        onFocus={(e) => {
          if (p.live && (e.target as HTMLElement).matches(".lens-box textarea")) setEditing(true);
        }}
        onBlur={(e) => {
          if (p.live && (e.target as HTMLElement).matches(".lens-box textarea")) setEditing(false);
        }}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === "Enter") {
            e.preventDefault();
            e.stopPropagation();
            p.onMake?.();
            return;
          }
          // Esc ends a task first — the node stays open, its face as it was
          if (e.key === "Escape" && task) {
            e.stopPropagation();
            setTask(null);
            root.current?.focus();
            return;
          }
          if (e.key === "Escape" && (open || editing || more)) {
            e.stopPropagation();
            setOpen(false);
            root.current?.focus();
            return;
          }
          if (e.target !== root.current) return;
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            e.stopPropagation();
            if (!empty) setOpen(!open);
          } else if ((e.key === "ArrowRight" || e.key === "ArrowLeft") && p.onFlip) {
            // never React Flow's "move the selected node by 5 px"
            e.preventDefault();
            e.stopPropagation();
            p.onFlip(e.key === "ArrowRight" ? 1 : -1);
          }
        }}>
        <div className="lens-whisper type-label" aria-hidden="true">{p.name}</div>
        <div className="lens-box"
          onPointerMove={(e) => {
            // a mask or a depth map: a split line follows the pointer (a look, never a drag)
            if (!shownOpen && p.medium && (p.medium === "mask" || p.medium === "depth")) {
              const r = e.currentTarget.getBoundingClientRect();
              if (r.width) e.currentTarget.style.setProperty("--lens-px", `${Math.max(0, Math.min(100, (100 * (e.clientX - r.left)) / r.width))}%`);
            }
          }}
          onClick={(e) => {
            const t = e.target as HTMLElement;
            if (t.closest(CONTROL)) return;
            if (p.live && !open) {
              // typed words: a click puts the caret in them (at rest a drag moves the node)
              const words = e.currentTarget.querySelector<HTMLTextAreaElement>("textarea");
              if (words) {
                words.focus();
                words.setSelectionRange(words.value.length, words.value.length);
              }
              return;
            }
            if (empty || running) return;
            setOpen(!open);
          }}>
          <div className="lens-medium">{p.hero}</div>
          {empty && p.placeholder && <span className="lens-placeholder" aria-hidden="true">{p.placeholder}</span>}
          <span className="lens-scrim" aria-hidden="true" />
          {p.takes && <span className="lens-hint">{p.takes}</span>}
          <span className="lens-veil" aria-hidden="true" />
          {p.making && (
            <span className="lens-pct lens-glass lens-ink ds-blur-background ds-elevated-blurred" aria-hidden="true">
              <b className={p.making.pct != null && !p.making.loading ? "type-display" : "type-lead"}>
                {p.making.pct != null && !p.making.loading ? `${Math.round(p.making.pct)}%` : p.making.text}
              </b>
              {p.making.pct != null && !p.making.loading && <small className="type-label">{p.making.text}</small>}
            </span>
          )}
          <i className="lens-bar" aria-hidden="true" />
          <div className="lens-rowview type-small" aria-hidden="true"><span>{p.rowText ?? p.name}</span></div>
        </div>
        <div className="lens-face" inert={!shownOpen && !(empty && !running)}
          style={room ? { maxHeight: room, ["--lens-room" as string]: `${room}px` } : undefined}
          onClick={(e) => {
            // the open face's bare area (the medium between the glass) closes the lens
            const t = e.target as HTMLElement;
            if (shownOpen && !t.closest(CONTROL) && !t.closest(".lens-glass, .lens-words, .lens-sheet, .lens-src")) setOpen(false);
          }}>
          {p.face}
          <div ref={setTaskSlot} className="lens-task-slot" />
        </div>
        <div className="lens-rail" style={size === "row" ? undefined : { aspectRatio: String(p.ratio) }}>
          {p.rail}
          {p.out}
        </div>
      </div>
    </LensContext.Provider>
  );
}

/** The glass every text over a medium sits on: the engine's blur background, primary ink only. */
export const LENS_GLASS = "lens-glass lens-ink ds-blur-background ds-elevated-blurred";

/** A TASK TAKES THE NODE (owner rule 5, 2026-11-23: "if i want to chose an image on a node,
 *  everything that has nothing to do with chosing an image, needs to give space away"). A
 *  node declares its chooser once; while `lens.task === id` it is drawn in the face's task
 *  slot, scrolling without a native bar, and everything else on the face but the title row
 *  steps aside (studio-lens.css [data-task]). The node opens it with `lens.setTask(id)`;
 *  Esc, the title row's × or a pick (`lens.setTask(null)`) ends it. */
export function LensTask({ id, label, fill, children }: {
  id: string; label: string;
  /** the task takes the node's whole room (a chooser whose own list scrolls and pages: Made) */
  fill?: boolean;
  children: ReactNode;
}) {
  const lens = useLens();
  const on = lens.task === id && !!lens.taskSlot;
  // the trigger stepped aside: the focus goes into the task (Esc there ends it)
  useEffect(() => {
    if (!on) return;
    const el = lens.taskSlot?.querySelector<HTMLElement>(".lens-task");
    if (!el) return;
    el.tabIndex = -1;
    el.focus({ preventScroll: true });
  }, [on, lens.taskSlot]);
  if (!on) return null;
  return createPortal(
    <ScrollBox label={label} className={`lens-task${fill ? " lens-task-fill" : ""} lens-sheet ${LENS_GLASS} type-small`}>{children}</ScrollBox>,
    lens.taskSlot!,
  );
}

/** A NODE'S ACTION IS AN ICON (owner rule 4, 2026-11-23: "text buttons are overkill"): the
 *  engine's icon on glass, its full words as its name and its tooltip. */
export const LensIconButton = forwardRef<HTMLButtonElement, {
  label: string; children: ReactNode; onClick?: () => void; disabled?: boolean;
  pressed?: boolean; expanded?: boolean; type?: "button" | "submit"; role?: string;
  describedBy?: string;
}>(function LensIconButton({ label, children, onClick, disabled, pressed, expanded, type = "button", role, describedBy }, coRef) {
  // a pass-through: the co-presence ref a call site hands in lands on the button. The
  // ui-controls gate counts every <LensIconButton> where it is used (co-gate/controls.ts).
  return (
    <button ref={coRef} type={type} role={role} className={`lens-icon-btn ${LENS_GLASS}`} aria-label={label} title={label}
      aria-pressed={pressed} aria-expanded={expanded} aria-describedby={describedBy} disabled={disabled} onClick={onClick}>
      {children}
    </button>
  );
});
