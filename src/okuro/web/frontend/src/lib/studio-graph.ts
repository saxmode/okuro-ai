// <!-- AGENT_HEADER
// role: code
// purpose: okuro-studio's graph — the node flow beside Make (owner, 2026-10-31:
//   "add a prompt node, hook it to an image, video or audio node, and go on
//   from there"). Pure logic, no React: the node PALETTE is read from the live
//   Modules GET /api/make answers (each Module's typed `ports` and `output`),
//   so a Module onboarding adds is a node here with no code change. Wires are
//   typed by medium (a picture output feeds a picture port only); a port takes
//   one wire; the flow is a DAG. The run rules (runOrder, upstreamModules,
//   inputsOf, submitBody) are the twin of the SERVER's planner
//   (media/studio_plan.py, one shared fixture keeps them equal): the server
//   runs a flow (S1-b `studio_flow` job, S1-e page) — the page's own runner
//   is gone; the page uses runOrder to pick what Step makes next.
//   S2-b: a THING node (a picture or words dropped on the canvas) is read
//   into handles; a chip may be wired into a Module's port as a HANDLE EDGE
//   {from: {node, handle}, to: {node, port}, use_as} — what it is used as is
//   decided later (S3c), and until then (use_as null) no run follows it:
//   every run rule reads `wires(doc)`, the port wires only.
//   S3d: that edge is a ROLE EDGE {from: {node, handle?}, to: {node},
//   use_as, focus?} — a chip (handle name · "description" · "lens:<name>"),
//   a focused answer (focus set) or a whole Thing (handle null) given to a
//   Maker (a Module node) to be used as a role; no port (S3c's compiler
//   picks how it gets in). A Maker keeps its own words (`text`), a pinned
//   model (`engine`) and a translate preview ticket (`preview`).
//   S3: ONE PROMPT SLOT per step — its typed words (`text`, typedWords) or a
//   Words node wired into its words port; the wire wins (the typed words wait
//   in `typed`). A step's words are the same join on both run paths.
//   STUDIO'S OWN NODES AND INPUTS (design v2 §6, studioAbilities — twin of
//   studio_plan.studio_abilities): COMBINE, a maker no Make Module is (the
//   server's runner makes it on the CPU), with NUMBERED ports — a port takes
//   one wire, so "many, in order" is video_1..video_8 then audio_1..audio_4, named
//   by medium; and inputs Studio adds to a Make Module by what it does
//   (STUDIO_INPUTS, keyed on its `variants`, never its id): a `reads` port is
//   read into the step's words by the run (Music's Film, a score for a film),
//   so it also gives a required words port its words. Make never sees either.
// index: Media | StudioDoc | StudioNode | StudioEdge | RoleEdge | HandleEdge | FlowEdge
//   | isHandleEdge | wires | handleEdges | rolesOf | WHOLE | roleWire | CHIP_WORDS | chipWire
//   | withRole | makerWords | COMBINE | COMBINE_PORTS | STUDIO_INPUTS | studioInputs | studioAbilities
//   | numberedPort | PaletteEntry | WORDS_VARIANT | Named | wordsMaker | nodeName (twin: node_name)
//   | fileMedia | paletteOf | portsOf | outputOf | feeds | fitsPort | WIRE_RULES | wireRule
//   | EMPTY_INPUT_WORDS | wireProblem | wire
//   | orderEdges (wires + role edges from a Maker: a film's last frame, gap G7) | runOrder
//   | upstreamModules | typedWords | inputsOf | submitBody | wordsPort | slotWire | slotLocks
//   | migrateDoc | mediaChips | starterDoc | MEDIA_SLOT | LINE_SLOT
//   | flowKey | loadFlow
// AGENT_HEADER_END -->
import type { AbilityId, MakeAbility } from "./make-api";
import { readinessOf, type Readiness } from "./readiness";

/** What a wire carries: the mode registry's input and output types. */
export type Media = "text" | "image" | "audio" | "video" | "3d" | "mask" | "depth" | (string & {});

/** Pictures by another name: a depth map or a mask is stored as a picture. */
const PICTURE_OUTPUTS = new Set(["depth", "mask", "normal"]);

/** The colour slot each medium is drawn in (one per medium, everywhere). */
export const MEDIA_SLOT: Record<string, string> = {
  text: "category-1", image: "category-2", mask: "category-2", depth: "category-2",
  video: "category-3", audio: "category-4", "3d": "category-5",
};

/** The neutral line: a wire whose medium is unknown, a handle wire, a dot
 *  with no family. A token the kit defines (globals.css), visible on the
 *  ground — never one no stylesheet declares (S2-b review: a missing token
 *  computed to "none" and every handle wire was invisible). */
export const LINE_SLOT = "color-fg-subtle";

export const MEDIA_WORD: Record<string, string> = {
  text: "words", image: "picture", mask: "mask", depth: "depth map",
  video: "clip", audio: "sound", "3d": "3D object",
};

/** A Made item's kind as a medium — only for an older server's item, which
 *  does not say its medium itself. */
const KIND_MEDIA: Record<string, Media> = {
  picture: "image", clip: "video", voice: "audio", music: "audio", text: "text", "3d": "3d",
  sound: "audio",
};

/** The medium a file brings to a wire: the server says what it IS
 *  (media/file_media — its kind's medium: a dropped video is a clip); its kind
 *  word only when the server does not. Neither: null — UNKNOWN, never "a
 *  picture" (unknown means no reader, no pre-load, no port). Which other ports
 *  it fits is ``fits``. */
export function fileMedia(it: { kind: string; media?: string | null }): Media | null {
  return (it.media as Media | null | undefined) ?? KIND_MEDIA[it.kind] ?? null;
}

export type NodeKind = "prompt" | "input" | "module" | "thing";

export interface StudioNode {
  id: string;
  kind: NodeKind;
  x: number;
  y: number;
  /** prompt: the words */
  text?: string;
  /** input: a Made item (or a dropped file kept for Make), its medium, and the
   *  other port media it fits (the server's stored pixel facts: a two-tone
   *  picture fits a mask port) */
  asset?: { id: string; media: Media; name: string; fits?: string[] } | null;
  /** module: the Module id and Quick / Best */
  module?: AbilityId;
  quality?: "quick" | "best";
  /** module: the Made item its last run made (kept with the flow) */
  result?: { asset: string; media: Media; count: number } | null;
  /** thing: what was dropped — a picture (a Made or uploaded item) or words */
  thing?: { asset?: { id: string; name: string } | null; text?: string | null } | null;
  /** thing: the words "Focus on…" asked about last */
  focus?: string | null;
  /** thing: the lenses picked for it (saved lenses, by name) */
  lenses?: string[];
  /** module (a Maker): the model pinned when the user ran it (the plan's final engine) */
  engine?: string | null;
  /** module (a Maker): the server's ticket of the model's words shown (POST /api/make/translate) */
  preview?: string | null;
  /** module: the words typed into its Prompt slot before a wire took it — kept aside
   *  (never sent) and given back when the wire goes (S3) */
  typed?: string | null;
  /** input: the properties typed with "+ Property" (owner Q10 B), each read on demand */
  properties?: string[];
  /** input: his edit of a property, by its handle ("Light", "lens:energy") — the edit's
   *  home (point 5b): editable before it is connected; every role edge from it carries it */
  said?: Record<string, string>;
}

/** A wire: the output of `from` into the port `port` of `to`. */
export interface StudioEdge {
  id: string;
  from: string;
  to: string;
  port: string;
}

/** A ROLE EDGE (S3d, the shared contract with the S3e runner): a Thing —
 *  one of its handles by name, its "description", a lens's answer
 *  ("lens:<name>"), or the whole Thing (handle null) — given to a Maker to be
 *  used as `use_as` (a "use as" id; null = not answered yet: the compiler
 *  pre-picks one). `focus` names the part ("only the top"). No port: how it
 *  gets into the Maker is the compiler's plan. An S2-b edge may still carry
 *  `to.port`; it is ignored, and never written again. */
export interface RoleEdge {
  id: string;
  from: { node: string; handle?: string | null };
  to: { node: string; port?: string };
  use_as: string | null;
  focus?: { text: string };
  /** the person's edit of the property (owner Q7 C, gap G5): what moves on instead of what okuro read */
  words?: string;
}

/** S2-b's name for a role edge. */
export type HandleEdge = RoleEdge;

export type FlowEdge = StudioEdge | HandleEdge;

export interface StudioDoc {
  v: 1;
  nodes: StudioNode[];
  edges: FlowEdge[];
}

export function isHandleEdge(e: FlowEdge): e is HandleEdge {
  return typeof (e as { from: unknown }).from === "object" && (e as { from: unknown }).from !== null;
}

/** The port wires of a flow — the only edges a run follows. */
export function wires(doc: StudioDoc): StudioEdge[] {
  return doc.edges.filter((e): e is StudioEdge => !isHandleEdge(e));
}

/** The role edges of a flow (from Things into Makers). */
export function handleEdges(doc: StudioDoc): RoleEdge[] {
  return doc.edges.filter(isHandleEdge);
}

/** The role edges into one Maker, in the order they were drawn — the order
 *  the compiler numbers its roles in. */
export function rolesOf(doc: StudioDoc, maker: string): RoleEdge[] {
  return handleEdges(doc).filter((e) => e.to.node === maker);
}

/** The source handle of a whole Thing on the canvas. */
export const WHOLE = "whole";

/** The role edge of a Thing's handle (null = the whole Thing) given to a
 *  Maker — its id names the source, the focus and the Maker, so the same
 *  chip given twice is one edge. */
export function roleWire(from: { node: string; handle: string | null }, maker: string, focus?: string | null): RoleEdge {
  const f = focus?.trim() || null;
  return {
    id: `${from.node}:${from.handle ?? WHOLE}${f ? `@${f}` : ""}>${maker}`,
    from: { node: from.node, handle: from.handle }, to: { node: maker }, use_as: null,
    ...(f ? { focus: { text: f } } : {}),
  };
}

/** The flow with `edge` in it (an edge with the same id is replaced). */
export function withRole(doc: StudioDoc, edge: RoleEdge): StudioDoc {
  return { ...doc, edges: [...doc.edges.filter((e) => e.id !== edge.id), edge] };
}

/** The role edge a canvas connection draws — from a Thing's chip (source
 *  handle "h:<handle>"), a focused answer ("f:<handle>": the Thing's focus
 *  goes with it) or the whole Thing ("whole") onto a MAKER (any of its
 *  handles: there is no port) — or null when it is not one. */
/** Where a Thing's chip goes, said while it is dragged and when a drop makes no role
 *  edge (owner, 2026-11-21: a chip that missed a Maker was silent). A chip lands
 *  anywhere on a Maker — a step — never on another kind of node or the bare canvas. */
export const CHIP_WORDS = "drop it onto a step to use it there";

export function chipWire(
  doc: StudioDoc,
  c: { source: string | null; target: string | null; sourceHandle?: string | null; targetHandle?: string | null },
): RoleEdge | null {
  const h = c.sourceHandle ?? "";
  const focused = h.startsWith("f:");
  const handle = h === WHOLE ? null : h.startsWith("h:") || focused ? h.slice(2) : undefined;
  if (handle === undefined || handle === "" || !c.source || !c.target) return null;
  const from = doc.nodes.find((n) => n.id === c.source);
  const to = doc.nodes.find((n) => n.id === c.target);
  if (from?.kind !== "thing" || to?.kind !== "module") return null;
  return roleWire({ node: c.source, handle }, c.target, focused ? from.focus : null);
}

// ---- Studio's own nodes and inputs (design v2 §6; twin: media/studio_plan.py) ----------

/** THE COMBINE NODE (owner Q14 A): many films and many sounds, in order → one film. Not
 *  a Make Module: the server's flow runner makes it on the CPU (ffmpeg). Its ports are
 *  numbered — the number is the order. */
export const COMBINE = "combine";
export const COMBINE_FILMS = 8;
export const COMBINE_SOUNDS = 4;

type StudioPortSpec = { media: string; required: boolean; reads?: boolean };

/** Combine's numbered ports, by MEDIUM: `<medium>_<n>` — the films, then the sounds;
 *  the first film is required (twin of studio_plan.COMBINE_PORTS). */
export const COMBINE_PORTS: readonly (readonly [string, number])[] = [["video", COMBINE_FILMS], ["audio", COMBINE_SOUNDS]];

/** Inputs Studio adds to a Make Module, by what the Module DOES — the mode registry's
 *  variants of its modes (the server's `variants`), never its id (twin of
 *  studio_plan.STUDIO_INPUTS). `reads`: the run reads the item into the step's words
 *  (and a film's length sets the step's length) — Make is never given it. A music
 *  Module takes a film: a new score for a merged film (owner 2026-11-24, decision
 *  d9c36794). Each port is named by its medium. */
export const STUDIO_INPUTS: readonly { variants: readonly string[]; port: string; spec: StudioPortSpec }[] = [
  { variants: ["music", "song"], port: "video", spec: { media: "video", required: false, reads: true } },
];

/** The inputs Studio adds to a Module that does `variants` ({} for any other). */
export function studioInputs(variants: readonly string[] | null | undefined): Record<string, StudioPortSpec> {
  const have = new Set(variants ?? []);
  return Object.fromEntries(STUDIO_INPUTS.filter((i) => i.variants.some((v) => have.has(v))).map((i) => [i.port, { ...i.spec }]));
}

function combineAbility(): MakeAbility {
  const ports: Record<string, StudioPortSpec> = {};
  const first = COMBINE_PORTS[0]![0];
  for (const [media, count] of COMBINE_PORTS) {
    for (let n = 1; n <= count; n++) ports[`${media}_${n}`] = { media, required: media === first && n === 1 };
  }
  return {
    id: COMBINE, name: "Combine", state: "ready", label: "Ready", message: null, runnable: true,
    estimates: { quick: null, best: null }, starts: { quick: null, best: null },
    settings: { quick: {}, best: {} }, setup: null, ports, output: "video", takes: ["video", "audio"],
    // what runs it, shown where a maker shows its model: one tool, on the processor
    models: [{ id: "ffmpeg", name: "FFmpeg", family: null, own: false, benched: false, paid: false,
      price: null, takes: ["video", "audio"] }],
  };
}

/** The Modules as a Studio flow has them: each with the inputs Studio adds to what it
 *  does (studioInputs of its `variants`; a port the Module declares itself wins), then
 *  Combine — unless a Module of that id is listed already. */
export function studioAbilities(abilities: readonly MakeAbility[]): MakeAbility[] {
  const out = abilities.map((a) => {
    const extra = studioInputs(a.variants);
    if (!Object.keys(extra).length) return a;
    const own = a.ports ?? {};
    const added = Object.entries(extra).filter(([k]) => !(k in own)).map(([k, v]) => [k, { ...v }]);
    return { ...a, ports: { ...own, ...Object.fromEntries(added) } };
  });
  return out.some((a) => a.id === COMBINE) ? out : [...out, combineAbility()];
}

/** A numbered port (`video_2`) → its group and number; null for any other port. */
export function numberedPort(port: string): { base: string; n: number } | null {
  const m = /^(.+)_(\d+)$/.exec(port);
  return m ? { base: m[1]!, n: Number(m[2]) } : null;
}

export interface PalettePort {
  port: string;
  media: Media;
  required: boolean;
  /** the run reads what it holds into the step's words (a score's film) */
  reads?: boolean;
}

export interface PaletteEntry {
  module: AbilityId;
  name: string;
  inputs: PalettePort[];
  output: Media | null;
  runnable: boolean;
  /** why it cannot run now, in the server's words (the readiness `says`) */
  message: string | null;
  /** the ONE readiness truth (lib/readiness): its words and its one fix */
  readiness: Readiness;
  /** the file sets its modes run besides words (picture_in.module_runs); null = unknown */
  runs?: Media[][] | null;
  /** its READY models by name, as Make's model chips name them (abilities[].models) —
   *  a model onboarding adds shows here with no code */
  models?: string[];
  /** measured seconds per make here, Quick and Best (estimates; null = never measured) */
  seconds?: { quick: number | null; best: number | null };
  /** what it does (the mode registry's variants, "music" …): Studio's inputs key on it */
  variants?: string[];
  /** the node it is, by what it does (the mode registry's node_word): nodeName */
  node?: string;
}

// ---- a node's name (twin: studio_plan.node_name) -----------------------------
/** The words Maker's variant: the Library's Text card stands for it, so it never
 *  makes another node's name ambiguous (studio_plan.WORDS_VARIANT). */
export const WORDS_VARIANT = "chat";

/** What a node's name is made of: a Make ability or a palette entry. */
export interface Named { id?: string; module?: string; name: string; node?: string | null; variants?: readonly string[] }

/** Is this the words Maker the Library's Text card stands for (studio_plan.words_maker)? */
export function wordsMaker(a: Pick<Named, "variants"> | undefined): boolean {
  return !!a?.variants?.includes(WORDS_VARIANT);
}

const squash = (s: string) => s.toLowerCase().replace(/[^a-z0-9]/g, "");

/** A node's name — the SAME on the page and in every refusal the server writes
 *  (studio_plan.node_name): the node it is (`node`, by what it does), else its
 *  Module's name; when another node has that name too, the Module's own name follows
 *  ("Image · Edit"), unless it says the same thing ("Film", "Cut out"). From data
 *  only: no Module id is named here. */
export function nodeName(entry: Named | undefined, all: readonly Named[]): string {
  if (!entry) return "Node";
  const word = entry.node || entry.name || "";
  const me = entry.module ?? entry.id;
  const shared = all.some((e) => (e.module ?? e.id) !== me && !wordsMaker(e) && (e.node || e.name) === word);
  const name = entry.name || "";
  return !shared || squash(name) === squash(word) ? word : `${word} · ${name}`;
}

/** The Modules as nodes: every Module GET /api/make lists that takes or makes
 *  something (ports or an output). Text first among the ports. */
export function paletteOf(abilities: readonly MakeAbility[]): PaletteEntry[] {
  return abilities
    .filter((a) => a.output || Object.keys(a.ports ?? {}).length)
    .map((a) => ({
      module: a.id,
      name: a.name,
      inputs: Object.entries(a.ports ?? {})
        .map(([port, p]) => ({ port, media: p.media as Media, required: !!p.required, ...(p.reads ? { reads: true } : {}) }))
        .sort((x, y) => Number(y.media === "text") - Number(x.media === "text")),
      output: (a.output as Media | null | undefined) ?? null,
      runnable: !!a.runnable,
      message: a.runnable ? null : readinessOf(a).says || null,
      readiness: readinessOf(a),
      runs: (a.runs as Media[][] | null | undefined) ?? null,
      // what it does (the mode registry's variants): Studio's inputs key on it
      ...(a.variants?.length ? { variants: [...a.variants] } : {}),
      // the node it is, by what it does (the mode registry's node_word): nodeName
      ...(a.node ? { node: a.node } : {}),
      models: (a.models ?? []).map((m) => m.name),
      seconds: { quick: a.estimates?.quick?.seconds ?? null, best: a.estimates?.best?.seconds ?? null },
    }));
}

function entryOf(palette: readonly PaletteEntry[], node: StudioNode): PaletteEntry | undefined {
  return node.kind === "module" ? palette.find((p) => p.module === node.module) : undefined;
}

/** The ports a node takes (prompt and input nodes take none). */
export function portsOf(palette: readonly PaletteEntry[], node: StudioNode): PalettePort[] {
  return entryOf(palette, node)?.inputs ?? [];
}

/** The medium a node puts out, or null (a Module that makes nothing a wire carries). */
export function outputOf(palette: readonly PaletteEntry[], node: StudioNode): Media | null {
  if (node.kind === "prompt") return "text";
  if (node.kind === "input") return node.asset?.media ?? null;
  return entryOf(palette, node)?.output ?? null;
}

/** Can an output of `out` feed a port of `port`? */
export function feeds(out: Media | null, port: Media): boolean {
  if (!out) return false;
  if (out === port) return true;
  return port === "image" && PICTURE_OUTPUTS.has(out);
}

function reaches(doc: StudioDoc, from: string, to: string): boolean {
  const seen = new Set<string>();
  const stack = [from];
  while (stack.length) {
    const n = stack.pop()!;
    if (n === to) return true;
    if (seen.has(n)) continue;
    seen.add(n);
    for (const e of wires(doc)) if (e.from === n) stack.push(e.to);
  }
  return false;
}

/** The wire rules, in the order they are checked. The server checks a saved
 *  flow's wires with the same rules at run start (media/studio_plan.py
 *  wire_rule); tests/fixtures/studio/wire_rules.json holds both to the same
 *  cases (studio-graph.parity.test.ts · tests/media/test_studio_wires.py). */
export const WIRE_RULES = ["gone", "self", "no_port", "medium", "loop"] as const;
export type WireRule = (typeof WIRE_RULES)[number];

/** Does a FILE (an input node) also feed a port of this medium — one its stored
 *  pixel facts say it fits (``asset.fits``: a two-tone picture fits a mask
 *  port)? The port's question, never what the file is (studio_plan.fits). */
export function fitsPort(node: StudioNode, portMedia: Media | null | undefined): boolean {
  return node.kind === "input" && !!portMedia && (node.asset?.fits ?? []).includes(portMedia);
}

/** Which wire rule a wire breaks — or null when it can be drawn. */
export function wireRule(
  doc: StudioDoc, palette: readonly PaletteEntry[], w: Omit<StudioEdge, "id">,
): WireRule | null {
  const from = doc.nodes.find((n) => n.id === w.from);
  const to = doc.nodes.find((n) => n.id === w.to);
  if (!from || !to) return "gone";
  if (from.id === to.id) return "self";
  const port = portsOf(palette, to).find((p) => p.port === w.port);
  if (!port) return "no_port";
  if (!feeds(outputOf(palette, from), port.media) && !fitsPort(from, port.media)) return "medium";
  if (reaches(doc, to.id, from.id)) return "loop";
  return null;
}

/** Why an input with no file yet makes no wire: a port takes ONE medium and a wire
 *  carries its source's, so the file decides which ports it may feed (a two-tone
 *  picture also fits a mask port: fitsPort). The wire rule keeps it (wireRule
 *  "medium"; both twins, tests/fixtures/studio/wire_rules.json "an input with no
 *  file -> Draw.image"); the page SAYS it — on the port's hover, while its wire is
 *  dragged, and when it is dropped (owner, 2026-11-21: never refuse silently). */
export const EMPTY_INPUT_WORDS = "add a picture, sound or clip first";

/** What a port is given must say what it IS: an item of unknown medium is refused in
 *  these words, never put out as a picture (a picture input's From Made, a drop). */
export const UNKNOWN_ITEM_WORDS = "okuro does not know what this item is, so it cannot go into a port";

/** A Made item as an input node's file: its medium and the port media its stored pixel
 *  facts say it fits — null for an item of unknown medium (UNKNOWN_ITEM_WORDS). */
export function inputAsset(it: { id: string; kind: string; media?: string | null; name: string; fits?: string[] }):
  NonNullable<StudioNode["asset"]> | null {
  const media = fileMedia(it);
  if (!media) return null;
  return { id: it.id, media, name: it.name, ...(it.fits?.length ? { fits: it.fits } : {}) };
}

/** Why the wire cannot be drawn, in plain words — or null when it can. A
 *  port that already has a wire may take a new one (it replaces the old). */
export function wireProblem(
  doc: StudioDoc, palette: readonly PaletteEntry[], w: Omit<StudioEdge, "id">,
): string | null {
  switch (wireRule(doc, palette, w)) {
    case null: return null;
    case "gone": return "that node is gone";
    case "self": return "a node cannot feed itself";
    case "no_port": return "that node takes nothing there";
    case "loop": return "that would make a loop";
    case "medium": {
      const to = doc.nodes.find((n) => n.id === w.to)!;
      const from = doc.nodes.find((n) => n.id === w.from)!;
      const port = portsOf(palette, to).find((p) => p.port === w.port)!;
      const out = outputOf(palette, from);
      if (from.kind === "input" && !from.asset) return EMPTY_INPUT_WORDS;
      return `this takes ${MEDIA_WORD[port.media] ?? port.media}, not ${out ? MEDIA_WORD[out] ?? out : "nothing yet"}`;
    }
  }
}

/** The flow with the wire drawn (an older wire on the same port is replaced). */
export function wire(doc: StudioDoc, w: Omit<StudioEdge, "id">): StudioDoc {
  // a handle wire on the same port stays: it is not a port wire (S3c decides what it is)
  const edges = doc.edges.filter((e) => isHandleEdge(e) || !(e.to === w.to && e.port === w.port));
  return { ...doc, edges: [...edges, { ...w, id: `${w.from}>${w.to}.${w.port}` }] };
}

/** What a run puts in order: the port wires, plus every role edge from a Maker
 *  (a Film given another Film's last frame, gap G7) as `{from, to}` — twin of
 *  the server's studio_plan.order_edges. A role edge from a source orders nothing;
 *  one whose use_as is null feeds no run. */
export function orderEdges(doc: StudioDoc): { id: string; from: string; to: string }[] {
  const modules = new Set(doc.nodes.filter((n) => n.kind === "module").map((n) => n.id));
  return [...wires(doc), ...handleEdges(doc).filter((e) => e.use_as && modules.has(e.from.node))
    .map((e) => ({ id: e.id, from: e.from.node, to: e.to.node }))];
}

/** Every node, each after everything that feeds it (canvas order breaks ties). */
export function runOrder(doc: StudioDoc): string[] {
  const pos = new Map(doc.nodes.map((n, i) => [n.id, i]));
  const byPlace = [...doc.nodes].sort((a, b) => a.x - b.x || a.y - b.y || pos.get(a.id)! - pos.get(b.id)!);
  const done = new Set<string>();
  const out: string[] = [];
  const edges = orderEdges(doc);
  let left = byPlace;
  while (left.length) {
    const ready = left.filter((n) => edges.every((e) => e.to !== n.id || done.has(e.from)));
    if (!ready.length) break; // a loop: wireProblem never draws one
    for (const n of ready) {
      done.add(n.id);
      out.push(n.id);
    }
    left = left.filter((n) => !done.has(n.id));
  }
  return out;
}

/** The Module nodes a run of `targets` has to make, in run order: the targets
 *  and every Module upstream of them that has no result yet. `all` = every
 *  Module node. */
export function upstreamModules(doc: StudioDoc, targets: readonly string[] | "all"): string[] {
  const modules = new Set(doc.nodes.filter((n) => n.kind === "module").map((n) => n.id));
  const want = new Set<string>();
  if (targets === "all") {
    modules.forEach((m) => want.add(m));
  } else {
    const stack = [...targets];
    while (stack.length) {
      const id = stack.pop()!;
      if (want.has(id) || !modules.has(id)) continue;
      const node = doc.nodes.find((n) => n.id === id)!;
      if (targets.includes(id) || !node.result) {
        want.add(id);
        for (const e of orderEdges(doc)) if (e.to === id) stack.push(e.from);
      }
    }
  }
  return runOrder(doc).filter((id) => want.has(id));
}

/** THE WORDS TYPED INTO A STEP'S PROMPT SLOT (S3): `node.text`, trimmed — "" when
 *  none (twin: media/studio_plan.typed_words). They come FIRST in the step's words,
 *  before what is wired into its words port — a role step's join (makerWords). While a
 *  wire holds the slot the page keeps them aside (`typed`) and writes none, so the
 *  wire wins; unwired, they come back. */
export function typedWords(node: StudioNode | undefined): string {
  return typeof node?.text === "string" ? node.text.trim() : "";
}

/** What one node's ports hold right now: the text, or the Made item id. A
 *  port with no wire, or whose source has nothing yet, is absent. A words port
 *  with nothing wired is not missing when the step has typed words, or when a
 *  port the run reads into words holds an item (`reads`: a score's film). */
export function inputsOf(
  doc: StudioDoc, palette: readonly PaletteEntry[], nodeId: string,
): { values: Record<string, { media: Media; text?: string; asset?: string; from: string }>; missing: string[] } {
  const node = doc.nodes.find((n) => n.id === nodeId);
  const values: Record<string, { media: Media; text?: string; asset?: string; from: string }> = {};
  const missing: string[] = [];
  if (!node) return { values, missing };
  const ports = portsOf(palette, node);
  for (const p of ports) {
    const e = wires(doc).find((x) => x.to === nodeId && x.port === p.port);
    const src = e ? doc.nodes.find((n) => n.id === e.from) : undefined;
    if (src?.kind === "prompt" && src.text?.trim()) {
      values[p.port] = { media: "text", text: src.text.trim(), from: src.id };
    } else if (src?.kind === "input" && src.asset) {
      values[p.port] = { media: src.asset.media, asset: src.asset.id, from: src.id };
    } else if (src?.kind === "module" && src.result) {
      values[p.port] = { media: src.result.media, asset: src.result.asset, from: src.id };
    }
  }
  const read = ports.some((p) => p.reads && values[p.port]);
  for (const p of ports) {
    if (!values[p.port] && p.required && !(p.media === "text" && (typedWords(node) || read))) missing.push(p.port);
  }
  return { values, missing };
}

/** The Make request of one Module node: its typed words, then its text ports'
 *  words (one per line), every media port as its Made item. `textOf` turns a
 *  text result (a Made item) into its words. */
export async function submitBody(
  doc: StudioDoc, palette: readonly PaletteEntry[], nodeId: string,
  textOf: (asset: string) => Promise<string>,
): Promise<{ words: string; ability: AbilityId; quality: "quick" | "best"; settings?: Record<string, string> }> {
  const node = doc.nodes.find((n) => n.id === nodeId);
  if (!node || node.kind !== "module" || !node.module) throw new Error("not a Module node");
  const { values, missing } = inputsOf(doc, palette, nodeId);
  if (missing.length) {
    const p = portsOf(palette, node).filter((x) => missing.includes(x.port));
    throw new Error(`needs ${p.map((x) => MEDIA_WORD[x.media] ?? x.media).join(" and ")} first`);
  }
  let words = "";
  const settings: Record<string, string> = {};
  for (const [port, v] of Object.entries(values)) {
    if (v.media === "text") {
      const t = v.text ?? (v.asset ? await textOf(v.asset) : "");
      words = words ? `${words}\n${t}` : t;
    } else if (v.asset) {
      settings[port] = v.asset;
    }
  }
  const typed = typedWords(node);
  if (typed) words = words ? `${typed}\n${words}` : typed;
  return {
    words, ability: node.module, quality: node.quality ?? "quick",
    ...(Object.keys(settings).length ? { settings } : {}),
  };
}

/** THE words of a Maker (contract S3e/S3d, byte for byte with the runner's
 *  media/studio_roles.maker_words; one fixture, tests/fixtures/studio/
 *  maker_words.json): its own words (`text`), then the text of every Words
 *  node wired into one of its TEXT ports, in EDGE order — each part trimmed
 *  (String.prototype.trim), empty parts dropped, joined with a newline. */
export function makerWords(doc: StudioDoc, palette: readonly PaletteEntry[], maker: string): string {
  const node = doc.nodes.find((n) => n.id === maker);
  if (!node) return "";
  const textPorts = new Set(portsOf(palette, node).filter((p) => p.media === "text").map((p) => p.port));
  const parts: unknown[] = [node.text];
  for (const e of wires(doc)) {
    if (e.to !== maker || !textPorts.has(e.port)) continue;
    const src = doc.nodes.find((n) => n.id === e.from);
    if (src?.kind === "prompt") parts.push(src.text);
  }
  return parts.filter((t): t is string => typeof t === "string").map((t) => t.trim()).filter(Boolean).join("\n");
}

/** THE PROMPT SLOT's port (S3): the step's words port — the first port that takes
 *  words (every live Module has at most one) — or null: the step takes no words. */
export function wordsPort(palette: readonly PaletteEntry[], node: StudioNode | undefined): PalettePort | null {
  return node ? portsOf(palette, node).find((p) => p.media === "text") ?? null : null;
}

/** What holds a step's Prompt slot: the wire into its words port and where it comes
 *  from — a Words node, or a step whose result is words — or null: the slot is typed. */
export function slotWire(
  doc: StudioDoc, palette: readonly PaletteEntry[], nodeId: string,
): { wire: StudioEdge; source: StudioNode | undefined } | null {
  const node = doc.nodes.find((n) => n.id === nodeId);
  const port = wordsPort(palette, node);
  if (!node || !port) return null;
  const w = wires(doc).find((e) => e.to === nodeId && e.port === port.port);
  return w ? { wire: w, source: doc.nodes.find((n) => n.id === w.from) } : null;
}

/** A WIRE WINS THE PROMPT SLOT (S3, redesign rule 3): the flow `next` with every step
 *  whose words port was just given a wire (it had none in `prev`) holding its typed
 *  words ASIDE (`typed`; its `text` emptied, so they are never sent), and every step
 *  whose wire just went given them BACK (unwired, its slot shows the last typed words).
 *  A flow that was saved with both (before S3) is left as it is: both are its words.
 *  Also returns the steps whose words changed (their model's-words ticket is stale). */
export function slotLocks(
  prev: StudioDoc, next: StudioDoc, palette: readonly PaletteEntry[],
): { doc: StudioDoc; changed: string[] } {
  const changed: string[] = [];
  const nodes = next.nodes.map((n) => {
    if (n.kind !== "module" || !wordsPort(palette, n)) return n;
    const was = !!prev.nodes.find((x) => x.id === n.id) && !!slotWire(prev, palette, n.id);
    const now = !!slotWire(next, palette, n.id);
    if (now && !was) {
      changed.push(n.id);
      if (!typedWords(n)) return n;
      return { ...n, text: "", typed: n.text ?? "" };
    }
    if (was && !now) {
      changed.push(n.id);
      if (n.typed == null) return n;
      const { typed, ...rest } = n;
      return { ...rest, text: typedWords(n) ? n.text : typed };
    }
    return n;
  });
  return changed.length ? { doc: { ...next, nodes }, changed } : { doc: next, changed };
}

/** A SAVED FLOW OF THE OLD GRAMMAR, READ INTO THE NEW ONE (S3) — nothing is lost and
 *  its words and plan stay exactly what they were:
 *  - a Maker's own words (its words box, `text`) are its Prompt slot's typed words;
 *  - a Words node wired into its words port holds its Prompt slot (one saved with words
 *    of its own as well keeps both: both stay its words);
 *  - its role edges — chips given by a drag, the sentence's, an "@" pick — are its
 *    REFERENCES as they are; an S2-b edge's `to.port` (never read by a run since S3d)
 *    is dropped, so it shows in the reference slot and never on a port.
 *  The same doc comes back when there is nothing to change. */
export function migrateDoc(doc: StudioDoc): StudioDoc {
  if (!doc.edges.some((e) => isHandleEdge(e) && e.to.port !== undefined)) return doc;
  return {
    ...doc,
    edges: doc.edges.map((e) => (isHandleEdge(e) && e.to.port !== undefined ? { ...e, to: { node: e.to.node } } : e)),
  };
}

/** A step's wired media inputs as the words name them (S3 "picture N" chips): per kind
 *  of thing ("picture", "clip", "sound" …) numbered 1, 2 … in port order — what feeds
 *  each, and the words that name it. */
export function mediaChips(
  doc: StudioDoc, palette: readonly PaletteEntry[], nodeId: string,
): { port: PalettePort; from: string; word: string; n: number; words: string }[] {
  const node = doc.nodes.find((n) => n.id === nodeId);
  if (!node) return [];
  const counts: Record<string, number> = {};
  const out: { port: PalettePort; from: string; word: string; n: number; words: string }[] = [];
  for (const p of portsOf(palette, node)) {
    if (p.media === "text") continue;
    const e = wires(doc).find((x) => x.to === nodeId && x.port === p.port);
    if (!e) continue;
    const word = MEDIA_WORD[p.media] ?? p.media;
    counts[word] = (counts[word] ?? 0) + 1;
    out.push({ port: p, from: e.from, word, n: counts[word]!, words: `${word} ${counts[word]}` });
  }
  return out;
}

let seq = 0;
/** A node id unique within a flow. */
export function nodeId(kind: NodeKind): string {
  seq += 1;
  return `${kind}-${Date.now().toString(36)}-${seq}`;
}

/** The classic first flow: words -> a picture -> a clip from that picture,
 *  when the Modules exist; else just the words. The page no longer opens on
 *  it (an empty canvas asks "What do you want to make?", lib/studio-goals);
 *  the graph tests build on it. */
export function starterDoc(palette: readonly PaletteEntry[]): StudioDoc {
  const prompt: StudioNode = { id: "prompt-1", kind: "prompt", x: 0, y: 0, text: "" };
  const doc: StudioDoc = { v: 1, nodes: [prompt], edges: [] };
  const picture = palette.find((p) => p.output === "image" && p.inputs.some((i) => i.media === "text")
    && !p.inputs.some((i) => i.required && i.media !== "text"));
  if (!picture) return doc;
  let d: StudioDoc = { ...doc, nodes: [...doc.nodes,
    { id: "module-1", kind: "module", module: picture.module, quality: "quick", x: 360, y: 0 }] };
  d = wire(d, { from: "prompt-1", to: "module-1", port: picture.inputs.find((i) => i.media === "text")!.port });
  const clip = palette.find((p) => p.output === "video" && p.inputs.some((i) => i.media === "image"));
  if (!clip) return d;
  d = { ...d, nodes: [...d.nodes,
    { id: "module-2", kind: "module", module: clip.module, quality: "quick", x: 720, y: 60 }] };
  d = wire(d, { from: "module-1", to: "module-2", port: clip.inputs.find((i) => i.media === "image")!.port });
  const words = clip.inputs.find((i) => i.media === "text");
  if (!words) return d;
  // the clip gets words of its own: what happens, not what the picture shows
  d = { ...d, nodes: [...d.nodes, { id: "prompt-2", kind: "prompt", x: 360, y: 240, text: "" }] };
  return wire(d, { from: "prompt-2", to: "module-2", port: words.port });
}

/** Where this browser keeps the flow: one per extension state. */
export function flowKey(scope: string): string {
  return `okuro.studio.v1.${scope}`;
}

export function loadFlow(key: string): StudioDoc | null {
  try {
    const raw = window.localStorage.getItem(key);
    const doc = raw ? (JSON.parse(raw) as StudioDoc) : null;
    return doc && doc.v === 1 && Array.isArray(doc.nodes) && Array.isArray(doc.edges) ? doc : null;
  } catch {
    return null;
  }
}
