// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Studio — okuro-studio's node flow (owner, 2026-10-31):
//   words -> a picture -> a clip from that picture -> …, drawn as nodes. The
//   node palette is every live Module GET /api/make lists (its typed ports and
//   what it makes), so a Module onboarding adds is a node here. A wire carries
//   one medium; a port takes one wire. "Make" on a node runs it and every
//   Module upstream that has nothing yet; "Make all" runs the whole flow — one
//   Make request per node through the same POST /api/make the Make box uses
//   (B1's in-page runner), so an extension's isolation applied to every
//   step — until S1-e: the server runs the flow now (a `studio_flow` job,
//   studio-run), so closing the tab never stops a run and a reopened flow
//   shows its run live; the verbs are Step, Run to here and Run all (no key starts one),
//   each with the server's estimate, and each node shows its state and its
//   takes. A run is made from the SAVED flow, so a verb saves the canvas
//   first and does not run while a save waits for the user's choice.
//   The flows live on the server (S1-c, /api/make/flows), per isolation
//   scope, so a flow drawn under an isolation never shows outside it: the bar
//   above the canvas lists them (open, new, rename, delete, clear canvas) and
//   every change is saved by version (lib/studio-flow-saver). When another tab
//   or window saved first, the user's changes stay on the canvas and the page
//   asks: "Load the saved version" or "Save mine over it"; when the canvas
//   became empty without Clear canvas: "Restore the saved flow" or "Keep it
//   empty" — never a silent adopt, never a silent overwrite. Another
//   isolation or a flow gone: said plainly. EVERY way out of a flow — the
//   picker, New flow, any in-app navigation (a PRODUCE section switch
//   included) — goes through ONE leave() gate: changes not saved make it ask
//   (Save mine over it · Discard my changes · Stay here); closing or reloading
//   the tab gets the browser's own warning. A saver that stopped locks the
//   canvas ("Not saved — retry") and tries to open the flow again by itself.
//   The flow Studio
//   B1 kept in this browser for the CURRENT scope is moved to the server once
//   (the browser copy stays). The canvas is the
//   leaf's height and opens at 100 % on the node that ran last (else the
//   first Module) — never fitted below 100 %, where node text fell to 6–8 px
//   (design 092fe06a W9); the fit button still shows the whole flow.
//   Goal-first (package A, 2026-11-18): an EMPTY canvas — the first visit, a
//   New flow (stored empty at once), a cleared flow — shows "What do you want
//   to make?" (studio-goals): a card's chain goes onto the canvas and is saved
//   like any other change (a draft is stored by it). The canvas text says it
//   plainly: "Add a step…" lists each Module as a sentence (studio-goals
//   moduleWords) with its readiness words when it is not ready.
//   S3d: a Thing's chip (or the whole Thing) given to a Module is a ROLE EDGE
//   into that Maker's "roles" handle — dashed until its role is answered. A
//   Maker's compile (studio-maker) is reported here: a run pins each Maker's
//   model (the plan's final engine) before it saves, and a Maker that cannot
//   run disables every verb that would run it, with its reason. A change of
//   what a Maker is given (its roles, words, Quick / Best, the Thing it
//   reads) drops its model's-words ticket (`preview`).
//   Inside an isolation the bar also lists normal okuro's flows ("from
//   normal"): one opens READ-ONLY — drawn, never saved or run (no saver) —
//   with ONE action, "Copy into this mode" (POST /api/make/flows/{id}/copy:
//   a new flow of the scope, opened). The page opens the scope's own flow
//   (none: a new draft, as before); normal okuro's wait in the picker.
//   A FILM'S flow (Film plan A2: made by the film's planner from its Shots)
//   opens behind the same read-only shield: "This flow is made from the film
//   … — change it in Shots", with ONE action, Open in Shots (the Shots panel
//   on that film). The server refuses every other write of it (film_owned);
//   the page never opens it on its own (it waits in the picker).
//   WORKSPACE (option A, slice S1, 2026-11-21): Studio fills the shell's
//   content pane beside the side panel (studio-desk StudioWorkspace) — ONE top
//   line (Library, the flow's band — picker, save line, Run all — Full screen
//   and Shots; two rows under 720 px), the canvas full bleed under it,
//   the guide over it (Next, the
//   run, Waiting, notices), the floating toolbar (add, Step, Run to here), the
//   Library left (Items · Steps · Cast, the flow's tools) and the Inspector
//   right (Shots). A NEW STEP lands on a free spot inside the part of the
//   canvas you can see (lib/studio-place), never on another step. The canvas
//   OPENS at 100 % on the last-run step (design W9: node text stays readable),
//   centred in the FREE part of the canvas — never under the glass floating
//   over it; FIT VIEW frames every step there (padding from the measured
//   chrome; tests/web/test_studio_workspace_live.py).
//   LIBRARY (slice S4, 2026-11-22): Items is the whole of Made (studio-library over
//   lib/made-library, the one Made source); a tile dragged onto the bare canvas is an
//   INPUT node holding it, at the drop point inside the free area; onto a step's slot
//   (its pin, thumbnail or row) or body, the slots that take it light up while it is
//   dragged (DropLanding: the same LensWiring a wire uses, the wire rule decides) and
//   it becomes an input beside the step, wired in. Steps is a catalogue by output; a
//   step dragged onto the canvas lands at the drop point, a click at the free spot.
//   Gate: tests/web/test_studio_interactions_live.py k–m, test_studio_library_live.py.
// index: StudioTab | openingFocus | openingViewport | fitAllView
// AGENT_HEADER_END -->
import "@xyflow/react/dist/style.css";
import "@/components/graph/graph.css";
import { useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { UNSAFE_NavigationContext } from "react-router";
import {
  ReactFlowProvider, applyEdgeChanges, applyNodeChanges, useNodesInitialized, useOnViewportChange, useReactFlow, useStoreApi,
  type Connection, type Edge, type EdgeChange, type FitViewOptions, type Node, type NodeChange,
} from "@xyflow/react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, ImagePlus, Plus, Type } from "lucide-react";
import { FlowCanvas } from "@/components/graph/canvas";
import { Button } from "@/components/ui/button";
import { makeApi, type MadeItem } from "@/lib/make-api";
import {
  CHIP_WORDS, EMPTY_INPUT_WORDS, LINE_SLOT, MEDIA_SLOT, MEDIA_WORD, UNKNOWN_ITEM_WORDS, WHOLE, chipWire, inputAsset, isHandleEdge,
  nodeId, outputOf, paletteOf, portsOf, roleWire, rolesOf, slotLocks, slotWire, upstreamModules, wire, wireProblem, wires, withRole,
  wordsPort,
  type FlowEdge, type PaletteEntry, type RoleEdge, type StudioDoc, type StudioNode,
} from "@/lib/studio-graph";
import { goalDoc, moduleWords, type GoalCard } from "@/lib/studio-goals";
import {
  isOpen, nextStep, nodeShow, runRefusal, studioRunsApi, waitingSteps, type NodeView, type Targets,
} from "@/lib/studio-runs-api";
import {
  filmOf, flowDoc, refusalOf, scopeMark, scopedRead, studioFlowsApi,
  type FilmMark, type FlowRefusal, type FlowSummary, type StoredFlow,
} from "@/lib/studio-flows-api";
import {
  CONFLICT_WORDS, EMPTY_WORDS, FlowSaver, importBrowserFlow, refusalWords, type OpenedFlow, type SaveState,
} from "@/lib/studio-flow-saver";
import { useExtensionsUi } from "../extensions";
import { MadeDragGhost, useMadeDrag, useMadeDragging, useMadeDrops } from "../made-drag";
import { ACCEPT, isAcceptable, uploadInput } from "../make-input";
import { StudioContext, type MakerReport, type StudioActions } from "./studio-context";
import { ROLES } from "./studio-maker";
import { LeaveDialog, StudioFlowPicker, StudioFlowTools } from "./studio-flow-bar";
import { StudioNodeView } from "./studio-nodes";
import { LensRoom, LensWiring } from "./studio-lens";
import { NODE_KEY, RunAll, RunBar, RunLine, useNodeViews, useStudioRun } from "./studio-run";
import { THING_DROP } from "./studio-thing";
import { MadeLibrary, StepCatalogue, type LibraryPick } from "./studio-library";
import { CastStrip } from "./studio-cast";
import { ShotsPanel, ShotsToggle, openShots, useShotsPanel } from "./studio-shots";
import { EdgeHints, FullScreenToggle, useFullScreenExit, GLASS, StudioLibrary, StudioWorkspace } from "./studio-desk";
import { NextLine, WaitingChip, useFilmRuns } from "./studio-guide";
import { castApi, castKey } from "@/lib/studio-cast-api";
import { filmsApi, filmsKey } from "@/lib/studio-films-api";
import { nextLine, type NextWaiting } from "@/lib/studio-next";
import { GoalPicker } from "./studio-goals";
import { ReaderWarmProvider } from "./studio-reader-warm";
import { isReading, readingQuery, refOf, whyNot } from "@/lib/studio-reader-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { beside, freeSpot, type Box } from "@/lib/studio-place";
import { bringIn, edgeCounts, openingFrame, type Rect, type Side, type Step } from "@/lib/studio-frame";

const NODE_TYPES = { studio: StudioNodeView };
const EDGE_TYPES = {};

/** The step the canvas opens on (design W9): the Module node that ran last, else the
 *  first Module, else the first node. */
export function openingFocus(doc: StudioDoc): string | undefined {
  const modules = doc.nodes.filter((n) => n.kind === "module");
  return ([...modules].reverse().find((n) => n.result) ?? modules[0] ?? doc.nodes[0])?.id;
}

/** WHERE THE CANVAS OPENS: at 100 % — never fitted smaller, node text stays readable
 *  (design W9) — with the step (`node`, flow coordinates, its measured size) in the
 *  middle of the FREE part of the canvas (`free`, px from the canvas's top left).
 *  Where the free part is smaller than the step (a leaf column beside the side panel
 *  and the chat), the step's START sits at the free part's start on that axis: its
 *  title and its left edge are read, and the rest runs on under the chrome, as a
 *  page runs on below the fold. */
export function openingViewport(
  node: Box,
  free: { left: number; top: number; right: number; bottom: number },
): { x: number; y: number; zoom: number } {
  const at = (start: number, size: number, lo: number, hi: number) =>
    (size <= hi - lo ? lo + (hi - lo - size) / 2 : lo) - start;
  return { x: at(node.x, node.w, free.left, free.right), y: at(node.y, node.h, free.top, free.bottom), zoom: 1 };
}

/** What the fit button does: EVERY step inside the free part of the canvas, never
 *  above 100 % — smaller is the Lens's to draw (size S from 45 %, rows below). */
export function fitAllView(padding: FitViewOptions["padding"] = 0.12): FitViewOptions {
  return { padding, maxZoom: 1 };
}

/** One floating box taken out of a free rectangle: of the four rectangles beside it
 *  (above, below, left, right) the largest one stays. */
function without(a: { l: number; t: number; r: number; b: number }, box: DOMRect) {
  if (!box.width || !box.height || box.right <= a.l || box.left >= a.r || box.bottom <= a.t || box.top >= a.b) return a;
  const sides = [
    { ...a, b: Math.min(a.b, box.top) },
    { ...a, t: Math.max(a.t, box.bottom) },
    { ...a, r: Math.min(a.r, box.left) },
    { ...a, l: Math.max(a.l, box.right) },
  ];
  const size = (x: typeof a) => Math.max(0, x.r - x.l) * Math.max(0, x.b - x.t);
  return sides.reduce((best, x) => (size(x) > size(best) ? x : best));
}

function toNode(n: StudioNode, cur?: Node): Node {
  return {
    ...(cur ?? {}),
    id: n.id,
    type: "studio",
    position: cur?.dragging ? cur.position : { x: n.x, y: n.y },
    data: {},
  } as Node;
}

/** The Thing's handle a role edge leaves from: the whole Thing, a focused
 *  answer (while the Thing still shows that focus), or a chip. */
function sourceHandleOf(doc: StudioDoc, e: RoleEdge): string {
  const h = e.from.handle ?? null;
  if (h === null) return WHOLE;
  const thing = doc.nodes.find((n) => n.id === e.from.node);
  const focused = !!e.focus?.text && thing?.focus === e.focus.text && h !== "description" && !h.startsWith("lens:");
  return `${focused ? "f" : "h"}:${h}`;
}

function toEdge(doc: StudioDoc, palette: readonly PaletteEntry[], e: FlowEdge, cur?: Edge): Edge {
  if (isHandleEdge(e)) {
    // a role edge into a Maker: dashed until its role is answered
    return {
      ...(cur ?? {}),
      id: e.id, source: e.from.node, target: e.to.node, sourceHandle: sourceHandleOf(doc, e), targetHandle: ROLES,
      style: { stroke: `var(--${LINE_SLOT})`, strokeWidth: 2, ...(e.use_as ? {} : { strokeDasharray: "6 4" }) },
    };
  }
  const from = doc.nodes.find((n) => n.id === e.from);
  const media = from ? outputOf(palette, from) : null;
  return {
    ...(cur ?? {}),
    id: e.id, source: e.from, target: e.to, sourceHandle: "out", targetHandle: e.port,
    style: { stroke: `var(--${MEDIA_SLOT[media ?? ""] ?? LINE_SLOT})`, strokeWidth: 2 },
  };
}

/** A wire into a step that is making flows (studio-lens.css .lens-flow); the rest as they are. */
function flowing(edges: Edge[], shows: Readonly<Record<string, { kind: string } | null>>): Edge[] {
  if (!Object.values(shows).some((s) => s?.kind === "running")) return edges;
  return edges.map((e) => (shows[e.target]?.kind === "running" ? { ...e, className: "lens-flow", animated: false } : e));
}

/** A node nothing was made for yet (a draft's nodes: the server has none). */
const UNMADE = (node: string): NodeView => ({ node, chosen: null, locked: false, stale: false, stale_why: null, takes: [] });

type Runner = ReturnType<typeof useStudioRun>;

/** A source handle a role edge leaves from (a chip, a focused answer, a whole Thing). */
const isRoleSource = (h: string | null | undefined) => !!h && (h === WHOLE || h.startsWith("h:") || h.startsWith("f:"));

/** What a remove took off the canvas: the nodes and every wire they had. */
interface Removed {
  nodes: StudioNode[];
  edges: FlowEdge[];
}

/** How long a remove can be undone. */
const UNDO_MS = 20_000;

/** The flow with what a remove took put back: its nodes, and each of its wires whose two
 *  ends are there and whose port nothing else took meanwhile (a port takes one wire). */
function restore(d: StudioDoc, r: Removed): StudioDoc {
  const nodes = [...d.nodes, ...r.nodes.filter((n) => !d.nodes.some((x) => x.id === n.id))];
  const here = (id: string) => nodes.some((n) => n.id === id);
  const back = r.edges.filter((e) => !d.edges.some((x) => x.id === e.id) && (isHandleEdge(e)
    ? here(e.from.node) && here(e.to.node)
    : here(e.from) && here(e.to) && !d.edges.some((x) => !isHandleEdge(x) && x.to === e.to && x.port === e.port)));
  return { ...d, nodes, edges: [...d.edges, ...back] };
}

/** A remove in plain words: "Removed Draw", "Removed 2 nodes". */
function removedWords(r: Removed, palette: readonly PaletteEntry[]): string {
  if (r.nodes.length > 1) return `Removed ${r.nodes.length} nodes`;
  const n = r.nodes[0]!;
  const name = n.kind === "module" ? palette.find((p) => p.module === n.module)?.name ?? "a step"
    : n.kind === "prompt" ? "Words" : n.kind === "input" ? n.asset?.name ?? "Picture or sound" : "a thing okuro read";
  return `Removed ${name}`;
}

/** Every port a wire drawn from `from` may land on, as `node|handle` (studio-lens
 *  LensWiring) — the canvas's own rule (`valid`) decides each, nothing else. A
 *  wire out of a node lands on a step's ports (or its roles); one drawn back from
 *  a step's port lands on an output. */
function landings(
  doc: StudioDoc, palette: readonly PaletteEntry[],
  from: { nodeId: string; id?: string | null; type: "source" | "target" },
  valid: (c: Connection) => boolean,
): ReadonlySet<string> {
  const out = new Set<string>();
  const handle = from.id ?? null;
  for (const n of doc.nodes) {
    if (from.type === "source") {
      if (n.kind !== "module") continue;
      for (const port of [ROLES, ...portsOf(palette, n).map((p) => p.port)]) {
        if (valid({ source: from.nodeId, sourceHandle: handle, target: n.id, targetHandle: port })) out.add(`${n.id}|${port}`);
      }
    } else if (n.kind !== "thing" && valid({ source: n.id, sourceHandle: "out", target: from.nodeId, targetHandle: handle })) {
      out.add(`${n.id}|out`);
    }
  }
  return out;
}

/** The node under a point of the canvas (React Flow's container coordinates), if any. */
function nodeAt(dom: HTMLElement | null, p: { x: number; y: number } | null): string | null {
  if (!dom || !p) return null;
  const r = dom.getBoundingClientRect();
  for (const el of document.elementsFromPoint(r.left + p.x, r.top + p.y)) {
    const n = el.closest(".react-flow__node");
    if (n) return n.getAttribute("data-id");
  }
  return null;
}

/** A MADE ITEM DROPPED ON THE CANVAS (S4) lands on what is under the pointer: an input
 *  of a step — its pin, its thumbnail or its row (the drop targets of the Lens
 *  interaction rounds, `.lens-in`) — or a node's body; null = the bare canvas. */
function dropOn(at: { x: number; y: number }): { node: string; port: string | null } | null {
  const els = typeof document.elementsFromPoint === "function" ? document.elementsFromPoint(at.x, at.y) : [];
  for (const el of els) {
    const node = el.closest(".react-flow__node");
    if (node) {
      return { node: node.getAttribute("data-id") ?? "", port: el.closest(".lens-in[data-port]")?.getAttribute("data-port") ?? null };
    }
  }
  return null;
}

/** The id a dropped item is weighed under before it is on the canvas. */
const DROPPED = "__dropped";

/** What a Made item dropped on a node that takes nothing says (never a silent drop). */
const DROP_WORDS = "Drop it on a step's slot, or on the empty canvas.";

/** Every step slot a Made item may go into, as `node|port` (studio-lens LensWiring) — the
 *  canvas's own wire rule decides, with the item as the input node it would become. */
function itemLandings(doc: StudioDoc, palette: readonly PaletteEntry[], it: MadeItem): ReadonlySet<string> {
  const out = new Set<string>();
  const asset = inputAsset(it);
  if (!asset) return out;
  const d = { ...doc, nodes: [...doc.nodes, { id: DROPPED, kind: "input" as const, x: 0, y: 0, asset }] };
  for (const n of doc.nodes) {
    if (n.kind !== "module") continue;
    for (const p of portsOf(palette, n)) {
      if (wireProblem(d, palette, { from: DROPPED, to: n.id, port: p.port }) === null) out.add(`${n.id}|${p.port}`);
    }
  }
  return out;
}

/** WHILE A MADE ITEM IS DRAGGED, every slot that takes it shows itself — the same light a
 *  wire being drawn gives (LensWiring). Its own component: the drag moves on every
 *  pointer move, and only this provider follows it (the canvas below is the same element). */
function DropLanding({ wiring, lit, children }: {
  wiring: ReadonlySet<string> | null;
  /** the slots a dragged item may go into (null: none is dragged) */
  lit: (what: unknown) => ReadonlySet<string> | null;
  children: ReactNode;
}) {
  const what = useMadeDrag()?.what;
  const litRef = useRef(lit);
  litRef.current = lit;
  const dropping = useMemo(() => (what ? litRef.current(what) : null), [what]);
  return <LensWiring.Provider value={wiring ?? dropping}>{children}</LensWiring.Provider>;
}

/** Why a wire drag that just ended made no wire, in the rule's own words — dropped on a
 *  port the rule refuses, or (from a port that carries nothing yet) anywhere — or null
 *  (a wire was made, or the drag was let go on the bare canvas). A Thing's chip lands
 *  anywhere on a Maker, so it has no port to be refused by. */
function refusal(
  doc: StudioDoc, palette: readonly PaletteEntry[],
  c: { fromHandle: { nodeId: string; id?: string | null; type: "source" | "target" } | null;
    toHandle: { nodeId: string; id?: string | null } | null; isValid: boolean | null },
): string | null {
  const from = c.fromHandle;
  if (!from || isRoleSource(from.id)) return null;
  if (c.toHandle && c.isValid === false) {
    return wireProblem(doc, palette, from.type === "source"
      ? { from: from.nodeId, to: c.toHandle.nodeId, port: c.toHandle.id ?? "" }
      : { from: c.toHandle.nodeId, to: from.nodeId, port: from.id ?? "" });
  }
  const node = doc.nodes.find((n) => n.id === from.nodeId);
  return !c.toHandle && from.type === "source" && node?.kind === "input" && !node.asset ? EMPTY_INPUT_WORDS : null;
}

/** The flow with the model's-words ticket of these Makers dropped: what they
 *  are given changed, so the words shown are not the words a Make would send. */
function dropPreview(d: StudioDoc, makers: readonly string[]): StudioDoc {
  if (!d.nodes.some((n) => makers.includes(n.id) && n.preview)) return d;
  return { ...d, nodes: d.nodes.map((n) => (makers.includes(n.id) && n.preview ? { ...n, preview: null } : n)) };
}

/** The Makers a Thing gives something to. */
const fedBy = (d: StudioDoc, thing: string) => d.edges.filter(isHandleEdge).filter((e) => e.from.node === thing).map((e) => e.to.node);

/** A Thing node's edges, both kinds, touching `ids`. */
function touches(e: FlowEdge, ids: readonly string[]): boolean {
  return isHandleEdge(e) ? ids.includes(e.from.node) || ids.includes(e.to.node) : ids.includes(e.from) || ids.includes(e.to);
}

/** What a new step's box is taken to be before it is drawn (flow units at 100 %): a
 *  step at rest is its medium at size M — a new Words step measured 360 × 360. */
const NEW_STEP = { w: 360, h: 360 };
/** The room kept between steps, and around the view's edge (flow units). */
const STEP_GAP = 24;
/** A PHONE-WIDE PANE (studio-desk.css's lean chrome, max-width 559px): narrower than a
 *  step at 100 % with its gaps, so the canvas opens on it at the largest zoom >= 0.45
 *  (Lens size S, never the row) at which it is seen whole. */
const PHONE_PANE = 560;
/** The smallest zoom a step opens at: Lens size S (studio-lens useLensSize). */
const OPEN_MIN_ZOOM = 0.45;
/** What the opening keeps clear inside the free part, px: the gap at its left and right,
 *  and at its top and bottom the band where "‹ 1 more" stands (EdgeHints). */
const OPEN_INSET = { x: STEP_GAP, y: 36 };

/** The FREE part of the canvas, on screen: the canvas less everything of Studio's that
 *  floats over it — the top line, the guide's words, a panel lying over it, the
 *  toolbar and React Flow's zoom controls; nothing of the shell's is measured. Each
 *  box takes away the smaller side of the canvas it sits on. The toolbar stands above
 *  the corner actions' line (--sh-canvas-foot), so a step framed above it is clear of
 *  them too. */
function seenArea(canvas: HTMLElement): DOMRect | null {
  const root = canvas.closest(".sws");
  const c = canvas.getBoundingClientRect();
  if (!c.width || !c.height) return null;
  if (!root) return c;
  let a = { l: c.left, t: c.top, r: c.right, b: c.bottom };
  // the top line, both its rows (the sections, which flow is open, Run all)
  const top = root.querySelector(".sws-nav")?.getBoundingClientRect();
  if (top) a = { ...a, t: Math.max(a.t, top.bottom) };
  const boxes = [
    ...[...root.querySelectorAll(".sws-guide > *")].map((g) => g.getBoundingClientRect()),
    // a panel lying OVER the canvas (a docked one is beside it already)
    root.querySelector(".sws-lib[data-open]")?.getBoundingClientRect(),
    root.querySelector(".sws-insp")?.getBoundingClientRect(),
    root.querySelector(".sws-tools")?.getBoundingClientRect(),
    root.querySelector(".react-flow__controls")?.getBoundingClientRect(),
  ];
  for (const box of boxes) if (box) a = without(a, box);
  return a.r - a.l > 0 && a.b - a.t > 0 ? new DOMRect(a.l, a.t, a.r - a.l, a.b - a.t) : null;
}

function StudioInner({
  palette, initial, onChange, flowId, version, runner, ready, scope,
  picker, flowTools, notices, shield, frozen, libOpen, onLibOpen, readOnly, flows,
}: {
  palette: PaletteEntry[];
  /** the page's isolation scope: a Thing's readings are cached under it */
  scope: string;
  /** the flow as opened (the server's copy, or a draft) */
  initial: StudioDoc;
  /** every change of the flow, for the saver */
  onChange: (doc: StudioDoc) => void;
  /** the stored flow (null = a draft) and its saved version */
  flowId: string | null;
  version: number;
  runner: Runner;
  /** save the canvas now: the stored flow's id, or why it cannot run yet */
  ready: (doc: StudioDoc) => Promise<{ id: string } | { why: string }>;
  /** which flow is open and its save line (StudioFlowPicker): first in the flow's band, on the top line */
  picker: ReactNode;
  /** the open flow's own tools (StudioFlowTools): in the Library */
  flowTools: ReactNode;
  /** what the flows say and ask (a conflict, an empty canvas, a notice): above the tools */
  notices: ReactNode;
  /** over the canvas: a read-only flow's shield, or the lock of a flow not saved here */
  shield: ReactNode;
  /** nothing on the canvas may change here (read-only, or locked): its edits and verbs are inert */
  frozen: boolean;
  libOpen: boolean;
  onLibOpen: (open: boolean) => void;
  /** the open flow is read-only: normal okuro's (inside an isolation) or a film's */
  readOnly: "normal" | "film" | null;
  /** the scope's flows: a film's flow among them names its film (its run waits for you or makes it) */
  flows: readonly FlowSummary[];
}) {
  const qc = useQueryClient();
  const [doc, setDoc] = useState<StudioDoc>(initial);
  // the flow as of the last change, for handlers between renders
  const docRef = useRef(doc);
  const [working, setWorking] = useState(false);
  const [selected, setSelected] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  // React Flow's own node and edge state (measured size, selection, a drag
  // under way), kept in step with the flow on every change of it
  const [rfNodes, setRfNodes] = useState<Node[]>(() => doc.nodes.map((n) => toNode(n)));
  const [rfEdges, setRfEdges] = useState<Edge[]>(() => doc.edges.map((e) => toEdge(doc, palette, e)));
  // how the canvas opens: at 100 % on the node that ran last, else the first
  // Module — read once, when the flow is first drawn

  const commit = useCallback((fn: (d: StudioDoc) => StudioDoc) => {
    const prev = docRef.current;
    // A WIRE WINS THE PROMPT SLOT (S3): a step given a wire into its words port holds its
    // typed words aside; one whose wire went gets them back — on EVERY path a wire comes or
    // goes (a drag, Unwire, Delete, a removed node, Undo); their model's-words ticket drops
    const locked = slotLocks(prev, fn(prev), palette);
    const next = dropPreview(locked.doc, locked.changed);
    docRef.current = next;
    setDoc(next);
    setRfNodes((cur) => next.nodes.map((n) => toNode(n, cur.find((c) => c.id === n.id))));
    setRfEdges((cur) => next.edges.map((e) => toEdge(next, palette, e, cur.find((c) => c.id === e.id))));
  }, [palette]);

  const commitRef = useRef(commit);
  useEffect(() => {
    commitRef.current = commit;
  });

  // every change goes to the saver (it waits for a pause); the flow as opened is no change
  useEffect(() => {
    if (doc !== initial) onChange(doc);
  }, [doc, initial, onChange]);

  const patch = useCallback((id: string, p: Partial<StudioNode>) =>
    commit((d) => ({ ...d, nodes: d.nodes.map((n) => (n.id === id ? { ...n, ...p } : n)) })), [commit]);

  // EVERY REMOVE CAN BE UNDONE — "Remove this step", a node's Remove, the Delete key: what
  // went (the nodes and every wire they had) is kept until Undo, the next remove, or a while.
  const [removed, setRemoved] = useState<Removed | null>(null);
  const { ref: coUndoRef } = useCopresenceTarget("ui:studio.undo", "Undo");
  const removeNodes = useCallback((ids: string[]) => {
    const d0 = docRef.current;
    const nodes = d0.nodes.filter((n) => ids.includes(n.id));
    if (!nodes.length) return;
    setRemoved({ nodes, edges: d0.edges.filter((e) => touches(e, ids)) });
    commit((d) => dropPreview({
      ...d,
      nodes: d.nodes.filter((n) => !ids.includes(n.id)),
      edges: d.edges.filter((e) => !touches(e, ids)),
    }, ids.flatMap((id) => fedBy(d, id))));
  }, [commit]);
  const undoRemove = useCallback(() => {
    if (!removed) return;
    setRemoved(null);
    commit((d) => restore(d, removed));
  }, [removed, commit]);
  useEffect(() => {
    if (!removed) return;
    const t = window.setTimeout(() => setRemoved(null), UNDO_MS);
    return () => window.clearTimeout(t);
  }, [removed]);

  // the server's run of this flow, each node's takes, and what Step makes next
  const moduleIds = useMemo(() => doc.nodes.filter((n) => n.kind === "module").map((n) => n.id), [doc.nodes]);
  const read = useNodeViews(flowId, moduleIds);
  const views: Record<string, NodeView | undefined> = flowId
    ? read : Object.fromEntries(moduleIds.map((id) => [id, UNMADE(id)]));
  const next = moduleIds.every((id) => views[id]) ? nextStep(doc, views) : undefined;
  const busy = working || isOpen(runner.run);
  const shows = Object.fromEntries(moduleIds.map((id) => [id, nodeShow(runner.run, id, views[id])]));

  /** A verb: save the canvas, then the server runs it (or says why not). */
  const act = useCallback(async (start: (flow: string) => Promise<string | null>) => {
    setProblem(null);
    setWorking(true);
    try {
      const got = await ready(docRef.current);
      if ("why" in got) setProblem(got.why);
      else setProblem(await start(got.id));
    } finally {
      setWorking(false);
    }
  }, [ready]);

  // each Maker's latest compile (studio-maker reports it)
  const [reports, setReports] = useState<Record<string, MakerReport>>({});

  /** Why a run of `targets` cannot start: a Maker in it that cannot run, by name. */
  const whyBlocked = useCallback((targets: Targets): string | null => {
    const d = docRef.current;
    for (const id of upstreamModules(d, targets)) {
      const why = reports[id]?.reason;
      if (why) {
        const m = d.nodes.find((n) => n.id === id);
        return `${palette.find((p) => p.module === m?.module)?.name ?? "A step"}: ${why}`;
      }
    }
    return null;
  }, [palette, reports]);

  // a run pins each Maker's model (its plan's final engine) — saved with the flow it is made from
  const go = useCallback((targets: Targets) => {
    const why = whyBlocked(targets);
    if (why) {
      setProblem(why);
      return Promise.resolve();
    }
    const d = docRef.current;
    const pins = new Map<string, string>();
    for (const id of upstreamModules(d, targets)) {
      const engine = reports[id]?.engine;
      const n = d.nodes.find((x) => x.id === id);
      if (engine && rolesOf(d, id).length && n?.engine !== engine) pins.set(id, engine);
    }
    if (pins.size) commit((x) => ({ ...x, nodes: x.nodes.map((n) => (pins.has(n.id) ? { ...n, engine: pins.get(n.id)! } : n)) }));
    return act((flow) => runner.start(flow, targets));
  }, [act, runner, whyBlocked, commit, reports]);

  /** Change the role edges of a flow; the Makers they go into lose their ticket. */
  const roles = useCallback((fn: (d: StudioDoc) => { doc: StudioDoc; makers: string[] }) =>
    commit((d) => {
      const got = fn(d);
      return dropPreview(got.doc, got.makers);
    }), [commit]);

  const actions: StudioActions = useMemo(() => ({
    setText: (id, text) => commit((d) => dropPreview({ ...d, nodes: d.nodes.map((n) => (n.id === id ? { ...n, text } : n)) }, [id])),
    setQuality: (id, quality) => commit((d) => dropPreview({ ...d, nodes: d.nodes.map((n) => (n.id === id ? { ...n, quality } : n)) }, [id])),
    setAsset: (id, asset) => patch(id, { asset }),
    run: (id) => void go([id]),
    remove: (id) => removeNodes([id]),
    take: (node, take, action) => {
      if (!flowId) return;
      setProblem(null);
      const same = scopeMark();
      studioRunsApi.take(flowId, node, take, action).then((view) => {
        if (!same()) return;
        qc.setQueryData(NODE_KEY(flowId, node), view);
        // what this node feeds may be stale now
        void qc.invalidateQueries({ queryKey: NODE_KEY(flowId) });
      }, (e: unknown) => setProblem(runRefusal(e)?.message ?? "okuro could not be reached. Try again in a moment."));
    },
    anotherTake: (node) => void act((flow) => runner.anotherTake(flow, node)),
    update: (id, p) => commit((d) => {
      const next = { ...d, nodes: d.nodes.map((n) => (n.id === id ? { ...n, ...p } : n)) };
      // a Thing's words changed: what it gives its Makers changed
      return "thing" in p ? dropPreview(next, fedBy(d, id)) : next;
    }),
    wireChip: (from, to, focus) => roles((d) => {
      const thing = d.nodes.find((n) => n.id === from.node);
      const maker = d.nodes.find((n) => n.id === to.node);
      const e = roleWire(from, to.node, focus);
      if (thing?.kind !== "thing" || maker?.kind !== "module" || d.edges.some((x) => x.id === e.id)) return { doc: d, makers: [] };
      return { doc: withRole(d, e), makers: [to.node] };
    }),
    setUseAs: (edge, useAs) => roles((d) => {
      const e = d.edges.find((x) => x.id === edge);
      if (!e || !isHandleEdge(e)) return { doc: d, makers: [] };
      // never written with an S2-b port again
      return { doc: withRole(d, { ...e, to: { node: e.to.node }, use_as: useAs }), makers: [e.to.node] };
    }),
    setRoleFocus: (edge, focus) => roles((d) => {
      const e = d.edges.find((x) => x.id === edge);
      if (!e || !isHandleEdge(e)) return { doc: d, makers: [] };
      const next = { ...roleWire({ node: e.from.node, handle: e.from.handle ?? null }, e.to.node, focus), use_as: e.use_as };
      return { doc: withRole({ ...d, edges: d.edges.filter((x) => x.id !== edge) }, next), makers: [e.to.node] };
    }),
    removeEdge: (edge) => roles((d) => {
      const e = d.edges.find((x) => x.id === edge);
      return { doc: { ...d, edges: d.edges.filter((x) => x.id !== edge) }, makers: e && isHandleEdge(e) ? [e.to.node] : [] };
    }),
    connect: (w) => {
      const why = wireProblem(docRef.current, palette, w);
      setProblem(why);
      if (!why) commit((d) => wire(d, w));
    },
    unwire: (step) => commit((d) => {
      const held = slotWire(d, palette, step);
      return held ? { ...d, edges: d.edges.filter((e) => e.id !== held.wire.id) } : d;
    }),
    report: (maker, r) => setReports((cur) => {
      const was = cur[maker];
      if (!r) {
        if (!was) return cur;
        const { [maker]: _gone, ...rest } = cur;
        return rest;
      }
      return was && was.reason === r.reason && was.engine === r.engine ? cur : { ...cur, [maker]: r };
    }),
    anyway: () => {
      setProblem(null);
      setWorking(true);
      void runner.control("anyway").then((why) => setProblem(why)).finally(() => setWorking(false));
    },
    again: () => {
      setProblem(null);
      setWorking(true);
      void runner.control("again").then((why) => setProblem(why)).finally(() => setWorking(false));
    },
    keep: () => {
      setProblem(null);
      setWorking(true);
      void runner.control("keep").then((why) => setProblem(why)).finally(() => setWorking(false));
    },
  }), [patch, removeNodes, go, act, runner, flowId, qc, commit, roles, palette]);

  // NO KEY ON THE PAGE STARTS A RUN (E2, 2026-11-22). A run costs GPU minutes, so it
  // starts only from a control the user aimed at: a click, Enter/Space on a focused
  // button, or Ctrl/⌘+Enter inside a step (studio-lens). "Space = Step" was a window
  // key: with the focus on the page — where a disabled Make leaves it — each space of
  // a sentence typed while the words field was off screen started one run (measured
  // on main 98064bad5: "the tide rolls in under a low moon" = 7 runs).

  // a Made picture dragged from the strip onto the canvas: a Thing where it was dropped
  const flow = useReactFlow();
  const canvasBox = useRef<HTMLDivElement>(null);

  /** The padding that keeps a fit inside the free part of the canvas — measured from
   *  the chrome over it, in px per side, one gap in. */
  const freePadding = (): FitViewOptions["padding"] => {
    const el = canvasBox.current;
    const c = el?.getBoundingClientRect();
    const a = el ? seenArea(el) : null;
    if (!c || !a) return 0.12;
    const px = (v: number) => `${Math.max(0, Math.round(v + STEP_GAP))}px` as const;
    return { top: px(a.top - c.top), right: px(c.right - a.right), bottom: px(c.bottom - a.bottom), left: px(a.left - c.left) };
  };
  /** 100 % on one step, in the free area (openingViewport): the canvas's opening view,
   *  and where Waiting takes you. */
  const showAt = (id: string | undefined, duration = 0) => {
    const el = canvasBox.current;
    const c = el?.getBoundingClientRect();
    const a = el ? seenArea(el) : null;
    const n = id ? flow.getInternalNode(id) : undefined;
    if (!c || !a || !n?.measured.width || !n.measured.height) return false;
    const p = n.internals.positionAbsolute;
    const vp = openingViewport({ x: p.x, y: p.y, w: n.measured.width, h: n.measured.height }, {
      left: a.left - c.left, top: a.top - c.top, right: a.right - c.left, bottom: a.bottom - c.top,
    });
    void Promise.resolve(flow.setViewport(vp, { duration })).catch(() => undefined);
    return true;
  };
  /** The free part of the canvas (seenArea), in px from the canvas's top left. */
  const freeRect = (): Rect | null => {
    const el = canvasBox.current;
    const c = el?.getBoundingClientRect();
    const a = el ? seenArea(el) : null;
    if (!c || !a) return null;
    return { left: a.left - c.left, top: a.top - c.top, right: a.right - c.left, bottom: a.bottom - c.top };
  };
  /** Every step's box in flow units, or null while one has no size yet. */
  const stepBoxes = (): Step[] | null => {
    const out: Step[] = [];
    for (const n of flow.getNodes()) {
      const i = flow.getInternalNode(n.id);
      if (!i?.measured.width || !i.measured.height) return null;
      out.push({ id: n.id, x: i.internals.positionAbsolute.x, y: i.internals.positionAbsolute.y, w: i.measured.width, h: i.measured.height });
    }
    return out.length ? out : null;
  };
  /** THE OPENING (design W9 kept; coordinator review F1, option C): 100 % on the
   *  last-run step, which lies whole in the free part together with its wired inputs.
   *  No step is ever cut: one that cannot be shown whole lies outside the free part
   *  (lib/studio-frame openingFrame). */
  const openView = () => {
    const r = freeRect();
    const boxes = stepBoxes();
    if (!r || !boxes) return false;
    const wires = docRef.current.edges.map((e) => (isHandleEdge(e) ? { from: e.from.node, to: e.to.node } : { from: e.from, to: e.to }));
    const vp = openingFrame(boxes, wires, openingFocus(docRef.current), r, OPEN_INSET, OPEN_MIN_ZOOM, openCap.current);
    if (!vp) return false;
    void Promise.resolve(flow.setViewport(vp)).catch(() => undefined);
    openCap.current = Math.min(openCap.current, vp.zoom);
    return true;
  };
  /** Frame with `opts` once the canvas has its size and steps. */
  const frame = (opts: FitViewOptions) => {
    const el = canvasBox.current;
    if (!el || !seenArea(el) || !flow.getNodes().length) return false;
    void Promise.resolve(flow.fitView(opts)).catch(() => undefined);
    return true;
  };
  /** FIT VIEW: every step in the free area, never above 100 % (fitAllView).
   *  A FIT SETTLES: a step's size follows the zoom (the Lens draws size M from 80 %, S
   *  from 45 %), so a fit can change the very sizes it was made from. After a fit, a
   *  step that changes its size fits the flow again — up to three times, and never
   *  zooming IN again (the cap is the lowest zoom reached), so it converges. */
  const cap = useRef(1);
  const settleLeft = useRef(0);
  /** What set the view, and so what sets it again when the free area changes (the side
   *  panel, the chat, Full screen, a panel over the canvas): the opening, a Fit, or
   *  nothing — you moved it, added a step or picked a start. */
  const held = useRef<"open" | "fit" | null>("open");
  const fitFree = (duration = 0) => {
    held.current = "fit";
    cap.current = 1;
    if (frame({ ...fitAllView(freePadding()), duration })) settleLeft.current = 3;
  };
  // LOAD (design W9): 100 % on the last-run step, in the free area (showAt) — again while
  // a picture still decides its step's size, or the canvas its own — until you act on
  // the canvas (a pointer, the wheel, a key) or 10 s pass. ON A PHONE-WIDE PANE (W9 on a
  // phone, owner review 2026-11-22): the step whole and readable — the largest zoom
  // >= 0.45 at which it fits the free area, centred; never zooming in again while it
  // settles (a step drawn at size S is smaller, which must not flip it back to M)
  const autoFit = useRef(true);
  const openCap = useRef(1);
  const refitRef = useRef(() => undefined as void);
  /** the pane's width; 0 (not laid out yet) is no phone */
  const phone = () => (canvasBox.current?.closest(".sws")?.getBoundingClientRect().width || Infinity) < PHONE_PANE;
  const openNow = () => {
    const focus = openingFocus(docRef.current);
    if (phone() && focus) {
      if (frame({ nodes: [{ id: focus }], padding: freePadding(), minZoom: OPEN_MIN_ZOOM, maxZoom: openCap.current })) {
        openCap.current = Math.min(openCap.current, flow.getZoom());
      }
    } else openView();
  };
  useEffect(() => {
    refitRef.current = () => {
      if (autoFit.current) {
        openNow();
        return;
      }
      if (settleLeft.current <= 0) return;
      settleLeft.current -= 1;
      cap.current = Math.min(cap.current, flow.getZoom());
      frame({ ...fitAllView(freePadding()), maxZoom: cap.current });
    };
  });
  const initialized = useNodesInitialized();
  const sizes = rfNodes.map((n) => `${n.id}:${Math.round(n.measured?.width ?? 0)}x${Math.round(n.measured?.height ?? 0)}`).join("|");
  useEffect(() => {
    if (initialized && sizes) refitRef.current();
  }, [initialized, sizes]);
  useEffect(() => {
    if (!initialized) return undefined;
    const t = window.setTimeout(() => {
      autoFit.current = false;
    }, 10_000);
    return () => window.clearTimeout(t);
  }, [initialized]);
  useEffect(() => {
    const el = canvasBox.current;
    if (!el) return undefined;
    // you act on the canvas: the view is yours — no load fit, no settling of an earlier
    // fit, and nothing sets it again when the free area changes
    const stop = () => {
      autoFit.current = false;
      settleLeft.current = 0;
      held.current = null;
    };
    el.addEventListener("pointerdown", stop);
    el.addEventListener("wheel", stop, { passive: true });
    el.addEventListener("keydown", stop);
    // the free area changes — the canvas's own size (the side panel, the chat, Full
    // screen, a docked panel) or a panel lying over it (the workspace's data-lib /
    // data-insp): the view the opening or a Fit set is set again
    const changed = () => areaRef.current();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(changed);
    ro?.observe(el);
    const ws = el.closest(".sws");
    const mo = ws && typeof MutationObserver !== "undefined" ? new MutationObserver(changed) : null;
    if (ws) mo?.observe(ws, { attributes: true, attributeFilter: ["data-lib", "data-insp"] });
    return () => {
      el.removeEventListener("pointerdown", stop);
      el.removeEventListener("wheel", stop);
      el.removeEventListener("keydown", stop);
      ro?.disconnect();
      mo?.disconnect();
    };
  }, []);
  // THE ROOM AN OPEN STEP HAS (studio-lens LensRoom; owner rule 2026-11-22: "the cap is the
  // free area, not a fixed height"): the free part's height less the bands the opening keeps
  // clear — measured again whenever the canvas, the top line, the guide or the toolbar
  // changes size, or a panel comes to lie over the canvas
  const [room, setRoom] = useState<number | null>(null);
  useEffect(() => {
    const el = canvasBox.current;
    const ws = el?.closest(".sws");
    if (!el || !ws) return undefined;
    const measure = () => {
      const a = seenArea(el);
      const h = a ? Math.max(0, Math.floor(a.height - 2 * OPEN_INSET.y)) : null;
      setRoom((cur) => (cur === h ? cur : h));
    };
    measure();
    const ro = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(measure);
    ro?.observe(el);
    for (const box of ws.querySelectorAll(".sws-nav, .sws-guide, .sws-tools")) ro?.observe(box);
    const mo = typeof MutationObserver === "undefined" ? null : new MutationObserver(measure);
    mo?.observe(ws, { attributes: true, attributeFilter: ["data-lib", "data-insp"] });
    return () => {
      ro?.disconnect();
      mo?.disconnect();
    };
  }, []);
  // STEPS OUT OF VIEW (option C): how many lie wholly outside the free part, by side —
  // the "‹ 1 more" hints, which bring the nearest in (lib/studio-frame). Not on a
  // phone-wide pane, where the step opens fitted (its 0.45 rule) and nothing is held back
  const [outs, setOuts] = useState<{ free: Rect; n: Record<Side, number> } | null>(null);
  const countRef = useRef(() => undefined as void);
  useEffect(() => {
    countRef.current = () => {
      const r = phone() ? null : freeRect();
      const boxes = r ? stepBoxes() : null;
      const vp = flow.getViewport();
      const n = r && boxes ? edgeCounts(boxes, vp, r) : null;
      // A HINT NEVER COVERS A STEP. The opening keeps the hints' bands clear, but a
      // step that opens and grows, or one you pan there, may reach a band. While it
      // does, that band shows no hint.
      if (r && boxes && n) {
        const meets = (t: number, b: number) => boxes.some((s) => {
          const l = vp.x + s.x * vp.zoom, rr = vp.x + (s.x + s.w) * vp.zoom;
          const st = vp.y + s.y * vp.zoom, sb = vp.y + (s.y + s.h) * vp.zoom;
          return rr > r.left && l < r.right && sb > t && st < b;
        });
        if (meets(r.top, r.top + OPEN_INSET.y)) n.top = 0;
        if (meets(r.bottom - OPEN_INSET.y, r.bottom)) {
          n.left = 0;
          n.right = 0;
          n.bottom = 0;
        }
      }
      const key = (o: typeof outs) => (o ? [o.free.left, o.free.top, o.free.right, o.free.bottom].map(Math.round).join() + `|${o.n.left},${o.n.right},${o.n.top},${o.n.bottom}` : "");
      const next = r && n && (n.left || n.right || n.top || n.bottom) ? { free: r, n } : null;
      setOuts((o) => (key(o) === key(next) ? o : next));
    };
  });
  useOnViewportChange({ onEnd: () => countRef.current() });
  const areaRef = useRef(() => undefined as void);
  useEffect(() => {
    areaRef.current = () => {
      if (autoFit.current || held.current === "open") {
        // a new free area is a new opening: it may zoom in again
        openCap.current = 1;
        openNow();
      } else if (held.current === "fit") fitFree();
      window.requestAnimationFrame(() => countRef.current());
    };
  });
  useEffect(() => {
    if (initialized) window.requestAnimationFrame(() => countRef.current());
  }, [initialized, sizes]);
  /** A "‹ 1 more" hint: the nearest step out on that side comes in, whole, and the
   *  view is yours from then on. */
  const bring = (side: Side) => {
    const r = freeRect();
    const boxes = stepBoxes();
    if (!r || !boxes) return;
    autoFit.current = false;
    settleLeft.current = 0;
    held.current = null;
    const vp = flow.getViewport();
    const p = bringIn(boxes, side, vp, r, OPEN_INSET);
    if (p) void Promise.resolve(flow.setViewport({ ...p, zoom: vp.zoom }, { duration: 200 })).catch(() => undefined);
  };

  /** Where a new step goes: a free spot inside the part of the canvas you can see; when
   *  there is none, right of every step — and the view is brought to it. */
  const placeNew = (): { x: number; y: number } => {
    const area = canvasBox.current ? seenArea(canvasBox.current) : null;
    const taken: Box[] = flow.getNodes().map((n) => ({
      x: n.position.x, y: n.position.y, w: n.measured?.width ?? NEW_STEP.w, h: n.measured?.height ?? NEW_STEP.h,
    }));
    if (!area) return beside({ x: 0, y: 0, w: 0, h: 0 }, taken, STEP_GAP);
    const a = flow.screenToFlowPosition({ x: area.left, y: area.top });
    const b = flow.screenToFlowPosition({ x: area.right, y: area.bottom });
    const view: Box = { x: a.x, y: a.y, w: b.x - a.x, h: b.y - a.y };
    const spot = freeSpot(view, taken, NEW_STEP, STEP_GAP);
    if (spot) return spot;
    const there = beside(view, taken, STEP_GAP);
    const vp = flow.getViewport();
    // the new step's top left where the seen area's top left was
    void Promise.resolve(flow.setViewport({
      x: vp.x + (view.x - there.x + STEP_GAP) * vp.zoom, y: vp.y + (view.y - there.y + STEP_GAP) * vp.zoom, zoom: vp.zoom,
    }, { duration: 200 })).catch(() => undefined);
    return there;
  };
  const add = (n: Omit<StudioNode, "id" | "x" | "y">, at?: { x: number; y: number }) => {
    // a step you add keeps the view where you put it
    autoFit.current = false;
    settleLeft.current = 0;
    held.current = null;
    const p = at ?? placeNew();
    const node: StudioNode = { ...n, id: nodeId(n.kind), x: Math.round(p.x), y: Math.round(p.y) };
    commit((d) => ({ ...d, nodes: [...d.nodes, node] }));
  };

  // the Made items the Library showed and you took up, by id: what a drop reads its item from
  const shown = useRef(new Map<string, MadeItem>());
  const seeItem = useCallback((it: MadeItem) => {
    shown.current.set(it.id, it);
  }, []);
  const addThingOf = (it: MadeItem, at?: { x: number; y: number }) => {
    // the Thing knows what its item IS at once (which reader, what it is
    // called): the strip's own copy, until its own query answers
    qc.setQueryData<MadeItem>(["made", "item", it.id], (old) => old ?? it);
    add({ kind: "thing", thing: { asset: { id: it.id, name: it.name } } }, at);
  };
  /** Where a drop puts a new node: its top left at the pointer, kept inside the FREE
   *  part of the canvas (never under the glass over it). `i` fans out a drop of several. */
  const dropSpot = (at: { x: number; y: number }, i = 0): { x: number; y: number } => {
    const a = canvasBox.current ? seenArea(canvasBox.current) : null;
    const z = flow.getZoom() || 1;
    let { x, y } = at;
    if (a) {
      x = Math.max(a.left + STEP_GAP * z, Math.min(x, a.right - (NEW_STEP.w + STEP_GAP) * z));
      y = Math.max(a.top + STEP_GAP * z, Math.min(y, a.bottom - (NEW_STEP.h + STEP_GAP) * z));
    }
    const p = flow.screenToFlowPosition({ x, y });
    return { x: p.x + i * 40, y: p.y + i * 40 };
  };
  /** A MADE ITEM ON THE CANVAS: something okuro READS (a Thing: scene, light, objects, mood
   *  as parts) — where it was dropped, or at the free spot (a click). Owner decision
   *  2026-11-23, option A: on bare canvas an item is read, as before S4; dropped on a
   *  step's slot it is wired in as that step's input (giveToStep). */
  const putItem = (it: MadeItem, at?: { x: number; y: number }) => {
    if (!inputAsset(it)) {
      setProblem(UNKNOWN_ITEM_WORDS);
      return;
    }
    setProblem(null);
    addThingOf(it, at);
  };
  /** A spot left of a step for the input that feeds it: level with it, else the nearest
   *  free one above or below (flow units). */
  const besideStep = (id: string): { x: number; y: number } => {
    const s = flow.getInternalNode(id);
    const p = s?.internals.positionAbsolute ?? { x: 0, y: 0 };
    const taken: Box[] = flow.getNodes().map((n) => ({
      x: n.position.x, y: n.position.y, w: n.measured?.width ?? NEW_STEP.w, h: n.measured?.height ?? NEW_STEP.h,
    }));
    const x = p.x - NEW_STEP.w - STEP_GAP * 3;
    const clear = (y: number) => !taken.some((t) => x < t.x + t.w + STEP_GAP && x + NEW_STEP.w + STEP_GAP > t.x
      && y < t.y + t.h + STEP_GAP && y + NEW_STEP.h + STEP_GAP > t.y);
    for (let k = 0; k < 9; k += 1) {
      const y = p.y + (k % 2 ? 1 : -1) * Math.ceil(k / 2) * (NEW_STEP.h + STEP_GAP);
      if (clear(y)) return { x: Math.round(x), y: Math.round(y) };
    }
    return { x: Math.round(x), y: Math.round(p.y) };
  };
  /** A MADE ITEM DROPPED ON A STEP (S4): on one of its slots — or on its body, the slot
   *  that takes it (an empty one first) — it becomes an input node beside the step, wired
   *  into that slot. Anything the slot refuses is said, in the wire rule's words. */
  const giveToStep = (it: MadeItem, on: { node: string; port: string | null }) => {
    const d0 = docRef.current;
    const step = d0.nodes.find((n) => n.id === on.node);
    if (step?.kind !== "module") {
      setProblem(DROP_WORDS);
      return;
    }
    const asset = inputAsset(it);
    if (!asset) {
      setProblem(UNKNOWN_ITEM_WORDS);
      return;
    }
    const d = { ...d0, nodes: [...d0.nodes, { id: DROPPED, kind: "input" as const, x: 0, y: 0, asset }] };
    const why = (port: string) => wireProblem(d, palette, { from: DROPPED, to: step.id, port });
    let port = on.port;
    if (port) {
      const no = why(port);
      if (no) {
        setProblem(no);
        return;
      }
    } else {
      const ok = portsOf(palette, step).filter((p) => why(p.port) === null);
      if (!ok.length) {
        const name = palette.find((p) => p.module === step.module)?.name ?? "That step";
        const takes = [...new Set(portsOf(palette, step).map((p) => MEDIA_WORD[p.media] ?? p.media))];
        setProblem(`${name} takes ${takes.join(" or ") || "nothing"}, not ${MEDIA_WORD[asset.media] ?? asset.media}`);
        return;
      }
      const free = ok.find((p) => !wires(d0).some((e) => e.to === step.id && e.port === p.port));
      port = (free ?? ok[0]!).port;
    }
    autoFit.current = false;
    settleLeft.current = 0;
    setProblem(null);
    qc.setQueryData<MadeItem>(["made", "item", it.id], (old) => old ?? it);
    const at = besideStep(step.id);
    const node: StudioNode = { kind: "input", asset, id: nodeId("input"), x: at.x, y: at.y };
    const to = port;
    commit((x) => wire({ ...x, nodes: [...x.nodes, node] }, { from: node.id, to: step.id, port: to }));
  };
  const frozenRef = useRef(frozen);
  frozenRef.current = frozen;
  const libCloseRef = useRef(onLibOpen);
  libCloseRef.current = onLibOpen;
  // DRAGS FROM THE LIBRARY land here (made-drag): a Made item, or a step
  useMadeDrops(useCallback((key, what, at) => {
    if (key !== THING_DROP || frozenRef.current) return;
    // on a phone-wide pane the open Library IS the pane (it stepped aside for the drag):
    // what was dropped — and what a refused drop says — is on the canvas, so it stays aside
    const pane = canvasBox.current?.closest(".sws");
    if (pane && pane.clientWidth < 720) libCloseRef.current(false);
    if ("step" in what) {
      add({ kind: "module", module: what.step as StudioNode["module"], quality: "quick" }, dropSpot(at));
      return;
    }
    if (!("items" in what)) return;
    const items = what.items.map((t) => shown.current.get(t.id)).filter((x): x is MadeItem => !!x);
    if (!items.length) return;
    const on = dropOn(at);
    if (on) {
      giveToStep(items[0]!, on);
      return;
    }
    items.forEach((it, i) => putItem(it, dropSpot(at, i)));
  // the helpers read refs, the flow and commit
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flow, palette]));
  /** The slots a drag from the Library lights (a step dragged lights none). */
  const dropLit = (what: unknown): ReadonlySet<string> | null => {
    if (!what || typeof what !== "object" || !("items" in what)) return null;
    const first = (what as { items: { id: string }[] }).items[0];
    const it = first ? shown.current.get(first.id) : undefined;
    return it ? itemLandings(docRef.current, palette, it) : null;
  };
  // a card of "What do you want to make?": its chain onto the EMPTY canvas — saved like any
  // other change (the saver stores a draft by it) — seen at 100 % from its start, on the left:
  // a chain reads left to right (never fitted below 100 %, design 092fe06a W9)
  const pick = (card: GoalCard) => {
    setProblem(null);
    autoFit.current = false;
    held.current = null;
    commit((d) => (d.nodes.length ? d : { ...d, ...goalDoc(card) }));
    window.setTimeout(() => {
      // its start at the free area's top left (under the lines, beside a panel over the canvas)
      const c = canvasBox.current?.getBoundingClientRect();
      const area = canvasBox.current ? seenArea(canvasBox.current) : null;
      const x = c && area ? area.left - c.left + STEP_GAP : STEP_GAP;
      const y = c && area ? area.top - c.top + STEP_GAP : STEP_GAP;
      void Promise.resolve(flow.setViewport({ x, y, zoom: 1 })).catch(() => undefined);
    }, 0);
  };
  const picture = useRef<HTMLInputElement>(null);
  const upload = async (f: File) => {
    setProblem(null);
    if (!isAcceptable(f)) {
      setProblem("okuro reads pictures, sounds and clips — this file is none of them.");
      return;
    }
    try {
      const got = await uploadInput(f);
      // the reader says it plainly if this kind has no way to words here
      add({ kind: "thing", thing: { asset: { id: got.id, name: got.name } } });
    } catch (e) {
      setProblem(whyNot(e, "okuro could not keep this picture."));
    }
  };

  const valid = useCallback((c: Connection | Edge) => {
    if (!c.source || !c.target) return false;
    // a chip, a focused answer or a whole Thing goes to a Maker — anywhere on it (no port)
    if (isRoleSource(c.sourceHandle)) return chipWire(docRef.current, c) !== null;
    if (!c.targetHandle || c.targetHandle === ROLES) return false;
    return wireProblem(docRef.current, palette, { from: c.source, to: c.target, port: c.targetHandle }) === null;
  }, [palette]);

  /** A chip given to a Maker: its role edge — or, when that Maker has it already, the words
   *  (a drop that changes nothing is never silent). */
  const give = useCallback((e: RoleEdge) => {
    if (docRef.current.edges.some((x) => x.id === e.id)) {
      setProblem("that step has it already");
      return;
    }
    setProblem(null);
    actions.wireChip({ node: e.from.node, handle: e.from.handle ?? null }, { node: e.to.node }, e.focus?.text);
  }, [actions]);
  const giveRef = useRef(give);
  giveRef.current = give;

  // WHILE A WIRE IS DRAWN, every port it can land on shows itself (studio-lens LensWiring):
  // a port that only shows on its own node's hover is a port nobody finds mid-drag. Read
  // from React Flow's store without a render per pointer move — it changes on start and end.
  const rf = useStoreApi();
  const [wiring, setWiring] = useState<ReadonlySet<string> | null>(null);
  const validRef = useRef(valid);
  validRef.current = valid;
  // a wire drag that ends on the bare canvas ends in a CLICK on it too: that click is part of
  // the drop, never a dismissal of what the drop says (cleared by the next press)
  const wireGesture = useRef(false);
  useEffect(() => {
    const press = () => {
      wireGesture.current = false;
    };
    window.addEventListener("pointerdown", press, true);
    return () => window.removeEventListener("pointerdown", press, true);
  }, []);
  useEffect(() => rf.subscribe((s, was) => {
    const now = s.connection;
    if (now.inProgress === was.connection.inProgress) return;
    if (now.inProgress) wireGesture.current = true;
    setWiring(now.inProgress && now.fromHandle
      ? landings(docRef.current, palette, now.fromHandle, validRef.current) : null);
    // A REFUSED DROP SAYS WHY — never silently (React Flow only calls onConnect for a valid one)
    if (!now.inProgress) {
      const ended = was.connection;
      if (isRoleSource(ended.fromHandle?.id)) {
        // A THING'S CHIP lands ANYWHERE on a Maker (the rule above `valid`): a drop on a
        // Maker's body, away from its dots, is that Maker; anywhere else it says why
        if (ended.isValid !== true && ended.fromHandle) {
          const at = nodeAt(s.domNode, ended.pointer);
          const e = at ? chipWire(docRef.current, { source: ended.fromHandle.nodeId, sourceHandle: ended.fromHandle.id ?? null, target: at }) : null;
          if (e) giveRef.current(e);
          else setProblem(CHIP_WORDS);
        }
        return;
      }
      // WORDS LAND IN THE PROMPT SLOT (S3): a wire out of words (a Words node, a step that
      // makes words) let go on a step's body, away from its ports, goes into its words port
      const from = ended.fromHandle;
      if (from?.type === "source" && !ended.toHandle && ended.isValid !== true) {
        const d = docRef.current;
        const src = d.nodes.find((n) => n.id === from.nodeId);
        const at = src && outputOf(palette, src) === "text" ? nodeAt(s.domNode, ended.pointer) : null;
        const step = at && at !== src?.id ? d.nodes.find((n) => n.id === at) : undefined;
        const port = step?.kind === "module" ? wordsPort(palette, step) : null;
        if (step && port) {
          const w = { from: from.nodeId, to: step.id, port: port.port };
          const why = wireProblem(d, palette, w);
          setProblem(why);
          if (!why) commitRef.current((x) => wire(x, w));
          return;
        }
      }
      const why = refusal(docRef.current, palette, ended);
      if (why) setProblem(why);
    }
  }), [rf, palette]);

  const ctx = { doc, palette, shows, views, busy, actions, scope, run: runner.run, reports };
  const modules = useMemo(() => palette.filter((p) => p.output), [palette]);
  // Shots: its toggle on the nav line, its panel in the Inspector (studio-desk)
  const shots = useShotsPanel();

  // GUIDANCE (package G): what waits for your choice — on the canvas, then in the films — and the
  // one thing to do now, from what the page has loaded (each read below is one the page makes anyway)
  const filmRuns = useFilmRuns(scope, flows);
  const films = useQuery({ queryKey: filmsKey.list(scope), queryFn: () => scopedRead(filmsApi.list, "the films") });
  const cast = useQuery({ queryKey: castKey.list(scope), queryFn: () => scopedRead(castApi.list, "the cast") });
  const filmName = (film: string) => films.data?.find((f) => f.id === film)?.name ?? null;
  const things = doc.nodes.filter((n) => n.kind === "thing");
  const readOf = useQueries({
    // the Thing node reads it; this only follows the same cache entry (never a read of its own)
    queries: things.map((n) => ({ ...readingQuery(scope, qc, refOf(n)), enabled: false })),
  });
  const readings = Object.fromEntries(things.map((n, i) => {
    const r = readOf[i]?.data;
    // refused: the Thing itself says why this cannot be read here — nothing to do about it next
    const state = !refOf(n) ? undefined : !r || isReading(r) ? "reading" as const
      : r.state === "done" ? "read" as const : r.state === "failed" ? "failed" as const : undefined;
    return [n.id, state];
  }));
  const waiting: NextWaiting[] = [
    ...waitingSteps(runner.run).map((w) => ({ where: "canvas" as const, node: w.node, film: null, says: w.says })),
    ...filmRuns.flatMap((f) => waitingSteps(f.run).map((w) => ({
      where: "film" as const, node: null, film: filmName(f.film), says: w.says,
    }))),
  ];
  const nextText = nextLine({
    readOnly, doc, palette, waiting, run: runner.run, views, next, readings,
    blocked: Object.fromEntries(Object.entries(reports).map(([id, r]) => [id, r.reason ?? undefined])),
    filmsMaking: filmRuns.filter((f) => isOpen(f.run) && !waitingSteps(f.run).length)
      .map((f) => filmName(f.film) ?? "without a name"),
    cast: cast.data?.length ?? 0,
    films: films.data?.length ?? 0,
    shotsOpen: shots.open,
  });
  const first = waiting[0];
  const firstWords = !first ? ""
    : first.where === "film" ? `the film “${first.film ?? "without a name"}” in Shots`
      : `${palette.find((p) => p.module === doc.nodes.find((n) => n.id === first.node)?.module)?.name ?? "a step"} on the canvas`;
  /** To the first step that waits: its node on the canvas (selected, in view), or its film in Shots. */
  const goWaiting = () => {
    if (!first) return;
    if (first.where === "film") {
      const f = filmRuns.find((x) => waitingSteps(x.run).length);
      if (f) openShots(f.film, { waiting: true });
      return;
    }
    if (first.node) {
      const id = first.node;
      setSelected(id);
      // React Flow draws the selection: the step is marked, not only chosen for Run to here
      setRfNodes((cur) => cur.map((n) => (!!n.selected === (n.id === id) ? n : { ...n, selected: n.id === id })));
      showAt(id, 200);
    }
    canvasBox.current?.scrollIntoView?.({ block: "nearest" });
  };

  const onControl = (action: "cancel" | "pause" | "resume") => {
    setProblem(null);
    setWorking(true);
    // Resume runs the flow as it is now: what you edited meanwhile is saved first
    const saved = action === "resume" ? ready(docRef.current) : Promise.resolve(null);
    void saved.then(() => runner.control(action)).then((why) => setProblem(why)).finally(() => setWorking(false));
  };
  const runProps = {
    flowId, version, run: runner.run, hasModules: moduleIds.length > 0, working, why: whyBlocked,
    onRun: (targets: Targets) => void go(targets),
  };
  const addStep = (m: string) => add({ kind: "module", module: m, quality: "quick" });
  // the Library's content takes STABLE handlers: it is a long list, and the canvas
  // re-renders on every change of the flow
  const readWords = () => add({ kind: "thing", thing: { text: "" } });
  const later = useRef({ addStep, putItem, readWords });
  later.current = { addStep, putItem, readWords };
  const onCatalogueAdd = useCallback((m: string) => {
    if (!frozenRef.current) later.current.addStep(m);
  }, []);
  // beside the Library's search: what okuro READS (a Thing) — a file of yours, or words
  const readers = useMemo(() => (
    <span className="slib-readers" inert={frozen}>
      <Button variant="outline" size="icon-sm" aria-label="Read a file" title="Read a file"
        onClick={() => picture.current?.click()}>
        <BookOpen />
      </Button>
      <Button variant="outline" size="icon-sm" aria-label="Read words" title="Read words"
        onClick={() => later.current.readWords()}>
        <Type />
      </Button>
    </span>
  ), [frozen]);
  const libraryPick = useMemo<LibraryPick>(() => ({
    drag: !frozen,
    onPick: (it) => {
      if (!frozenRef.current) later.current.putItem(it);
    },
    label: (it) => `Use ${it.name || "this item"}`,
    onSeen: seeItem,
  }), [frozen, seeItem]);
  // CO-PRESENCE: the Library's Steps tab is one group; each step's button is a member
  const { ref: coStepsRef } = useCopresenceTarget("ui:studio.add-step", "Add a step");

  const dragging = useMadeDragging();
  return (
    <StudioWorkspace
      libOpen={libOpen}
      onLibOpen={onLibOpen}
      dragging={dragging}
      navEnd={(
        <>
          <FullScreenToggle />
          <ShotsToggle open={shots.open} onToggle={() => shots.setOpen(!shots.open)} />
        </>
      )}
      flow={picker}
      run={<div inert={frozen}><RunAll {...runProps} /></div>}
      guide={(
        <>
          <NextLine text={nextText} className={GLASS} />
          <RunLine run={runner.run} working={working} onControl={onControl} />
          <WaitingChip count={waiting.length} first={firstWords} onGo={goWaiting} className={GLASS} />
          {notices}
          {problem && <p className={`sws-card text-warning ${GLASS}`} role="alert">{problem}</p>}
          {/* a step you removed, with its wires: one Undo, in the guide over the canvas */}
          {removed && !frozen ? (
            <div className={`sws-card sws-undo type-label ${GLASS}`} role="status">
              <span>{removedWords(removed, palette)}</span>
              <Button ref={coUndoRef} variant="ghost" size="sm" onClick={undoRemove}>Undo</Button>
            </div>
          ) : null}
        </>
      )}
      // an empty canvas: what you can make comes first, in the middle of it
      middle={doc.nodes.length === 0 ? <div inert={frozen}><GoalPicker palette={palette} onPick={pick} /></div> : null}
      tools={(
        <div className="sws-tools-group" inert={frozen}>
          <Button variant="outline" size="sm" title="Words" onClick={() => add({ kind: "prompt", text: "" })}>
            <Plus /> <span className="sws-label">Words</span>
          </Button>
          <Button variant="outline" size="sm" title="Picture or sound" onClick={() => add({ kind: "input", asset: null })}>
            <ImagePlus /> <span className="sws-label">Picture or sound</span>
          </Button>
          <label className="sws-verb sws-add-step text-fg-secondary">
            <Plus className="size-4" />
            <select
              aria-label="Add a step"
              className="sws-field sws-step-pick type-small"
              value=""
              onChange={(e) => {
                const m = e.currentTarget.value;
                if (m) addStep(m);
              }}
            >
              <option value="">Add a step…</option>
              {modules.map((p) => (
                <option key={p.module} value={p.module}>
                  {p.name} — {moduleWords(p)}{p.runnable
                    ? (p.readiness.news ? ` (${p.readiness.news.says})` : "")
                    : ` (${p.readiness.says})`}
                </option>
              ))}
            </select>
          </label>
          <RunBar {...runProps} next={next} selected={selected && moduleIds.includes(selected) ? selected : null} />
        </div>
      )}
      inspector={shots.open
        ? <ShotsPanel scope={scope} palette={palette} wanted={shots.wanted} onClose={() => shots.setOpen(false)} />
        : null}
      library={(
        <StudioLibrary
          open={libOpen}
          onClose={() => onLibOpen(false)}
          flowTools={flowTools}
          items={(
            <>
              <MadeLibrary scope={scope} label="From Made" hint="Drag onto the canvas or a step's slot."
                pick={libraryPick} actions={readers} active={libOpen} />
              <input ref={picture} type="file" accept={ACCEPT} hidden aria-label="A file to read"
                onChange={(e) => {
                  const f = e.currentTarget.files?.[0];
                  if (f) void upload(f);
                  e.currentTarget.value = "";
                }} />
            </>
          )}
          steps={(
            <div inert={frozen}>
              <StepCatalogue palette={modules} onAdd={onCatalogueAdd} stepsRef={coStepsRef} />
            </div>
          )}
          cast={(
            <div inert={frozen}>
              <CastStrip scope={scope} onPut={(asset) => {
                // a kept entry's main picture as a Thing: its item is known (or loads) under the same key
                const it = shown.current.get(asset) ?? qc.getQueryData<MadeItem>(["made", "item", asset]);
                if (it) addThingOf(it);
                else add({ kind: "thing", thing: { asset: { id: asset, name: "" } } });
              }} />
            </div>
          )}
        />
      )}
    >
      <MadeDragGhost hint="drop on the canvas" />
      <div ref={canvasBox} className="sws-flow" data-made-drop={THING_DROP}>
        <div className="fd-root" inert={frozen}>
          <div className="fd-wrap">
            <div className="fd-canvas">
              <StudioContext.Provider value={ctx}>
                <LensRoom.Provider value={room}>
                <DropLanding wiring={wiring} lit={dropLit}>
                <FlowCanvas
                  nodes={rfNodes}
                  edges={flowing(rfEdges, shows)}
                  nodeTypes={NODE_TYPES}
                  edgeTypes={EDGE_TYPES}
                  accent="var(--color-accent)"
                  isValidConnection={valid}
                  fitOnInit={false}
                  onFitView={() => fitFree()}
                  onMoveStart={(e) => {
                    // you panned or zoomed: the load's fit leaves the view to you
                    if (e) {
                      autoFit.current = false;
                      settleLeft.current = 0;
                      held.current = null;
                    }
                  }}
                  onNodesChange={(changes: NodeChange[]) => {
                    setRfNodes((cur) => applyNodeChanges(changes, cur));
                    const gone = changes.filter((c) => c.type === "remove").map((c) => c.id);
                    if (gone.length) removeNodes(gone);
                  }}
                  onEdgesChange={(changes: EdgeChange[]) => {
                    setRfEdges((cur) => applyEdgeChanges(changes, cur));
                    const gone = new Set(changes.filter((c) => c.type === "remove").map((c) => c.id));
                    if (gone.size) commit((d) => ({ ...d, edges: d.edges.filter((e) => !gone.has(e.id)) }));
                  }}
                  onConnect={(c: Connection) => {
                    if (isRoleSource(c.sourceHandle)) {
                      // a role edge: the Maker asks what it is used as
                      const e = chipWire(docRef.current, c);
                      if (e) give(e);
                      return;
                    }
                    if (!c.targetHandle || c.targetHandle === ROLES) return;
                    const w = { from: c.source, to: c.target, port: c.targetHandle };
                    const why = wireProblem(docRef.current, palette, w);
                    setProblem(why);
                    if (!why) commit((d) => wire(d, w));
                  }}
                  onNodesDelete={() => {}}
                  onNodeDragStop={(_e, node) => {
                    const moved = new Map<string, { x: number; y: number }>();
                    for (const n of rfNodes) if (n.dragging) moved.set(n.id, n.position);
                    moved.set(node.id, node.position);
                    commit((d) => ({
                      ...d,
                      nodes: d.nodes.map((n) => {
                        const p = moved.get(n.id);
                        return p ? { ...n, x: Math.round(p.x), y: Math.round(p.y) } : n;
                      }),
                    }));
                  }}
                  onNodeClick={(_e, node) => setSelected(node.id)}
                  onPaneClick={() => {
                    // the click that ends a wire's drag is not a click on the canvas
                    if (wireGesture.current) {
                      wireGesture.current = false;
                      return;
                    }
                    setProblem(null);
                    setSelected(null);
                  }}
                  onEdgeDoubleClick={() => {}}
                  onNodeDoubleClick={() => {}}
                />
                </DropLanding>
                </LensRoom.Provider>
              </StudioContext.Provider>
            </div>
          </div>
        </div>
        {outs ? <EdgeHints free={outs.free} counts={outs.n} onBring={bring} /> : null}
        {shield}
      </div>
    </StudioWorkspace>
  );
}

/** The flow list's cache entry — ONE PER SCOPE: an answer that lands late can
 *  only ever reach its own scope's list. */
const flowsKey = (scope: string) => ["studio", "flows", scope] as const;

interface Notice {
  text: string;
  warn: boolean;
}

/** A refusal waiting for the user's choice — saved elsewhere first
 *  (`conflict`) or an empty canvas over nodes (`empty`): the flow, and the
 *  server's copy (null = not read yet). */
interface Choice {
  kind: "conflict" | "empty";
  id: string;
  current: StoredFlow | null;
}

const GONE_WORDS = "That flow is gone: it was deleted somewhere else.";

/** A flow with nothing on it yet: its canvas asks "What do you want to make?". */
const emptyDoc = (): StudioDoc => ({ v: 1, nodes: [], edges: [] });

/** How often a locked canvas tries to open its flow again by itself. */
const REOPEN_MS = 10_000;

/** The router's navigator, as lib/leave-guard wraps it (BrowserRouter has no useBlocker). */
type Nav = { push: (...a: unknown[]) => void; replace: (...a: unknown[]) => void; go: (...a: unknown[]) => void };

/** A navigation that keeps the page on Studio (same path, same PRODUCE section) is no exit. */
function staysOnStudio(to: unknown): boolean {
  const here = new URL(window.location.href);
  let path = here.pathname;
  let search = "";
  if (typeof to === "string") {
    const u = new URL(to, here);
    path = u.pathname;
    search = u.search;
  } else if (to && typeof to === "object") {
    const t = to as { pathname?: string; search?: string };
    path = t.pathname || here.pathname;
    search = t.search ?? "";
  }
  return path === here.pathname && new URLSearchParams(search).get("view") === here.searchParams.get("view");
}

/** The open flow and its canvas generation (a new generation redraws it). */
interface Open extends OpenedFlow {
  gen: number;
  /** inside an isolation, normal okuro's flow: shown, never saved or run here — copied first;
   *  or a film's flow (`film`): changed only in Shots */
  readOnly?: boolean;
  /** the film this flow is made from (Film plan A2): read-only, changed in Shots */
  film?: FilmMark | null;
}

/** What a film's flow says on its shield (and to a verb that would run it here). */
export function filmWords(film: FilmMark): string {
  return `This flow is made from the film “${film.name ?? "without a name"}” — change it in Shots.`;
}

const READ_ONLY_WORDS = "This flow comes from normal okuro: it is read here and never changed. "
  + "Copy it into this mode to change or run it.";

/** The flows of the scope the page runs in: the bar, the notice line, and the
 *  canvas of the open flow, saved by version as it changes. */
function StudioFlows({ palette, scope, importable }: {
  palette: PaletteEntry[];
  scope: string;
  /** the scope is known (the extensions answered): this browser's B1 flow may move */
  importable: boolean;
}) {
  const qc = useQueryClient();
  const [moved, setMoved] = useState(!importable);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [choice, setChoice] = useState<Choice | null>(null);
  const [open, setOpen] = useState<Open | null>(null);
  const [save, setSave] = useState<{ state: SaveState; message?: string }>({ state: "saved" });
  const [working, setWorking] = useState(false);
  /** the Library beside the canvas (studio-desk): closed until asked, kept across flows */
  const [libOpen, setLibOpen] = useState(false);
  /** an exit waiting for the user's answer (leave()) */
  const [asking, setAsking] = useState<{ go: () => void | Promise<void> } | null>(null);
  /** an exit under way: a retired saver's "stopped" is not a lock */
  const [leaving, setLeaving] = useState(false);
  const saver = useRef<FlowSaver | null>(null);
  // a saver's answer that lands after this page went (a scope switch remounts it) writes nothing here
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const latest = useRef<StudioDoc | null>(null);
  const gen = useRef(0);
  const started = useRef(false);

  // the flow Studio B1 kept in this browser for THIS scope moves to the server once
  useEffect(() => {
    if (!importable) return undefined;
    let live = true;
    const same = scopeMark();
    void importBrowserFlow(scope).then((out) => {
      if (!live || !same()) return;
      if (out.kind === "imported") {
        setNotice({ warn: false, text: `Your flow from this browser is now kept in okuro, as “${out.flow.name}”. `
          + "The copy in this browser stays as it was." });
      } else if (out.kind === "refused") {
        setNotice({ warn: true, text: `The flow kept in this browser could not be moved into okuro: ${out.message}. `
          + "The copy in this browser stays." });
      } else if (out.kind === "failed") {
        setNotice({ warn: true, text: "The flow kept in this browser was not moved into okuro yet. "
          + "okuro tries again the next time you open Studio." });
      }
      setMoved(true);
    });
    return () => {
      live = false;
    };
  }, [importable, scope]);

  const FLOWS = useMemo(() => flowsKey(scope), [scope]);
  const list = useQuery({
    queryKey: FLOWS,
    queryFn: async () => {
      const same = scopeMark();
      const got = await studioFlowsApi.list();
      // a list read in another scope never fills this one
      if (!same()) throw new Error("the isolation scope changed while the flows were read");
      return got;
    },
    enabled: moved,
  });
  const flows = list.data ?? [];

  // after a refusal: what to show next (set below, once the functions it uses exist)
  const recoverRef = useRef<(r: FlowRefusal, id: string | null) => Promise<void>>(async () => undefined);

  /** Saved elsewhere first, or empty over nodes: keep the user's canvas and
   *  ask. The server's copy comes with the refusal, else it is read. */
  const ask = useCallback(async (
    kind: Choice["kind"], current: StoredFlow | null, id: string | null, s: FlowSaver,
  ) => {
    if (!id) return;
    let got = current;
    if (!got) {
      try {
        got = await studioFlowsApi.get(id);
      } catch (e) {
        if (refusalOf(e)?.kind === "gone") {
          setNotice({ warn: true, text: GONE_WORDS });
          await recoverRef.current({ kind: "gone" }, id);
          return;
        }
      }
    }
    if (saver.current === s) setChoice({ kind, id, current: got });
  }, []);

  /** Draw `o` and save its changes from now on (the flow shown before keeps its last change).
   *  `readOnly` (normal okuro's flow inside an isolation): drawn, never saved — no saver. */
  const show = useCallback((o: OpenedFlow, readOnly = false, film: FilmMark | null = null) => {
    const old = saver.current;
    if (old) void old.flush().finally(() => old.stop());
    if (readOnly) {
      saver.current = null;
      setChoice(null);
      latest.current = o.doc;
      gen.current += 1;
      setSave({ state: "saved" });
      setOpen({ ...o, gen: gen.current, readOnly: true, film });
      return;
    }
    const s: FlowSaver = new FlowSaver(studioFlowsApi, {
      state: (state, message) => {
        if (saver.current !== s) return;
        setSave({ state, message });
        // the empty question follows the canvas: nodes again lifted the hold, saving resumed
        if (state !== "conflict") setChoice((c) => (c?.kind === "empty" ? null : c));
      },
      saved: (f, created) => {
        // the list follows at once (a new flow first: the most recently changed) —
        // only this page's saver writes it (a retired one's answer is not this list's)
        if (!alive.current || saver.current !== s) return;
        qc.setQueryData<FlowSummary[]>(FLOWS, (cur) => (created
          ? [f, ...(cur ?? []).filter((x) => x.id !== f.id)]
          : cur?.map((x) => (x.id === f.id ? { ...x, ...f } : x))));
        if (saver.current === s) setOpen((cur) => (cur ? { ...cur, id: f.id, name: f.name, version: f.version } : cur));
        // a saved change can make a node's takes stale ("inputs changed")
        void qc.invalidateQueries({ queryKey: NODE_KEY(f.id) });
      },
      refused: (r) => {
        if (saver.current !== s) {
          // the flow the user just left
          setNotice({ warn: true, text: r.kind === "stale"
            ? "Your last change to the flow you left was not saved: it was saved somewhere else first."
            : r.kind === "empty"
              ? "Your last change to the flow you left was not saved: it would have emptied the flow."
              : refusalWords(r) });
          return;
        }
        if (r.kind === "stale" || r.kind === "empty") {
          void ask(r.kind === "stale" ? "conflict" : "empty", r.current, s.flowId, s);
          return;
        }
        setNotice({ warn: true, text: refusalWords(r) });
        void recoverRef.current(r, s.flowId);
      },
    }, o);
    saver.current = s;
    setChoice(null);
    latest.current = o.doc;
    gen.current += 1;
    setSave({ state: o.id ? "saved" : "draft" });
    setOpen({ ...o, gen: gen.current });
  }, [qc, ask, FLOWS]);

  /** Open a stored flow; true when it is shown. `quiet`: a retry that says nothing when it fails. */
  const openFlow = useCallback(async (id: string, quiet = false): Promise<boolean> => {
    try {
      const f = await studioFlowsApi.get(id);
      const doc = flowDoc(f.doc);
      if (!doc) {
        setNotice({ warn: true, text: "This flow cannot be drawn: what is stored is not a flow." });
        return false;
      }
      // a film's flow is read-only here: its Shots change it (the server refuses any other write)
      const film = filmOf(f.doc);
      show({ id: f.id, version: f.version, name: f.name, doc }, !!f.read_only || !!film, film);
      return true;
    } catch (e) {
      const r = refusalOf(e);
      if (r?.kind === "gone") {
        setNotice({ warn: true, text: GONE_WORDS });
        await recoverRef.current(r, id);
      } else if (!quiet) {
        setNotice({ warn: true, text: "okuro could not open this flow. Try again in a moment." });
      }
      return false;
    }
  }, [show]);

  useEffect(() => {
    recoverRef.current = async (r, id) => {
      // another isolation: the page follows the scope it runs in (lib/isolation-scope)
      if (r.kind === "scope") return;
      void qc.invalidateQueries({ queryKey: FLOWS });
      if (r.kind !== "gone") {
        // the server's copy, as the refusal carried it (else read it; normal
        // okuro's flow, read-only: opened again as it is)
        const current = r.kind === "readonly" || r.kind === "film" ? null : r.current;
        const doc = current ? flowDoc(current.doc) : null;
        if (current && doc) {
          show({ id: current.id, version: current.version, name: current.name, doc });
          return;
        }
        if (id) {
          await openFlow(id);
          return;
        }
      }
      // gone: the next flow of this scope there is, else a new draft
      const rest = (await studioFlowsApi.list().catch(() => [] as FlowSummary[]))
        .filter((f) => f.id !== id && !f.read_only && !f.from_film);
      if (rest[0]) await openFlow(rest[0].id);
      else show({ id: null, version: 0, name: "", doc: emptyDoc() });
    };
  }, [qc, show, openFlow, FLOWS]);

  // the first flow to show: the most recently changed one, else a new draft
  useEffect(() => {
    if (started.current || !list.data) return;
    started.current = true;
    // the scope's own flow; none = a new draft, as before — normal okuro's flows
    // (inside an isolation, read-only) wait in the picker
    const first = list.data.find((f) => !f.read_only && !f.from_film);
    if (first) void openFlow(first.id);
    else show({ id: null, version: 0, name: "", doc: emptyDoc() });
  }, [list.data, openFlow, show]);

  // a change waiting for its save is saved when the page goes or the tab closes
  useEffect(() => {
    const away = () => void saver.current?.flush(true);
    window.addEventListener("pagehide", away);
    return () => {
      window.removeEventListener("pagehide", away);
      void saver.current?.flush();
    };
  }, []);

  // the canvas's changes go to ITS saver only: a canvas being replaced never hands its doc to the next one
  const openGen = open?.gen;
  const onChange = useMemo(() => (doc: StudioDoc) => {
    if (openGen !== gen.current) return;
    latest.current = doc;
    saver.current?.change(doc);
  }, [openGen]);

  // ---- the ONE way out of a flow -----------------------------------------------------
  const choiceRef = useRef(choice);
  useEffect(() => {
    choiceRef.current = choice;
  });
  /** Leave the open flow by `go`: a plain waiting change is saved first; changes
   *  still not saved (held by a refusal, an empty canvas, a save that did not
   *  land, a choice open) make it ask instead. */
  const leave = useCallback(async (go: () => void | Promise<void>) => {
    const s = saver.current;
    if (s && !s.held && !s.isStopped) await s.flush();
    if (s && (s.unsaved || choiceRef.current)) {
      setAsking({ go });
      return;
    }
    setLeaving(true);
    try {
      await go();
    } finally {
      setLeaving(false);
    }
  }, []);
  const leaveRef = useRef(leave);

  /** "Save mine over it" from the leave question: true when the server has the canvas. */
  const keepMine = async (): Promise<boolean> => {
    const s = saver.current;
    if (!s || !open) return true;
    const doc = latest.current ?? open.doc;
    const c = choiceRef.current;
    if (c) {
      const version = await serverVersion(c);
      if (version === null) return false;
      setChoice(null);
      await s.saveOver(doc, version, { allowEmpty: c.kind === "empty" && !doc.nodes.length });
    } else if (s.state === "held") {
      await s.clear({ ...doc, nodes: [], edges: [] });
    } else {
      await s.flush();
    }
    return s.saved;
  };

  const answer = async (how: "keep" | "discard" | "stay") => {
    const exit = asking;
    if (!exit || how === "stay") {
      setAsking(null);
      return;
    }
    setWorking(true);
    try {
      if (how === "keep" && !(await keepMine())) {
        // not saved after all: stay; the panel above says what happened
        setAsking(null);
        return;
      }
      setLeaving(true);
      if (how === "discard") {
        saver.current?.stop();
        setChoice(null);
      }
      setAsking(null);
      await exit.go();
    } finally {
      setLeaving(false);
      setWorking(false);
    }
  };

  // leaving within the app (a PRODUCE section, another page) goes through the gate too
  const risky = !!choice || save.state === "conflict" || save.state === "held" || save.state === "failed";
  const pending = risky || save.state === "waiting" || save.state === "saving";
  const pendingRef = useRef(pending);
  useEffect(() => {
    pendingRef.current = pending;
    leaveRef.current = leave;
  });
  const nav = (useContext(UNSAFE_NavigationContext) as { navigator?: Nav } | null)?.navigator;
  useEffect(() => {
    if (!nav) return undefined;
    const original = { push: nav.push, replace: nav.replace, go: nav.go };
    const wrap = (key: keyof typeof original) => function wrapped(this: unknown, ...args: unknown[]) {
      const pass = () => original[key].apply(nav, args);
      if (!pendingRef.current || (key !== "go" && staysOnStudio(args[0]))) {
        pass();
        return;
      }
      void leaveRef.current(pass);
    };
    nav.push = wrap("push");
    nav.replace = wrap("replace");
    nav.go = wrap("go");
    return () => {
      nav.push = original.push;
      nav.replace = original.replace;
      nav.go = original.go;
    };
  }, [nav]);

  // closing or reloading the tab with changes not saved: the browser's own warning
  useEffect(() => {
    if (!risky) return undefined;
    const warn = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [risky]);

  // a saver that stopped (another isolation, the flow gone and not re-opened): the
  // canvas is locked, never "Saved" — and the flow is opened again by itself until it works
  const locked = save.state === "stopped" && !leaving && !!open;
  /** the leave question is about an empty canvas over a flow that has nodes */
  const emptyCase = choice?.kind !== "conflict" && (choice?.kind === "empty" || save.state === "held");
  const reopen = useCallback(async (quiet: boolean) => {
    if (!open) return;
    if (open.id) await openFlow(open.id, quiet);
    else show({ id: null, version: 0, name: "", doc: emptyDoc() });
  }, [open, openFlow, show]);
  useEffect(() => {
    if (!locked) return undefined;
    const t = window.setInterval(() => void reopen(true), REOPEN_MS);
    return () => window.clearInterval(t);
  }, [locked, reopen]);

  // the server runs the SAVED flow: a verb saves the canvas first (a draft is
  // stored by it), and never runs while a save waits for the user's choice
  const runner = useStudioRun(open?.id ?? null);
  /** why the open flow is not run here (read-only), else null */
  const readOnlyRef = useRef<string | null>(null);
  useEffect(() => {
    readOnlyRef.current = !open?.readOnly ? null : open.film ? filmWords(open.film) : READ_ONLY_WORDS;
  });
  const ready = useCallback(async (doc: StudioDoc): Promise<{ id: string } | { why: string }> => {
    if (readOnlyRef.current) return { why: readOnlyRef.current };
    const s = saver.current;
    if (!s) return { why: "The flow is still opening. Try again in a moment." };
    latest.current = doc;
    s.change(doc);
    await s.flush();
    if (s.saved && s.flowId) return { id: s.flowId };
    switch (s.state) {
      case "conflict": return { why: "Choose above what to keep first, then run." };
      case "held": return { why: "The canvas is empty: choose above what to keep first." };
      case "draft": return { why: "Add a step first." };
      case "stopped": return { why: "This flow is not saved here, so it is not run." };
      default: return { why: "The flow could not be saved, so it was not run. Try again in a moment." };
    }
  }, []);

  const newFlow = async () => {
    setWorking(true);
    try {
      // empty: the canvas asks "What do you want to make?"
      const doc = emptyDoc();
      const same = scopeMark();
      const f = await studioFlowsApi.create({ doc });
      // made in a scope this page no longer runs in: never shown here
      if (!same()) return;
      void qc.invalidateQueries({ queryKey: FLOWS });
      setNotice(null);
      show({ id: f.id, version: f.version, name: f.name, doc });
    } catch {
      setNotice({ warn: true, text: "okuro could not make a new flow. Try again in a moment." });
    } finally {
      setWorking(false);
    }
  };

  // "Copy into this mode": normal okuro's flow becomes a NEW flow of this scope, opened
  const copyIn = async () => {
    const id = open?.id;
    if (!id || !open?.readOnly) return;
    setWorking(true);
    try {
      const same = scopeMark();
      const f = await studioFlowsApi.copy(id);
      if (!same()) return;
      void qc.invalidateQueries({ queryKey: FLOWS });
      setNotice({ warn: false, text: `“${f.name}” is now your own flow here. The one in normal okuro stays as it was.` });
      await openFlow(f.id);
    } catch {
      setNotice({ warn: true, text: "okuro could not copy this flow. Try again in a moment." });
    } finally {
      setWorking(false);
    }
  };
  const { ref: coCopyRef } = useCopresenceTarget("ui:studio.flow-copy", "Copy into this mode");
  const { ref: coShotsRef } = useCopresenceTarget("ui:studio.flow-open-shots", "Open in Shots");

  const remove = async () => {
    const id = open?.id;
    if (!id) return;
    setWorking(true);
    try {
      await studioFlowsApi.remove(id);
    } catch (e) {
      if (refusalOf(e)?.kind !== "gone") {
        // not deleted: the flow stays open and its saver goes on saving
        setNotice({ warn: true, text: "okuro could not delete this flow. Try again in a moment." });
        setWorking(false);
        return;
      }
    }
    // deleted: only now does its saver stop
    setLeaving(true);
    saver.current?.stop();
    setNotice(null);
    try {
      await recoverRef.current({ kind: "gone" }, id);
    } finally {
      setLeaving(false);
      setWorking(false);
    }
  };

  const clear = () => {
    if (!open) return;
    const empty: StudioDoc = { ...(latest.current ?? open.doc), nodes: [], edges: [] };
    latest.current = empty;
    gen.current += 1;
    setOpen({ ...open, doc: empty, gen: gen.current });
    if (open.id) void saver.current?.clear(empty);
  };

  /** The version the server has for a choice: carried by the refusal, else read. */
  const serverVersion = async (c: Choice): Promise<number | null> => {
    if (c.current) return c.current.version;
    try {
      return (await studioFlowsApi.get(c.id)).version;
    } catch (e) {
      if (refusalOf(e)?.kind === "gone") {
        setChoice(null);
        setNotice({ warn: true, text: GONE_WORDS });
        await recoverRef.current({ kind: "gone" }, c.id);
      } else {
        setNotice({ warn: true, text: "okuro could not be reached. Try again in a moment." });
      }
      return null;
    }
  };

  // "Load the saved version" / "Restore the saved flow": the server's copy replaces the canvas
  const loadServer = () => {
    const c = choice;
    const id = c?.id ?? open?.id;
    if (!id) return;
    const doc = c?.current ? flowDoc(c.current.doc) : null;
    if (c?.current && doc) show({ id: c.current.id, version: c.current.version, name: c.current.name, doc });
    else void openFlow(id);
  };

  // "Save mine over it": the canvas as it is now, over the server's version
  // (another save first again: the choice comes back with the newer version)
  const saveMine = async () => {
    const c = choice;
    const s = saver.current;
    if (!c || !s || !open) return;
    const version = await serverVersion(c);
    if (version === null) return;
    setChoice(null);
    await s.saveOver(latest.current ?? open.doc, version);
  };

  // "Keep it empty": the EMPTY canvas saved over the flow's nodes, with allow_empty —
  // never a canvas that has nodes (the question is gone once nodes are back)
  const keepEmpty = async () => {
    const c = choice;
    const s = saver.current;
    const now = latest.current ?? open?.doc;
    if (!s || !open || !now || now.nodes.length) return;
    // held by the saver itself (no refusal): its own version is the server's
    const version = c ? await serverVersion(c) : null;
    if (c && version === null) return;
    const empty: StudioDoc = { ...now, nodes: [], edges: [] };
    setChoice(null);
    if (version === null) await s.clear(empty);
    else await s.saveOver(empty, version, { allowEmpty: true });
  };

  const rename = (name: string) => {
    if (!open || !latest.current) return;
    saver.current?.change(latest.current, name);
    setOpen({ ...open, name });
  };

  if (list.error) {
    return (
      <StudioWorkspace libOpen={false} onLibOpen={setLibOpen}>
        <div className="sws-loading space-y-2 text-base">
          <p className="text-error" role="alert">okuro could not load your flows.</p>
          <Button variant="outline" size="sm" className="text-base" onClick={() => void list.refetch()}>Try again</Button>
        </div>
      </StudioWorkspace>
    );
  }
  const notices = (
    <>
      {choice?.kind === "conflict" && (
        <div className={`sws-card space-y-2 text-base ${GLASS}`} role="alert" aria-label="Saved somewhere else">
          <p className="text-warning">{CONFLICT_WORDS}</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" className="text-base" onClick={loadServer}>
              Load the saved version
            </Button>
            <Button variant="outline" size="sm" className="text-base" onClick={() => void saveMine()}>
              Save mine over it
            </Button>
          </div>
        </div>
      )}
      {(choice?.kind === "empty" || (!choice && save.state === "held")) && (
        <div className={`sws-card space-y-2 text-base ${GLASS}`} role="alert" aria-label="The canvas is empty">
          <p className="text-warning">{EMPTY_WORDS}</p>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" className="text-base" onClick={loadServer}>
              Restore the saved flow
            </Button>
            <Button variant="outline" size="sm" className="text-base" onClick={() => void keepEmpty()}>
              Keep it empty
            </Button>
          </div>
        </div>
      )}
      {notice && (
        <div className={`sws-card flex items-start gap-2 text-base ${GLASS}`}>
          <p className={notice.warn ? "text-warning" : "text-fg-muted"} role={notice.warn ? "alert" : "status"}>
            {notice.text}
          </p>
          <Button variant="ghost" size="sm" className="text-base" onClick={() => setNotice(null)}>OK</Button>
        </div>
      )}
    </>
  );
  return (
    <>
      {open
        ? (
          <StudioInner key={open.gen} palette={palette} initial={open.doc} onChange={onChange}
            flowId={open.id} version={open.version} runner={runner} ready={ready} scope={scope}
            notices={notices}
            frozen={!!open.readOnly || locked}
            readOnly={!open.readOnly ? null : open.film ? "film" : "normal"}
            flows={flows}
            libOpen={libOpen}
            onLibOpen={setLibOpen}
            picker={(
              <StudioFlowPicker
                flows={flows}
                openId={open.id}
                save={save}
                working={working}
                readOnly={!!open.readOnly}
                readOnlyWords={open.film ? "Read-only · made in Shots" : undefined}
                onOpen={(id) => void leave(() => openFlow(id).then(() => undefined))}
              />
            )}
            flowTools={(
              <StudioFlowTools
                openId={open.id}
                name={open.name}
                working={working}
                readOnly={!!open.readOnly}
                onNew={() => void leave(newFlow)}
                onRename={rename}
                onClear={clear}
                onDelete={() => void remove()}
              />
            )}
            shield={(
              <>
                {open.readOnly && (
                  // the canvas stays in view; nothing on it can be changed here (it is inert:
                  // no pointer or keyboard Tab reaches an edit that could never be saved)
                  <div className="sws-shield absolute inset-0 z-10 flex items-start justify-center p-6"
                    role="region" aria-label="Read-only flow">
                    {open.film ? (
                      // a film's flow: its Shots change it, never the canvas (Film plan A2)
                      <div className="space-y-2 rounded-md border border-border-subtle bg-surface/95 p-3 text-base">
                        <p className="text-fg">{filmWords(open.film)}</p>
                        <Button ref={coShotsRef} variant="outline" size="sm" className="text-base"
                          onClick={() => openShots(open.film!.id)}>
                          Open in Shots
                        </Button>
                      </div>
                    ) : (
                      <div className="space-y-2 rounded-md border border-border-subtle bg-surface/95 p-3 text-base">
                        <p className="text-fg">{READ_ONLY_WORDS}</p>
                        <Button ref={coCopyRef} variant="outline" size="sm" className="text-base" disabled={working}
                          onClick={() => void copyIn()}>
                          Copy into this mode
                        </Button>
                      </div>
                    )}
                  </div>
                )}
                {locked && (
                  <div className="sws-shield absolute inset-0 z-10 flex items-start justify-center bg-surface/90 p-6"
                    role="alert" aria-label="Not saved">
                    <div className="space-y-2 text-base">
                      <p className="text-warning">
                        Not saved — this flow is locked, because okuro does not save it here any more.
                        okuro tries to open it again by itself.
                      </p>
                      <Button variant="outline" size="sm" className="text-base" onClick={() => void reopen(false)}>
                        Retry
                      </Button>
                    </div>
                  </div>
                )}
              </>
            )}
          />
        )
        : (
          <StudioWorkspace libOpen={false} onLibOpen={setLibOpen} guide={notices}>
            <p className="sws-loading text-base text-fg-muted">Loading your flows…</p>
          </StudioWorkspace>
        )}
      <LeaveDialog
        open={asking !== null}
        name={open?.name ?? ""}
        why={choice?.kind === "conflict"
          ? "This flow was saved somewhere else after you opened it, and your changes are not saved yet."
          : emptyCase
            ? "The canvas is empty, but the saved flow has nodes, so nothing was saved yet."
            : "okuro could not save them yet."}
        // keeping an empty canvas empties the saved flow: the button says so (S1-e review)
        keepLabel={emptyCase ? "Keep it empty" : "Save mine over it"}
        working={working}
        onKeep={() => void answer("keep")}
        onDiscard={() => void answer("discard")}
        onStay={() => void answer("stay")}
      />
    </>
  );
}

/** PRODUCE · Studio. Waits for the Modules and the scope, then draws the flows.
 *  NEVER while the scope is unknown (S1-e review, root cause): when the
 *  extensions call fails, the page would write with no X-Okuro-Scope stamp and
 *  the server would pick the scope — so it says plainly that it cannot tell,
 *  offers Try again, and nothing is read, drawn or written until it can. */
export function StudioTab() {
  // Full screen is the shell's (the chrome switch): Esc and leaving Studio give it back
  useFullScreenExit();
  const stateQ = useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, refetchInterval: 30_000 });
  const ext = useExtensionsUi();
  const scope = (ext.data?.switches ?? []).filter((s) => s.on).map((s) => s.id).sort().join("+") || "base";
  const palette = useMemo(() => paletteOf(stateQ.data?.abilities ?? []), [stateQ.data]);
  // the workspace shows from the first paint, so nothing jumps when the flow arrives
  const frame = (body: ReactNode) => (
    <StudioWorkspace libOpen={false} onLibOpen={() => undefined}>
      <div className="sws-loading space-y-2 text-base">{body}</div>
    </StudioWorkspace>
  );
  if (stateQ.isLoading || ext.isLoading) return frame(<p className="text-fg-muted">Loading the Modules…</p>);
  if (stateQ.error) {
    return frame(<p className="text-error" role="alert">okuro could not read the Modules. Try again in a moment.</p>);
  }
  if (!ext.data) {
    return frame(
      <>
        <p className="text-error" role="alert">
          okuro could not tell which isolation this page runs in, so Studio stays closed — nothing is shown or saved
          until it can.
        </p>
        <Button variant="outline" size="sm" className="text-base" disabled={ext.isFetching}
          onClick={() => void ext.refetch()}>
          Try again
        </Button>
      </>,
    );
  }
  return (
    <ReactFlowProvider>
      {/* another extension state is another set of flows: a fresh store for it;
          its readers are kept ready while Studio is shown (Studio speed) */}
      <ReaderWarmProvider key={scope}>
        <StudioFlows key={scope} palette={palette} scope={scope} importable />
      </ReaderWarmProvider>
    </ReactFlowProvider>
  );
}
