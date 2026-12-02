// <!-- AGENT_HEADER
// role: code
// purpose: okuro Studio — what each node SHOWS, drawn from the server's contract
//   (Studio rebuild slice S1): the flow doc v2 (lib/studio-contract: one node
//   shape, one wire shape), the KINDS TABLE (GET /api/make/studio/kinds: per
//   MODEL the inputs it takes, owner Q6 A) and a node's request preview (GET
//   …/nodes/{n}/request: needs, refused, unused). The page keeps no rule of
//   its own about what a maker takes or what fits: an input's dots are its
//   model's, and a connection lands only where the input `accepts` what the
//   output carries. A property input exists only where the model takes the
//   property itself; else a property goes into Text as its own line (D1 A),
//   which the Text input accepts. A wire into an input the chosen model does not
//   take stays, its dot dimmed: "Not used by <model>" (Q6 A). Pure functions,
//   no React: the page draws what these return.
//   Kept from the node design (owner answers 2026-11-21 … 11-24): Combine's
//   numbered inputs grow as you connect; a source has outputs only (Q15 A);
//   his edit of a property lives on the source's property (Q7 C, point 5b); a
//   property he typed is an output of its own (Q10 B); the one connect resolver
//   (O1, N5); the step-aside of a task; an undo step is an edit; a busy card is
//   never "no model" (U1).
//   QUALITY (owner 2026-11-25, look 0A): the flow's Quick | Best and, per maker,
//   its own — the menu beside its model says "Flow (Quick)" · "Quick" · "Best"
//   and what Best changes for that model (the kinds table's `best`).
// AGENT_HEADER_END -->
import type { MakeAbility } from "@/lib/make-api";
import { ENGINE_WORDS, readinessOf } from "@/lib/readiness";
import {
  ITEM, OWN, WRITTEN, findKind, findModel, flowQuality, inputOf, outputsOf, ownQuality, qualityOf, wireId,
  type ItemType, type Kind, type KindInput, type KindModel, type KindsTable, type Quality, type StudioDoc2, type StudioNode2,
  type Wire, type WireType,
} from "@/lib/studio-contract";
import type { Reading } from "@/lib/studio-reader-api";
import type { FlowRun } from "@/lib/studio-runs-api";
import type { MediaChoice, MediaKind, MediaNodeData, MediaPort, MediaState } from "@/components/graph/nodes";

/** The words for a kind with nothing to run on (the server's studio_kinds.NO_MODEL). */
export const NO_MODEL = "No model for this yet";

// ---- types and colours ------------------------------------------------------------
/** Made's medium → the type a wire carries. */
export function mediumType(media: string | null | undefined): ItemType {
  if (media === "video") return "film";
  if (media === "audio") return "sound";
  if (media === "text" || media === "3d" || media === "mask" || media === "depth") return media;
  return "image";
}
/** A type → Made's medium (the Library shelf that holds it). */
export function typeMedium(t: string | null | undefined): string {
  return t === "film" ? "video" : t === "sound" ? "audio" : t ?? "image";
}
/** A type → its colour in the media set: a mask or a depth map is a picture (Q8 A), his own word is words (Q10 B). */
export function colourOf(t: WireType | string | null | undefined): MediaKind {
  if (t === "mask" || t === "depth" || !t) return "image";
  if (t === OWN) return "text";
  return t as MediaKind;
}
/** A type in a sentence (the server's studio_request.TYPE_WORDS). */
export const TYPE_WORDS: Readonly<Record<string, string>> = {
  image: "a picture", film: "a film", sound: "a sound", text: "words", "3d": "a 3D object", mask: "a mask",
  depth: "a depth map", character: "a character", clothing: "clothing", lighting: "lighting", scene: "a scene",
  angle: "an angle", motion: "motion", own: "a property you added",
};
function words(types: readonly string[]): string {
  const said = [...new Set(types)].map((t) => TYPE_WORDS[t] ?? t);
  return said.length === 1 ? said[0]! : `${said.slice(0, -1).join(", ")} or ${said[said.length - 1]}`;
}

/** A node that makes something: every kind but a source — and a Text node only with a
 *  rewrite model chosen (OWNER FIX 3); "Written by you" (its default) is words only. */
export const isMaker = (n: Pick<StudioNode2, "kind" | "model">) =>
  n.kind !== "source" && (n.kind !== "text" || (!!n.model && n.model !== WRITTEN));

// ---- a node's model ------------------------------------------------------------------
/** A node's model; a Text node with none is "Written by you" (its default). */
export const modelOf = (t: KindsTable | undefined, n: StudioNode2): KindModel | undefined =>
  findModel(t, n.kind, n.model ?? (n.kind === "text" ? WRITTEN : undefined));

/** A model waiting for room on the graphics card, as a node says it (the server's engine word). */
const WAITING_WORD = ENGINE_WORDS.waiting ?? "waiting for the graphics card";
const WAITING = WAITING_WORD.charAt(0).toUpperCase() + WAITING_WORD.slice(1);

/** A kind's models as its list shows them: the ready ones, then those waiting for the card (pickable too). */
export function listedModels(kind: Kind | undefined): { id: string; name: string; note?: string }[] {
  return (kind?.models ?? []).map((m) => (m.waiting ? { id: m.id, name: m.name, note: WAITING_WORD } : { id: m.id, name: m.name }));
}

/** Whether a maker can make now, whether it can be put on the canvas, and why not. */
export interface Availability { ready: boolean; addable: boolean; says: string | null }

/** Can this maker make now — and if not, WHY, in the server's ONE readiness truth (its
 *  model's Module in GET /api/make, lib/readiness): no model, its model waits for the
 *  graphics card (busy is never "no model", U1), getting ready … */
export function availability(kind: Kind | undefined, model: KindModel | undefined, ab: MakeAbility | undefined): Availability {
  const addable = !!kind?.models.length;
  if (!kind || !addable) return { ready: false, addable, says: kind?.says ?? NO_MODEL };
  if (!model) return { ready: false, addable, says: "Pick a model" };
  if (model.waiting) return { ready: false, addable, says: WAITING };
  if (!ab || ab.runnable) return { ready: true, addable, says: null };
  const r = readinessOf(ab);
  return { ready: false, addable, says: (r.state !== "ready" && r.says) || NO_MODEL };
}

// ---- a node's dots ---------------------------------------------------------------------
/** The wires into a node, by its input. */
export function wiresInto(doc: StudioDoc2, node: string): Wire[] {
  return doc.wires.filter((w) => w.to.node === node);
}
export function wiredInputs(doc: StudioDoc2, node: string): Set<string> {
  return new Set(wiresInto(doc, node).map((w) => w.to.in));
}

const NUMBERED = /^(.+)_(\d+)$/;

/** The colour an input is drawn in: what it takes first (Text: words; Character: a character). */
const inputColour = (i: KindInput): MediaKind => colourOf(i.accepts[0]);

/** A maker's inputs: its MODEL's (the kinds table), in its order — Combine's numbered ones
 *  up to the highest connected plus the next free one (it grows as you connect) — and,
 *  dimmed, the input of a wire its model does not take (Q6 A: it stays, "Not used by …"). */
export function nodeInputs(t: KindsTable | undefined, doc: StudioDoc2, node: StudioNode2): MediaPort[] {
  const model = modelOf(t, node);
  const wired = wiredInputs(doc, node.id);
  const ins = model?.inputs ?? [];
  const top = new Map<string, number>();
  for (const i of ins) {
    const m = NUMBERED.exec(i.key);
    if (m) top.set(m[1]!, Math.max(top.get(m[1]!) ?? 0, wired.has(i.key) ? Number(m[2]) : 0));
  }
  const out: MediaPort[] = [];
  for (const i of ins) {
    const m = NUMBERED.exec(i.key);
    if (m && Number(m[2]) > (top.get(m[1]!) ?? 0) + 1) continue;
    out.push({ id: i.key, label: i.label, kind: inputColour(i), required: i.required, meaning: i.meaning, connected: wired.has(i.key) });
  }
  // a wire into an input this model does not take: kept, its dot dimmed and saying why
  const others = findKind(t, node.kind)?.models.flatMap((m) => m.inputs) ?? [];
  for (const key of wired) {
    if (ins.some((i) => i.key === key)) continue;
    const like = others.find((i) => i.key === key);
    out.push({ id: key, label: like?.label ?? key, kind: like ? inputColour(like) : "text", required: false,
      meaning: `Not used by ${model?.name ?? "this model"}`, connected: true, link: "off" });
  }
  return out;
}

/** The reader's handles that hold each property (studio_kinds.PROPERTIES; "People" holds a person too). */
export const READER_HANDLES: Readonly<Record<string, readonly string[]>> = {
  character: ["Person", "People"], clothing: ["Clothes"], lighting: ["Light"], scene: ["Place"], angle: ["Framing"],
};

/** What okuro read for each property of a source, by output key ("lighting", "own:energy"). */
export function propertyReads(main: Reading | undefined, mine: readonly (readonly [string, Reading | undefined])[]): Map<string, string> {
  const out = new Map<string, string>();
  if (main?.state === "done") {
    for (const [key, names] of Object.entries(READER_HANDLES)) {
      const h = main.handles.find((x) => names.some((n) => n.toLowerCase() === x.name.toLowerCase()));
      if (h?.peek) out.set(key, h.peek);
    }
  }
  for (const [word, r] of mine) {
    const h = r?.state === "done" ? r.handles[0] : undefined;
    if (h?.peek) out.set(`${OWN}:${word}`, h.peek);
  }
  return out;
}

/** A node's outputs (the kinds table): the item, then each property — with his edit, else
 *  what okuro read ("Lighting · low warm sun") — then his own words (in the text colour, Q10 B). */
export function nodeOutputs(t: KindsTable | undefined, node: StudioNode2, read: ReadonlyMap<string, string> = new Map()): MediaPort[] {
  return outputsOf(t, node, mediumType).map((o) => {
    const said = node.said?.[o.key]?.trim() || read.get(o.key);
    const own = o.type === OWN;
    return { id: o.key, label: said && o.key !== ITEM ? `${o.label} · ${said}` : o.label, kind: colourOf(o.type), required: false,
      meaning: own && !read.get(o.key) ? "okuro is reading it…" : said ?? "", connected: false };
  });
}

// ---- connecting -------------------------------------------------------------------------
/** A connection, oriented output → input (React Flow's shape). */
export interface Link { source: string; sourceHandle: string | null; target: string; targetHandle: string }

/** What an output carries, or undefined: the node has no such output. */
export function outputType(t: KindsTable | undefined, node: StudioNode2 | undefined, out: string | null | undefined): WireType | undefined {
  if (!node || !out) return undefined;
  return outputsOf(t, node, mediumType).find((o) => o.key === out)?.type;
}

/** THE connect rule: the input of the target's model ACCEPTS what the output carries
 *  (the kinds table — never a rule of the page's own). */
export function fits(t: KindsTable | undefined, doc: StudioDoc2, l: Link): boolean {
  if (l.source === l.target) return false;
  const src = doc.nodes.find((n) => n.id === l.source);
  const dst = doc.nodes.find((n) => n.id === l.target);
  if (!src || !dst || !isMaker(dst)) return false;
  const input = inputOf(modelOf(t, dst), l.targetHandle);
  const type = outputType(t, src, l.sourceHandle);
  return !!input && !!type && input.accepts.includes(type);
}

/** Is a wire into the words input a LINE (a property, his own word: D1 A)? Many go into one input. */
const isLine = (type: WireType | undefined) => !!type && type !== "text" && !["image", "film", "sound", "3d", "mask", "depth"].includes(type);

/** Connect: one wire per input — a new one replaces the old. A property or his own word
 *  into Text is a line of its own: many go in, one per output. */
export function connect(t: KindsTable | undefined, doc: StudioDoc2, l: Link): StudioDoc2 {
  const out = l.sourceHandle ?? ITEM;
  const type = outputType(t, doc.nodes.find((n) => n.id === l.source), out);
  const dst = doc.nodes.find((n) => n.id === l.target);
  const intoWords = !!dst && !!inputOf(modelOf(t, dst), l.targetHandle)?.accepts.includes("text");
  const lineOf = (w: Wire) => intoWords && isLine(outputType(t, doc.nodes.find((n) => n.id === w.from.node), w.from.out));
  const line = intoWords && isLine(type);
  const kept = doc.wires.filter((w) => {
    if (w.to.node !== l.target || w.to.in !== l.targetHandle) return true;
    // into the words: a line replaces only itself; the words item replaces the item, the lines stay
    if (line) return !(w.from.node === l.source && w.from.out === out);
    return lineOf(w);
  });
  const wire: Wire = { id: wireId(l.source, out, l.target, l.targetHandle), from: { node: l.source, out }, to: { node: l.target, in: l.targetHandle } };
  return { ...doc, wires: [...kept, wire] };
}

/** A filled input clicked: what fills it goes (design v2 §3c) — every wire into it. */
export function disconnect(doc: StudioDoc2, node: string, input: string): StudioDoc2 {
  return { ...doc, wires: doc.wires.filter((w) => !(w.to.node === node && w.to.in === input)) };
}

/** A node and every wire from or into it. */
export function withoutNode(doc: StudioDoc2, id: string): StudioDoc2 {
  return { ...doc, nodes: doc.nodes.filter((n) => n.id !== id), wires: doc.wires.filter((w) => w.from.node !== id && w.to.node !== id) };
}

/** Run states → the node's state (design v2 §3b). */
export function stateOf(runState: string | undefined, hasResult: boolean, runnable: boolean): MediaState {
  if (runState === "waiting") return "queued";
  if (runState === "running") return "running";
  if (runState === "failed") return "failed";
  if (!runnable) return "unavailable";
  if (hasResult || runState === "done") return "done";
  return "ready";
}

/** A connection dropped on a node's BODY (design v2 §3c): the first of its dots that is
 *  free and takes it. Null when none does: nothing is connected. */
export function dropTarget(ports: readonly MediaPort[], takes: (port: string) => boolean): string | null {
  return ports.find((p) => !p.connected && takes(p.id))?.id ?? null;
}

// ---- ONE resolver for every way a connection is made (design v2 §3c) ----------
/** Where a connection starts: a dot of a node, an output ("source") or an input ("target"). */
export interface LinkEnd { node: string; handle: string | null; type: "source" | "target" }
export type Resolved = { connect: Link } | { refused: string } | null;
/** What the resolver reads of a node: its dots, its name, and what each input accepts (the kinds table). */
export interface LinkNode { title: string; inputs: readonly MediaPort[]; outputs: readonly MediaPort[]; accepts?: Readonly<Record<string, readonly string[]>>;
  types?: Readonly<Record<string, string>> }

/** Why a dot does not take what is brought to it, in his words: "Start frame takes a
 *  picture — Text is words". */
function whyNot(to: MediaPort, toNode: LinkNode | undefined, from: MediaPort | undefined, fromNode: LinkNode | undefined): string {
  const takes = words(toNode?.accepts?.[to.id] ?? [to.kind]);
  const type = from ? fromNode?.types?.[from.id] ?? from.kind : undefined;
  return `${to.label} takes ${takes}${from ? ` — ${from.label.split(" · ")[0]} is ${TYPE_WORDS[type ?? ""] ?? type}` : ""}`;
}

/** EVERY CONNECT PATH, ONE ANSWER (O1): a drag let go, a click or Enter on a dot, a drop or
 *  click on a node's body. `to.handle` set = that exact dot, or refused with why — never
 *  sent to another dot. `to.handle` null = the node's BODY: its first free dot that takes
 *  it (N5), or refused with why. Null: nothing to do. `fits` is the one rule (accepts). */
export function resolveConnect(from: LinkEnd, to: { node: string; handle: string | null },
  nodeOf: (id: string) => LinkNode | undefined, fits: (l: Link) => boolean): Resolved {
  const there = nodeOf(to.node);
  if (!there) return null;
  const outgoing = from.type === "source";
  const link = (handle: string): Link => (outgoing
    ? { source: from.node, sourceHandle: from.handle, target: to.node, targetHandle: handle }
    : { source: to.node, sourceHandle: handle, target: from.node, targetHandle: from.handle ?? "" });
  const fromNode = nodeOf(from.node);
  const brought = (outgoing ? fromNode?.outputs : fromNode?.inputs)?.find((p) => p.id === from.handle);
  if (to.node === from.node) return to.handle ? { refused: "A node can't connect to itself" } : null;
  const side = outgoing ? there.inputs : there.outputs;
  if (to.handle) {
    const port = side.find((p) => p.id === to.handle);
    if (!port) return { refused: outgoing ? "Connect an output to an input" : "Connect an input to an output" };
    if (fits(link(port.id))) return { connect: link(port.id) };
    return { refused: outgoing ? whyNot(port, there, brought, fromNode) : whyNot(brought ?? port, fromNode, port, there) };
  }
  const type = brought ? (outgoing ? fromNode?.types?.[brought.id] : undefined) ?? brought.kind : undefined;
  // on the body: the free dot made for what is brought first (a Character into Character, not into Text)
  const own = outgoing ? dropTarget(side, (id) => there.accepts?.[id]?.[0] === type && fits(link(id))) : null;
  const free = own ?? dropTarget(side, (id) => fits(link(id)));
  if (free) return { connect: link(free) };
  const what = brought ? `${brought.label.split(" · ")[0]} (${TYPE_WORDS[type ?? ""] ?? type})` : "it";
  return { refused: side.some((p) => fits(link(p.id)))
    ? `Every dot of ${there.title} that takes ${what} is in use — drop on the dot itself to replace it`
    : `Nothing on ${there.title} takes ${what}` };
}

// ---- the node set as he names it (design v2 §6, §7) --------------------------
export type NodeGroup = "make" | "write" | "finish";
export const GROUP_WORD: Readonly<Record<NodeGroup, string>> = { make: "Make", write: "Write", finish: "Finish" };

// ---- a task takes the whole node; the others step aside (design v2 §3b) -------
export interface Box { x: number; y: number; w: number; h: number }

/** Each node that overlaps the task's box moves the shortest way out of it (left,
 *  right, up or down), with a gap. Only those that overlap move; they come back when
 *  the task closes (the offsets are never saved). */
export function stepAside(task: Box, others: Readonly<Record<string, Box>>, gap = 24): Record<string, { dx: number; dy: number }> {
  const out: Record<string, { dx: number; dy: number }> = {};
  const [l, r, t, b] = [task.x - gap, task.x + task.w + gap, task.y - gap, task.y + task.h + gap];
  for (const [id, o] of Object.entries(others)) {
    if (o.x >= r || o.x + o.w <= l || o.y >= b || o.y + o.h <= t) continue;
    const moves = [{ dx: r - o.x, dy: 0 }, { dx: l - (o.x + o.w), dy: 0 }, { dx: 0, dy: b - o.y }, { dx: 0, dy: t - (o.y + o.h) }];
    out[id] = moves.reduce((best, m) => (Math.abs(m.dx + m.dy) < Math.abs(best.dx + best.dy) ? m : best));
  }
  return out;
}

// ---- quality (owner 2026-11-25: flow wide default, node override — look 0A) ----
export const QUALITY_WORD: Readonly<Record<Quality, string>> = { quick: "Quick", best: "Best" };
/** The node menu's first option: it follows the flow (no quality of its own). */
export const FOLLOW = "flow";

/** The flow at another quality: existing nodes keep their models, only their effort follows. */
export function withFlowQuality(doc: StudioDoc2, q: Quality): StudioDoc2 {
  return { ...doc, quality: q };
}

/** A node with a quality of its own (`null`: it follows the flow again). */
export function withQuality(doc: StudioDoc2, id: string, q: Quality | null): StudioDoc2 {
  return { ...doc, quality: flowQuality(doc), nodes: doc.nodes.map((n) => {
    if (n.id !== id) return n;
    const { quality: _was, ...bare } = n;
    return q ? { ...bare, quality: q } : bare;
  }) };
}

/** The choice beside a maker's model (look 0A): what it runs at, and its menu — "Flow (Quick)" ·
 *  "Quick" · "Best" — with what Best changes for its model under them. Null for a model with no
 *  quality (the kinds table says no `best`: Combine). */
export function qualityChoice(doc: StudioDoc2, node: StudioNode2, model: KindModel | undefined): Omit<MediaChoice, "onChange"> | null {
  if (!model?.best) return null;
  const own = ownQuality(doc, node);
  return {
    name: "Quality", label: QUALITY_WORD[qualityOf(doc, node)], value: own ?? FOLLOW,
    options: [{ value: FOLLOW, label: `Flow (${QUALITY_WORD[flowQuality(doc)]})` },
      { value: "quick", label: QUALITY_WORD.quick }, { value: "best", label: QUALITY_WORD.best }],
    note: model.best,
  };
}

/** The menu's pick as the node's own quality (`null`: Flow — it follows the flow). */
export const pickedQuality = (value: string): Quality | null => (value === "quick" || value === "best" ? value : null);

// ---- undo / redo (design v2 §2 dock, §3c) ------------------------------------
/** What an undo step holds: the flow as he drew it — its quality too. A run's result is never in
 *  the doc (it is the node's chosen version, on the server), so undo never takes one away. */
export function editOf(doc: StudioDoc2): string {
  return JSON.stringify({ quality: flowQuality(doc), nodes: doc.nodes, wires: doc.wires });
}
/** An undo step back on the canvas. */
export function fromEdit(snap: string, now: StudioDoc2): StudioDoc2 {
  const g = JSON.parse(snap) as Pick<StudioDoc2, "quality" | "nodes" | "wires">;
  return { ...now, quality: g.quality ?? flowQuality(now), nodes: g.nodes, wires: g.wires };
}

// ---- what okuro read, editable (owner Q7 C, point 5b) -----------------------------
/** His edit of a property (what moves on instead of what okuro read), or null: it lives on
 *  the source's property (`node.said[out]`) and every wire from it carries it. */
export function editedWords(doc: StudioDoc2, node: string, out: string): string | null {
  return doc.nodes.find((n) => n.id === node)?.said?.[out]?.trim() || null;
}

/** The flow with his edit on the source's property (null, or what okuro read: no edit). */
export function withWords(doc: StudioDoc2, node: string, out: string, said: string | null, read: string): StudioDoc2 {
  const w = said?.trim() && said.trim() !== read.trim() ? said.trim() : null;
  return { ...doc, nodes: doc.nodes.map((n) => {
    if (n.id !== node) return n;
    const { [out]: _old, ...rest } = n.said ?? {};
    const next = w ? { ...rest, [out]: w } : rest;
    const { said: _s, ...bare } = n;
    return Object.keys(next).length ? { ...bare, said: next } : bare;
  }) };
}

/** The wires from one output of one node. */
export function wiresFrom(doc: StudioDoc2, node: string, out: string): Wire[] {
  return doc.wires.filter((w) => w.from.node === node && w.from.out === out);
}

/** The nodes a run moved on since the last look: a node that got done, or got a new version.
 *  A Run all ends one node at a time while the run itself stays "running" — each of these is
 *  read again at once (owner 2026-11-25: "run all doesn't update the nodes when they're done"). */
export function nodesMovedOn(before: Pick<FlowRun, "nodes"> | null, now: Pick<FlowRun, "nodes">): string[] {
  return Object.entries(now.nodes).filter(([id, n]) => {
    const was = before?.nodes[id];
    return (n.state === "done" && was?.state !== "done") || n.asset_ids.join() !== (was?.asset_ids ?? []).join();
  }).map(([id]) => id);
}

/** One function the Dock holds while it is at a node (component.dock, owner 2A: the node
 *  carries no action icons). Left → right; `run` / `stop` is the primary, last. */
export interface NodeFunction {
  id: "replace" | "duplicate" | "download" | "delete" | "run" | "stop";
  label: string;
  disabled: boolean;
}

/** A node's functions in the Dock (plan e4390f7c §2.7): a maker Replace · Duplicate ·
 *  Download · Delete · Run (Stop while its run is queued or going); a text node
 *  Duplicate · Delete; a picture Replace · Duplicate · Download · Delete. Run says what
 *  is missing and stays off (Q16.2): a version made once or picked by Replace fills no
 *  input, so `needs` holds Run off whatever the node shows. */
export function nodeFunctions(d: Pick<MediaNodeData, "role" | "title" | "needs" | "state" | "says" | "medium" | "onReplace" | "onDownload">,
  going: boolean): NodeFunction[] {
  const out: NodeFunction[] = [];
  if (d.role !== "text" && d.onReplace) out.push({ id: "replace", label: "Replace from Library", disabled: false });
  out.push({ id: "duplicate", label: `Duplicate ${d.title}`, disabled: false });
  if (d.role !== "text") out.push({ id: "download", label: "Download", disabled: !d.medium?.url || !d.onDownload });
  out.push({ id: "delete", label: `Delete ${d.title}`, disabled: false });
  if (d.role === "maker") {
    if (going) out.push({ id: "stop", label: `Stop ${d.title}`, disabled: false });
    else {
      const cannot = d.needs ?? (d.state === "unavailable" ? d.says ?? "No model for this yet" : null);
      out.push({ id: "run", label: cannot ?? `Run ${d.title}`, disabled: !!cannot || d.state === "running" || d.state === "queued" });
    }
  }
  return out;
}
