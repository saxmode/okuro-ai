// <!-- AGENT_HEADER
// role: code
// purpose: THE STUDIO CONTRACT on the page (okuro Studio rebuild, slice S1): the
//   flow doc v2 — ONE node shape and ONE wire shape, the twin of the server's
//   media/studio_doc.py — the kinds table the page draws every node's dots from
//   (GET /api/make/studio/kinds, media/studio_kinds.py: per MODEL the inputs it
//   takes, owner Q6 A) and a node's request preview (GET /api/make/flows/{id}/
//   nodes/{n}/request, media/studio_request.build: needs, refused, unused — what
//   the run will send). The page keeps no rule of its own about what fits: an
//   input takes what its `accepts` lists. A v1 doc (the old page's) is not
//   migrated: readDoc says it is old ("Made with the old Studio"), and oldView
//   SHOWS it read-only (owner 2026-11-28: opened, never saved, never run).
//   QUALITY (owner 2026-11-25, "flow wide default, node override"): the doc's
//   `quality` is the FLOW's; a node's own overrides it (qualityOf, the twin of
//   studio_doc.quality_of). A doc from before the flow had one: every stored
//   node quality was the page's own write, never his — readDoc drops them and
//   the flow is Quick. A new maker stores Make's pick for the flow's quality
//   (firstReady with the kind's `picks`); a model says what Best changes (`best`).
// index: ItemType | PropertyType | WireType | NodeKind | Quality | QUALITIES | FLOW_QUALITY |
//   StudioItem | StudioNode2 | Wire | StudioDoc2 | EMPTY_DOC | OLD_STUDIO | readDoc | oldView |
//   flowQuality | ownQuality | qualityOf | KindInput | KindModel | KindOutput | Kind |
//   KindsTable | NodeRequest | studioContractApi | findKind | findModel | inputOf | outputsOf |
//   outType | firstReady | wireId | OWN | ITEM | LAST_FRAME
// AGENT_HEADER_END -->
import { api } from "./api";

/** Items: what a node holds or makes (mask and depth are pictures to a wire, Q8 A). */
export type ItemType = "image" | "film" | "sound" | "text" | "3d" | "mask" | "depth";
/** Properties: one aspect of an item, an output of its own (owner Q1 C). */
export type PropertyType = "character" | "clothing" | "lighting" | "scene" | "angle" | "motion";
/** What a wire carries; `own` = a property word he typed himself (Q10 B). */
export type WireType = ItemType | PropertyType | "own";
export type NodeKind = "source" | "image" | "film" | "speech" | "music" | "sound" | "text" | "describe"
  | "upscale" | "combine" | "transcribe" | "shape" | "depth" | "cutout";
/** What a flow and a node run at (the server's studio_doc.QUALITIES). */
export type Quality = "quick" | "best";
export const QUALITIES: readonly Quality[] = ["quick", "best"];
/** The flow's quality when its doc names none (studio_doc.FLOW_QUALITY). */
export const FLOW_QUALITY: Quality = "quick";
const isQuality = (q: unknown): q is Quality => q === "quick" || q === "best";

/** The output of the item itself, of a film's last picture, and the prefix of his own words. */
export const ITEM = "item";
export const LAST_FRAME = "last_frame";
export const OWN = "own";
/** The Text node's first model and default (the server's studio_kinds.WRITTEN): his own words, never run. */
export const WRITTEN = "written";

/** A Library item a source holds (Q15 A): Made's id and medium; a kept Character or Place keeps its id. */
export interface StudioItem { asset: string; media: string; name: string; cast?: string }

/** One node — the ONE shape (media/studio_doc NODE_KEYS). A maker stores its model at creation. */
export interface StudioNode2 {
  id: string;
  kind: NodeKind;
  x: number;
  y: number;
  /** a maker: REQUIRED, the server's pick stored at creation — never implicit */
  model?: string;
  /** a source only */
  item?: StudioItem;
  /** a Text node: his words */
  text?: string;
  /** his edited reading per property output (Q7 C): {lighting: "low warm sun"} */
  said?: Record<string, string>;
  /** his own property words (Q10 B): each an output `own:<word>` */
  own?: string[];
  /** set through its menu only: what it runs at instead of the flow's quality */
  quality?: Quality;
  settings?: Record<string, unknown>;
  camera?: Record<string, unknown>;
}

/** THE wire: an output key of one node into an input key of the target's model. */
export interface Wire { id: string; from: { node: string; out: string }; to: { node: string; in: string } }

/** THE doc: `quality` = the FLOW's, what every maker runs at unless it was set its own. */
export interface StudioDoc2 { v: 2; quality?: Quality; nodes: StudioNode2[]; wires: Wire[] }

export const EMPTY_DOC: StudioDoc2 = { v: 2, quality: FLOW_QUALITY, nodes: [], wires: [] };

/** What a v1 doc says when it is opened or run (owner: no flow is in use — not migrated). */
export const OLD_STUDIO = "Made with the old Studio";

/** A stored doc as the page's flow: a v2 doc, an OLD one (shown as old, never edited), or null.
 *  A v2 doc from before the flow had a quality: its nodes' stored qualities were the page's own
 *  writes ("quick" on every new maker), never his — they go, and the flow is Quick (owner 2026-11-25). */
export function readDoc(doc: unknown): { doc: StudioDoc2 } | { old: true } | null {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  const d = doc as { v?: unknown; nodes?: unknown; wires?: unknown; quality?: unknown };
  if (!(d.v === 2 && Array.isArray(d.nodes) && Array.isArray(d.wires))) return { old: true };
  const v2 = doc as StudioDoc2;
  if (isQuality(d.quality)) return { doc: v2 };
  return { doc: { ...v2, quality: FLOW_QUALITY, nodes: v2.nodes.map(({ quality: _page, ...n }) => n) } };
}

/** A v1 doc (the old page's {v: 1, nodes, edges}) SHOWN on this canvas — read-only: it is kept as stored,
 *  never saved, never run, never migrated (owner 2026-11-28, "all rec": v2 opens saved v1 flows read-only).
 *  Its Words are Text nodes; an input, or a picture Thing, a source holding its item; words a Thing holds a
 *  Text node; a step a maker of the kind whose model runs its Module (its pinned model when that is one);
 *  a port wire a wire into the input of that name. What has no node here (an empty input, a step whose
 *  Module no kind runs, a role edge, a wire into an input the model lacks) is not drawn, only counted. */
export function oldView(doc: unknown, t: KindsTable | undefined): { doc: StudioDoc2; hidden: number } {
  type V1Node = { id?: unknown; kind?: unknown; x?: unknown; y?: unknown; text?: unknown; module?: unknown; engine?: unknown;
    asset?: { id?: unknown; media?: unknown; name?: unknown } | null; thing?: { asset?: { id?: unknown; name?: unknown } | null; text?: unknown } | null };
  type V1Edge = { id?: unknown; from?: unknown; to?: unknown; port?: unknown };
  const d = (doc && typeof doc === "object" ? doc : {}) as { nodes?: unknown; edges?: unknown };
  const raw = (Array.isArray(d.nodes) ? d.nodes : []) as V1Node[];
  const str = (v: unknown) => (typeof v === "string" ? v : "");
  const num = (v: unknown) => (typeof v === "number" && Number.isFinite(v) ? v : 0);
  const nodes: StudioNode2[] = [];
  let hidden = 0;
  for (const n of raw) {
    const id = str(n.id);
    const at = { id, x: num(n.x), y: num(n.y) };
    const thing = n.thing ?? null;
    if (!id) { hidden += 1; continue; }
    if (n.kind === "prompt") nodes.push({ ...at, kind: "text", text: str(n.text), model: WRITTEN });
    else if (n.kind === "input" && n.asset && str(n.asset.id)) {
      nodes.push({ ...at, kind: "source", item: { asset: str(n.asset.id), media: str(n.asset.media) || "image", name: str(n.asset.name) } });
    } else if (n.kind === "thing" && thing?.asset && str(thing.asset.id)) {
      nodes.push({ ...at, kind: "source", item: { asset: str(thing.asset.id), media: "image", name: str(thing.asset.name) } });
    } else if (n.kind === "thing" && str(thing?.text)) nodes.push({ ...at, kind: "text", text: str(thing?.text), model: WRITTEN });
    else if (n.kind === "module") {
      const kind = t?.kinds.find((k) => k.models.some((m) => m.module === n.module));
      const model = kind?.models.find((m) => m.id === n.engine) ?? kind?.models.find((m) => m.module === n.module);
      if (kind && model) nodes.push({ ...at, kind: kind.id, model: model.id });
      else hidden += 1;
    } else hidden += 1;
  }
  const by = new Map(nodes.map((n) => [n.id, n]));
  const wires: Wire[] = [];
  for (const e of (Array.isArray(d.edges) ? d.edges : []) as V1Edge[]) {
    const from = by.get(str(e.from));
    const to = by.get(str(e.to));
    const port = str(e.port);
    const input = to && findModel(t, to.kind, to.model)?.inputs.some((i) => i.key === port);
    if (!from || !to || !port || !input) { hidden += 1; continue; }
    wires.push({ id: wireId(from.id, ITEM, to.id, port), from: { node: from.id, out: ITEM }, to: { node: to.id, in: port } });
  }
  return { doc: { v: 2, quality: FLOW_QUALITY, nodes, wires }, hidden };
}

/** The FLOW's quality (studio_doc.flow_quality). */
export const flowQuality = (doc: Pick<StudioDoc2, "quality">): Quality => (isQuality(doc.quality) ? doc.quality : FLOW_QUALITY);
/** The quality a node was SET to, or null: it follows the flow (studio_doc.own_quality). */
export const ownQuality = (doc: Pick<StudioDoc2, "quality">, node: Pick<StudioNode2, "quality">): Quality | null =>
  (isQuality(doc.quality) && isQuality(node.quality) ? node.quality : null);
/** What a node runs at: its own quality, else the flow's (studio_doc.quality_of). */
export const qualityOf = (doc: Pick<StudioDoc2, "quality">, node: Pick<StudioNode2, "quality">): Quality =>
  ownQuality(doc, node) ?? flowQuality(doc);

/** The id of a wire: one per (output, input). */
export const wireId = (from: string, out: string, to: string, into: string) => `w_${from}_${out}_${to}_${into}`;

// ---- the kinds table (media/studio_kinds) ----------------------------------------
export interface KindInput {
  key: string;
  label: string;
  meaning: string;
  /** what it takes: the ONE connect rule */
  accepts: WireType[];
  required: boolean;
  /** how it reaches the model: a port of its Module, or a "use as" role */
  enters: { port: string } | { role: string };
  how: "exact" | "two_step" | "words";
  /** the run reads it into the words (Music's Film) */
  reads?: boolean;
}
export interface KindModel {
  id: string; name: string; module: string; waiting?: boolean; inputs: KindInput[];
  /** what Best changes for it, from its Recipe ("Best = steps 30 (Quick 20)", or "Best = Quick for this
   *  model"); absent: it has no quality (Combine, "Written by you") */
  best?: string;
}
export interface KindOutput { key: string; type: WireType; label: string }
export interface Kind {
  id: NodeKind;
  label: string;
  group: "make" | "write" | "finish" | null;
  makes: ItemType | null;
  outputs: KindOutput[];
  /** a source: its outputs by the type of the item it holds */
  outputs_by?: Partial<Record<ItemType, KindOutput[]>>;
  models: KindModel[];
  /** a kind with no model: "No model for this yet" (D2 A) */
  says?: string;
  /** a maker kind: Make's pick for each quality — a new node stores the one of its flow's quality */
  picks?: Partial<Record<Quality, string | null>>;
}
export interface KindsTable { kinds: Kind[] }

/** A node's request now (media/studio_request.build) — what Run sends, and why it cannot. */
export interface NodeRequest {
  node: string;
  path: "plain" | "role" | null;
  ability: string | null;
  engine: string | null;
  words: string;
  files: Record<string, string>;
  roles: unknown[];
  lines: string[];
  settings: Record<string, unknown>;
  quality: string | null;
  /** a required input with nothing connected: "Needs Start frame" — Run stays off */
  needs: string[];
  /** it cannot be made as drawn, in plain words — Run stays off */
  refused: string[];
  /** a connection its model does not take: it stays, dimmed (Q6 A) */
  unused: { wire: string; in: string; says: string }[];
  badges: Record<string, { how: string }>;
  /** a reading or a frame is not there yet: the run reads it first */
  waiting: boolean;
  /** a connected input holds nothing yet: the run makes it first (Q11 A) */
  after: string[];
}

const enc = encodeURIComponent;
export const studioContractApi = {
  kinds: () => api<KindsTable>("/api/make/studio/kinds"),
  request: (flow: string, node: string) => api<NodeRequest>(`/api/make/flows/${enc(flow)}/nodes/${enc(node)}/request`),
};

export const findKind = (t: KindsTable | undefined, kind: string | undefined): Kind | undefined =>
  t?.kinds.find((k) => k.id === kind);
export const findModel = (t: KindsTable | undefined, kind: string | undefined, model: string | undefined): KindModel | undefined =>
  findKind(t, kind)?.models.find((m) => m.id === model);
export const inputOf = (m: KindModel | undefined, key: string): KindInput | undefined => m?.inputs.find((i) => i.key === key);
/** The model a new node of `kind` stores at creation (studio_kinds.first_ready): Make's pick for the
 *  flow's `quality` when it is ready, else the first ready one (no quality: the first ready one). */
export function firstReady(t: KindsTable | undefined, kind: string, quality?: Quality): KindModel | undefined {
  const k = findKind(t, kind);
  const ready = (k?.models ?? []).filter((m) => !m.waiting);
  const pick = quality ? k?.picks?.[quality] : undefined;
  return ready.find((m) => m.id === pick) ?? ready[0];
}

/** A node's outputs: a source's by its item, his own words after them; any other its kind's. */
export function outputsOf(t: KindsTable | undefined, node: StudioNode2, mediumType: (media: string) => ItemType): KindOutput[] {
  const kind = findKind(t, node.kind);
  if (node.kind === "source") {
    const base = node.item ? kind?.outputs_by?.[mediumType(node.item.media)] ?? [] : [];
    return [...base, ...(node.own ?? []).map((w) => ({ key: `${OWN}:${w}`, type: "own" as const, label: w }))];
  }
  return kind?.outputs ?? [];
}

/** What output `out` of `node` carries, or undefined: it has none. */
export function outType(t: KindsTable | undefined, node: StudioNode2, out: string, mediumType: (media: string) => ItemType): WireType | undefined {
  return outputsOf(t, node, mediumType).find((o) => o.key === out)?.type;
}
