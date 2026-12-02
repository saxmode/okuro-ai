// <!-- AGENT_HEADER
// role: code
// purpose: The Prompt Sets canvas's half of the shared node seam (plan
//   98062cf7 Screen 2, P7; owner decision a143b4fd: a toggle inside Make).
//   (1) setNodeView — the NodeViewConfig that makes the ONE shared node
//   (components/graph FlowNode) draw a list, an AI list, the Prompt with one
//   "data" input port per set (each port a keyboard target that opens the
//   set's rule), the model, and the Made group. (2) toFlow / graphOfFlow — a
//   SetGraph (lib/prompt-sets-graph, the single mapping) as the canvas's nodes
//   and edges, and back. (3) The canvas's own edits on a SetGraph: move nodes,
//   put a list on the canvas, take a placed list off; wireOf reads a drawn
//   wire as "this set reads that list" (the edit itself is lib/prompt-sets
//   bindList, the field's). Positions are view state: only a moved or placed
//   node has one, in Prompt.layout.nodes (P4 D17); a derived position is
//   never written. A list node shows its name, its size and a FEW items —
//   never one node per item. A list that was DELETED (ctx.gone; owner
//   2026-10-19 "B: Prompts never block") says so and carries the sets that
//   read it, so the node can offer each a way out. Nothing here names a
//   Module, a model or a list.
// index: CanvasList | CanvasKind | CanvasNodeData | CanvasContext | READ_ONLY_TEXT |
//   canvasLists | originWords | MADE_NODE |
//   LIST_PREVIEW | GRID | listInfo | toFlow | graphOfFlow | moveNodes |
//   placeList | removeList | wireOf | unplug | placeAt | settle | portName | setNodeView
// AGENT_HEADER_END -->
import type { ReactNode } from "react";
import type { Edge, Node } from "@xyflow/react";
import {
  NODE_VIEW_FLOW, type NodeBadge, type NodeDataLike, type NodeViewConfig,
} from "@/components/graph/nodes";
import type { PromptListBody, PromptListRecord, PromptModel } from "@/lib/make-api";
import { LIST_DELETED, ruleWords } from "@/lib/make-words";
import { setOrder, setSlot } from "@/lib/prompt-sets";
import {
  MODEL_NODE, PROMPT_NODE, listNodeId,
  type GraphPort, type ListInfo, type ListNode, type SetGraph, type XY,
} from "@/lib/prompt-sets-graph";
import { LIST_ORIGIN } from "./lists-query";
import { fieldLists, type SetsState } from "./prompt-field";

/** A list as the canvas shows it: the library's (with what wrote an AI list) or a draft. */
export interface CanvasList {
  name: string;
  items: readonly string[];
  origin: "yours" | "ai" | "made" | "draft";
  /** an AI list said "Looks right" to (always true for the others) */
  checked: boolean;
  /** AI lists: what the person asked for, how many, how many came back */
  request?: string | null;
  asked?: number | null;
  got?: number | null;
}

export type CanvasKind = "list" | "ai-list" | "prompt" | "model" | "made";

/** One piece of the Prompt's words on its node: words, or a set by name. */
export interface WordPiece {
  text: string;
  /** the set's palette slot, when the piece is a set */
  slot?: string;
}

/** A set's port: its name, the list it reads, its rule in the chip's words. */
export interface PortInfo {
  name: string;
  list: string;
  rule: string;
}

/** What one canvas node carries: the shared node's slots, plus per kind what
 *  its body shows. View state only — never written back as is. */
export interface CanvasNodeData extends NodeDataLike {
  kind: CanvasKind;
  chip: string;
  title: string;
  /** the header's paint: a palette slot or a role token, never a literal */
  paint: string;
  ports: GraphPort[];
  /** a stored position (Prompt.layout.nodes): only these are written back */
  placed: boolean;
  readOnly: boolean;
  // list · ai-list
  listId?: string;
  size?: number;
  origin?: CanvasList["origin"] | null;
  preview?: string[];
  more?: number;
  used?: boolean;
  /** its list was deleted: the sets that read it (each offered a way out) */
  lost?: { id: string; name: string }[];
  checked?: boolean;
  request?: string | null;
  asked?: number | null;
  got?: number | null;
  // prompt
  words?: WordPiece[];
  portInfo?: Record<string, PortInfo>;
  openPort?: string | null;
  // model
  quality?: string | null;
  count?: string | null;
  pick?: { text: string; muted: boolean } | null;
  /** model chips: the names of the chips on in the Make box (read-only here) */
  models?: string[];
  // made
  runId?: string;
}

/** What the canvas knows besides the Prompt — read, never stored. */
export interface CanvasContext {
  lists: Record<string, CanvasList>;
  /** the chosen Module's name (data, never a name in code) */
  moduleName: string | null;
  /** the exact count, in the result's noun ("30 pictures") */
  count: string | null;
  /** the model shelf's pick line, when asked */
  pick: { text: string; muted: boolean } | null;
  /** model chips on in the Make box, by name; none = the pick line shows */
  models?: string[];
  /** a run said yes to from this box: its Made group */
  runId: string | null;
  openPort: string | null;
  readOnly: boolean;
  /** ids of lists that were deleted */
  gone?: ReadonlySet<string>;
}

/** The narrow screen's one sentence: the canvas shows, the words edit. */
export const READ_ONLY_TEXT = "On a small screen the canvas only shows the Prompt — change it in the words.";

/** The lists the canvas reads: the field's (library + drafts), plus what wrote an AI list. */
export function canvasLists(library: PromptListRecord[], drafts: SetsState["drafts"]): Record<string, CanvasList> {
  const field = fieldLists(library, drafts);
  const rec = new Map(library.map((l) => [l.id, l]));
  return Object.fromEntries(Object.entries(field).map(([id, f]) => {
    const r = rec.get(id);
    return [id, {
      name: f.name, items: f.items, origin: f.origin, checked: f.checked,
      request: r?.request ?? null, asked: r?.asked ?? null, got: r?.got ?? null,
    }];
  }));
}

/** The Made group's node: view only, never part of the Prompt. */
export const MADE_NODE = "made";
/** How many items a list node shows — a 100-item list stays one small node. */
export const LIST_PREVIEW = 3;
/** Where a node with no stored position is drawn: columns (a node is at most
 *  300 px wide), lists stacked by their height with a gap. */
export const GRID = { list: 0, prompt: 340, model: 680, made: 1020, gap: 28 } as const;

/** A list node's height before the canvas measures it (MEASURED in Chromium at
 *  1440: a list with three items and "… and N more" 159 px, an unchecked AI
 *  list 284 px) — enough that derived positions never overlap. */
function listHeight(previewed: number, more: boolean, ai: boolean, checked: boolean): number {
  return 96 + 16 * previewed + (more ? 16 : 0) + (ai ? 36 + (checked ? 0 : 92) : 0);
}

/** A deleted list's node: the sentence and two buttons per set reading it
 *  (MEASURED in Chromium at 1440: one set 153 px, two 236, three 319). */
function lostHeight(sets: number): number {
  return 70 + 83 * Math.max(1, sets);
}

const OUT: GraphPort = { id: "out", label: "", t: "data", dir: "out" };
const IN: GraphPort = { id: "in", label: "", t: "data", dir: "in" };
const UNUSED_PAINT = "var(--color-foreground-tertiary)";

const isList = (n: { type: string }) => n.type === "list" || n.type === "ai-list";
const count = (n: number) => `${n} ${n === 1 ? "item" : "items"}`;

/** The lists as promptToGraph decorates its list nodes. A draft is the
 *  person's own words, so it reads as "yours" there. */
export function listInfo(lists: Record<string, CanvasList>): Record<string, ListInfo> {
  return Object.fromEntries(Object.entries(lists).map(([id, l]) => [id, {
    name: l.name, size: l.items.length, origin: l.origin === "draft" ? "yours" : l.origin,
    asked: l.asked ?? null, got: l.got ?? null, checked: l.checked,
  }]));
}

/** "subject · Night animals · every · 10 — change the rule": a port's name,
 *  the same words a chip has. */
export function portName(p: PortInfo): string {
  return `${p.name} · ${p.list} · ${p.rule} — change the rule`;
}

/** Where a list came from, in the words every list surface uses. */
export function originWords(o: CanvasList["origin"] | null | undefined): string {
  if (o === "draft") return "not in your lists yet";
  return o ? LIST_ORIGIN[o] ?? o : "a list that is not there";
}

/** The SetGraph as the canvas draws it: one node per graph node (lists,
 *  the Prompt, the model) plus the Made group once a run exists; positions
 *  stored, else derived from GRID; every wire is the Prompt's, so none can be
 *  deleted or selected on its own. */
export function toFlow(graph: SetGraph, prompt: PromptModel, ctx: CanvasContext): {
  nodes: Node<CanvasNodeData>[];
  edges: Edge[];
} {
  const order = setOrder(prompt);
  // lists in the order of the words (a list no set reads after them), so the
  // wires to the Prompt's ports do not cross and Tab reads as the words do
  const rank = (listId: string) => {
    const i = order.findIndex((s) => s.list === listId);
    return i < 0 ? order.length : i;
  };
  const listsOf = (graph.nodes.filter(isList) as ListNode[])
    .map((n, i) => ({ n, i }))
    .sort((a, b) => rank(a.n.data.list) - rank(b.n.data.list) || a.i - b.i)
    .map((x) => x.n);
  const firstSet = (listId: string) => order.find((s) => s.list === listId);
  let stack = 0;
  const edit = !ctx.readOnly;
  const nodes: Node<CanvasNodeData>[] = [];
  let modelAt: XY | null = null;

  listsOf.forEach((n) => {
    const L = ctx.lists[n.data.list];
    const feeds = firstSet(n.data.list);
    const items = L?.items ?? [];
    const ai = n.type === "ai-list";
    const checked = L ? L.checked : true;
    const lost = ctx.gone?.has(n.data.list)
      ? order.filter((s) => s.list === n.data.list).map((s) => ({ id: s.id, name: s.name }))
      : null;
    const name = lost ? "deleted list" : L?.name ?? n.data.info?.name ?? "a list that is not there";
    const at = n.position ?? { x: GRID.list, y: stack };
    stack += (lost
      ? lostHeight(lost.length)
      : listHeight(Math.min(items.length, LIST_PREVIEW), items.length > LIST_PREVIEW, ai, checked)) + GRID.gap;
    const placed = !!n.position;
    nodes.push({
      id: n.id,
      type: n.type,
      position: { ...at },
      ariaLabel: lost
        ? `List deleted · ${LIST_DELETED}`
        : ai
          ? `AI list ${name} · ${count(items.length)}${L?.asked != null ? ` · asked ${L.asked}, got ${L.got ?? 0}` : ""}${checked ? "" : " · not checked yet"}`
          : `List ${name} · ${count(items.length)}${feeds ? "" : " · not used"}`,
      draggable: edit,
      connectable: edit,
      deletable: edit && !feeds && placed,
      data: {
        kind: n.type, chip: ai ? "AI list" : "list", title: name,
        paint: lost || (ai && !checked) ? "var(--color-warning)" : feeds ? `var(--${setSlot(prompt, feeds.id)})` : UNUSED_PAINT,
        ports: [OUT], placed, readOnly: ctx.readOnly,
        listId: n.data.list, size: items.length, origin: L?.origin ?? null,
        preview: items.slice(0, LIST_PREVIEW), more: Math.max(0, items.length - LIST_PREVIEW),
        used: !!feeds, checked, request: L?.request ?? null, asked: L?.asked ?? null, got: L?.got ?? null,
        ...(lost ? { lost } : {}),
      },
    });
  });

  // the Prompt and the model sit level with the middle of the lists
  const mid = Math.max(0, Math.round((stack - GRID.gap) / 2) - 80);
  const pn = graph.nodes.find((n) => n.id === PROMPT_NODE);
  if (pn && pn.type === "prompt") {
    const byId = new Map(prompt.sets.map((s) => [s.id, s]));
    const word = new Map(order.map((s, i) => [s.id, i]));
    const portInfo: Record<string, PortInfo> = {};
    // the set ports in the order of the words (display only: the stored
    // order of the sets is the mapping's, and it is not touched)
    const shown = [
      ...pn.data.ports.filter((x) => x.dir === "in")
        .sort((a, b) => (word.get(a.id) ?? order.length) - (word.get(b.id) ?? order.length)),
      ...pn.data.ports.filter((x) => x.dir !== "in"),
    ];
    const ports = shown.map((port): GraphPort => {
      const s = port.dir === "in" ? byId.get(port.id) : undefined;
      if (!s) return { ...port };
      const L = ctx.lists[s.list];
      const rule = ruleWords(s.rule, s.n, L?.items.length ?? 0, s.fixed);
      portInfo[s.id] = {
        name: s.name, list: ctx.gone?.has(s.list) ? LIST_DELETED : L?.name ?? "a list that is not there", rule,
      };
      return { ...port, label: `${s.name} · ${rule}` };
    });
    const words: WordPiece[] = prompt.segments.map((seg) => {
      if (seg.set === undefined) return { text: seg.text };
      const s = byId.get(seg.set);
      return { text: s ? s.name : "", slot: s ? setSlot(prompt, s.id) : undefined };
    });
    const at = pn.position ?? { x: GRID.prompt, y: mid };
    nodes.push({
      id: PROMPT_NODE, type: "prompt", position: { ...at },
      ariaLabel: `Prompt: ${words.map((w) => (w.slot ? `[${w.text}]` : w.text)).join("")}`,
      draggable: edit, connectable: edit, deletable: false,
      data: {
        kind: "prompt", chip: "Prompt", title: prompt.name || "Your words", paint: "var(--color-accent)",
        ports, placed: !!pn.position, readOnly: ctx.readOnly, words, portInfo, openPort: ctx.openPort,
      },
    });
  }

  const mn = graph.nodes.find((n) => n.id === MODEL_NODE);
  const made = !!ctx.runId && !!mn;
  if (mn && mn.type === "model") {
    const at = mn.position ?? { x: GRID.model, y: mid };
    modelAt = at;
    const name = ctx.moduleName ?? mn.data.module;
    nodes.push({
      id: MODEL_NODE, type: "model", position: { ...at },
      ariaLabel: `Model: ${name}${mn.data.quality ? ` · ${mn.data.quality}` : ""}${ctx.count ? ` · ${ctx.count}` : ""}`,
      draggable: edit, connectable: false, deletable: false,
      data: {
        kind: "model", chip: "model", title: name, paint: "var(--color-info)",
        ports: made ? [IN, OUT] : [IN], placed: !!mn.position, readOnly: ctx.readOnly,
        quality: mn.data.quality, count: ctx.count, pick: ctx.pick,
        ...(ctx.models?.length ? { models: ctx.models } : {}),
      },
    });
  }
  if (made && modelAt && ctx.runId) {
    nodes.push({
      id: MADE_NODE, type: "made", position: { x: modelAt.x + (GRID.made - GRID.model), y: modelAt.y },
      ariaLabel: "Made group of this run",
      draggable: false, connectable: false, deletable: false,
      data: {
        kind: "made", chip: "Made", title: "Made group", paint: "var(--color-success)",
        ports: [IN], placed: false, readOnly: ctx.readOnly, runId: ctx.runId,
      },
    });
  }

  const wire = { type: "set", deletable: false, focusable: false, selectable: false } as const;
  const edges: Edge[] = graph.edges.map((e) => ({ ...e, ...wire }));
  if (made) {
    edges.push({ id: `${MODEL_NODE}->${MADE_NODE}`, source: MODEL_NODE, sourceHandle: "out",
      target: MADE_NODE, targetHandle: "in", ...wire });
  }
  return { nodes, edges };
}

/** The canvas's nodes back as the graph: the positions of the PLACED nodes
 *  (as the canvas holds them now); a derived position is never written, so a
 *  graph drawn and read back is the same graph. */
export function graphOfFlow(graph: SetGraph, nodes: readonly Node[]): SetGraph {
  const at = new Map(nodes.filter((n) => (n.data as CanvasNodeData).placed).map((n) => [n.id, n.position]));
  return {
    ...graph,
    nodes: graph.nodes.map((n) => {
      const p = at.get(n.id);
      return p ? { ...n, position: { x: p.x, y: p.y } } : n;
    }),
  };
}

/** A move on the canvas: these nodes at these positions (whole pixels). */
export function moveNodes(graph: SetGraph, to: Record<string, XY>): SetGraph {
  return {
    ...graph,
    nodes: graph.nodes.map((n) => {
      const p = to[n.id];
      return p ? { ...n, position: { x: Math.round(p.x), y: Math.round(p.y) } } : n;
    }),
  };
}

/** A library list put on the canvas, wired to nothing yet. Its place in the
 *  layout is what keeps it there (promptToGraph reads `list:<id>` back). */
export function placeList(graph: SetGraph, listId: string, info: ListInfo | null, at: XY): SetGraph {
  const id = listNodeId(listId);
  if (graph.nodes.some((n) => n.id === id)) return graph;
  const node: ListNode = {
    id, type: info?.origin === "ai" ? "ai-list" : "list",
    position: { x: Math.round(at.x), y: Math.round(at.y) },
    data: { list: listId, info, ports: [{ ...OUT }] },
  };
  const i = graph.nodes.findIndex((n) => !isList(n));
  const nodes = i < 0 ? [...graph.nodes, node] : [...graph.nodes.slice(0, i), node, ...graph.nodes.slice(i)];
  return { ...graph, nodes };
}

/** A placed list no set reads, taken off the canvas. A list a set reads
 *  stays: the set needs it (a set leaves in the words, never here). */
export function removeList(graph: SetGraph, nodeId: string): SetGraph {
  if (graph.edges.some((e) => e.source === nodeId)) return graph;
  return { ...graph, nodes: graph.nodes.filter((n) => n.id !== nodeId || !isList(n)) };
}

/** A wire drawn on the canvas as an edit: a list's output onto one of the
 *  Prompt's set ports = that set reads that list. Any other wire is no edit. */
export function wireOf(
  graph: SetGraph,
  c: { source: string | null; target: string | null; targetHandle?: string | null },
): { set: string; list: string } | null {
  const src = graph.nodes.find((n) => n.id === c.source);
  const tgt = graph.nodes.find((n) => n.id === c.target);
  if (!src || !isList(src) || !tgt || tgt.type !== "prompt" || !c.targetHandle) return null;
  if (!tgt.data.ports.some((p) => p.dir === "in" && p.id === c.targetHandle)) return null;
  return { set: c.targetHandle, list: (src as ListNode).data.list };
}

/** Before a wire points `setId` at another list: the list it reads now stays
 *  on the canvas where it is drawn, unwired, when no other set reads it — a
 *  list unplugged on the canvas does not vanish from it. */
export function unplug(graph: SetGraph, nodes: readonly Node[], setId: string): SetGraph {
  const wire = graph.edges.find((e) => e.target === PROMPT_NODE && e.targetHandle === setId);
  if (!wire || graph.edges.some((e) => e !== wire && e.source === wire.source)) return graph;
  const here = nodes.find((n) => n.id === wire.source);
  return here ? moveNodes(graph, { [here.id]: here.position }) : graph;
}

/** Where a list put on the canvas goes: under the lowest list, in their column. */
export function placeAt(nodes: readonly Node[]): XY {
  const lists = nodes.filter((n) => isList({ type: String(n.type) }));
  if (!lists.length) return { x: GRID.list, y: 0 };
  return {
    x: Math.min(...lists.map((n) => n.position.x)),
    y: Math.max(...lists.map((n) => n.position.y + (n.measured?.height ?? listHeight(LIST_PREVIEW, true, false, true)))) + GRID.gap,
  };
}

/** After a canvas edit, as after a field edit: a draft list no set reads any
 *  more goes, and so does its place on the canvas. */
export function settle(
  prompt: PromptModel,
  drafts: Record<string, PromptListBody>,
): { prompt: PromptModel; drafts: Record<string, PromptListBody> } {
  const used = new Set(prompt.sets.map((s) => s.list));
  const gone = Object.keys(drafts).filter((id) => !used.has(id));
  if (!gone.length) return { prompt, drafts };
  const kept = Object.fromEntries(Object.entries(drafts).filter(([id]) => used.has(id)));
  const nodes = prompt.layout.nodes;
  if (!nodes || typeof nodes !== "object") return { prompt, drafts: kept };
  const at = { ...(nodes as Record<string, XY>) };
  for (const id of gone) delete at[listNodeId(id)];
  return { prompt: { ...prompt, layout: { ...prompt.layout, nodes: at } }, drafts: kept };
}

function badgesOf(d: CanvasNodeData): NodeBadge[] {
  if (d.kind === "list" || d.kind === "ai-list") {
    const out: NodeBadge[] = [];
    if (d.origin === "draft") {
      out.push({ key: "draft", text: "not kept yet",
        title: "made from your words — Keep in your lists keeps it" });
    }
    if (d.kind === "ai-list" && !d.checked) {
      out.push({ key: "check", text: "not checked", className: "bad",
        title: "nothing runs with it until you say it looks right" });
    }
    if (!d.used) out.push({ key: "free", text: "not used", title: "no set reads this list" });
    return out;
  }
  return [];
}

/** The canvas's view of the ONE shared node. `body` draws each node's body
 *  (the canvas renders it; React lives there, this file stays data). Read
 *  only: the same nodes, no port opens a rule. */
export function setNodeView(o: { readOnly: boolean; body: (d: CanvasNodeData) => ReactNode }): NodeViewConfig {
  return {
    ...NODE_VIEW_FLOW,
    id: "prompt-sets",
    // nothing is typed on a node: the rule panel and the words edit the Prompt
    editable: [],
    colorOf: (d) => (d as CanvasNodeData).paint,
    fields: { chip: "chip", title: "title", sub: (d) => o.body(d as CanvasNodeData) },
    ports: "data",
    portOpen: o.readOnly ? null : (d, port) => {
      const c = d as CanvasNodeData;
      const info = c.kind === "prompt" && port.dir === "in" ? c.portInfo?.[port.id] : undefined;
      return info ? { name: portName(info), expanded: c.openPort === port.id } : null;
    },
    // an empty port here adds no node: a set is made in the words
    portAdd: false,
    badges: (d) => badgesOf(d as CanvasNodeData),
    headerRight: null,
    minW: 220,
    minH: 72,
    maxW: 300,
    subClamp: null,
    emptyTitle: { text: "—" },
    emptySub: null,
  };
}
