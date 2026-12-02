// <!-- AGENT_HEADER
// role: code
// purpose: The canvas view of the ONE stored Prompt (owner decision 119d44b4
//   Q4: the canvas comes later, the stored Prompt is canvas-ready NOW). Two
//   pure mappings: Prompt -> graph (list / AI-list nodes, the Prompt node
//   whose "data" input ports are its sets, the model node; edges) and graph ->
//   Prompt. graph -> Prompt -> graph and Prompt -> graph -> Prompt are
//   identical (prompt-sets-graph.test.ts, over the study's three examples).
//   Node positions are view state and live ONLY in Prompt.layout.nodes. No
//   canvas UI here (P7 draws it with components/graph). Nothing here names a
//   Module, a model or a list.
// index: PROMPT_NODE | MODEL_NODE | listNodeId | SetGraph | ListInfo |
//   promptToGraph | graphToPrompt
// AGENT_HEADER_END -->
import type {
  ListOrigin, PromptExclusion, PromptModel, PromptSegment, PromptSetSpec, SetRule,
} from "./make-api";

export const PROMPT_NODE = "prompt";
export const MODEL_NODE = "model";
const LIST_PREFIX = "list:";
export const listNodeId = (listId: string) => `${LIST_PREFIX}${listId}`;

/** A port as components/graph keeps it: typed "data", in or out. */
export interface GraphPort {
  id: string;
  label: string;
  t: "data";
  dir: "in" | "out";
}

export interface XY {
  x: number;
  y: number;
}

/** What a list node shows; the Prompt never stores it (the library does). */
export interface ListInfo {
  name: string;
  size: number;
  origin: ListOrigin;
  /** AI lists: asked, got, said "Looks right" */
  asked?: number | null;
  got?: number | null;
  checked?: boolean;
}

export interface ListNode {
  id: string;
  type: "list" | "ai-list";
  position?: XY;
  data: { list: string; info: ListInfo | null; ports: [GraphPort] };
}

/** A port's settings — the one rule editor edits exactly these. */
export type PortSettings = Omit<PromptSetSpec, "id" | "list">;

export interface PromptNode {
  id: typeof PROMPT_NODE;
  type: "prompt";
  position?: XY;
  data: {
    name: string;
    pick_seed: number;
    segments: PromptSegment[];
    exclusions: PromptExclusion[];
    /** port id (= set id) -> its settings */
    sets: Record<string, PortSettings>;
    /** one "data" input per set (in the Prompt's order), then the output */
    ports: GraphPort[];
  };
}

export interface ModelNode {
  id: typeof MODEL_NODE;
  type: "model";
  position?: XY;
  data: { module: string; quality: string | null; ports: [GraphPort] };
}

export type SetGraphNode = ListNode | PromptNode | ModelNode;

export interface SetGraphEdge {
  id: string;
  source: string;
  sourceHandle: "out";
  target: string;
  targetHandle: string;
}

export interface SetGraph {
  nodes: SetGraphNode[];
  edges: SetGraphEdge[];
  /** layout keys other than node positions, kept as they were */
  view: Record<string, unknown>;
}

const OUT: GraphPort = { id: "out", label: "", t: "data", dir: "out" };
const IN: GraphPort = { id: "in", label: "", t: "data", dir: "in" };

const edgeId = (source: string, target: string, handle: string) => `${source}->${target}:${handle}`;

function positionsOf(layout: Record<string, unknown>): Record<string, XY> {
  const nodes = layout.nodes;
  return nodes && typeof nodes === "object" ? (nodes as Record<string, XY>) : {};
}

const at = (pos: Record<string, XY>, id: string) => (pos[id] ? { position: { ...pos[id]! } } : {});

/** The Prompt as a graph. `lists` decorates list nodes (name, size, AI facts);
 *  a list placed on the canvas but used by no set stays, from the layout. */
export function promptToGraph(p: PromptModel, lists: Record<string, ListInfo> = {}): SetGraph {
  const { nodes: _positions, ...view } = p.layout;
  const pos = positionsOf(p.layout);
  const used: string[] = [];
  for (const s of p.sets) if (!used.includes(s.list)) used.push(s.list);
  const placed = Object.keys(pos)
    .filter((k) => k.startsWith(LIST_PREFIX))
    .map((k) => k.slice(LIST_PREFIX.length))
    .filter((id) => !used.includes(id));

  const listNodes: ListNode[] = [...used, ...placed].map((id) => {
    const info = lists[id] ?? null;
    return {
      id: listNodeId(id),
      type: info?.origin === "ai" ? "ai-list" : "list",
      ...at(pos, listNodeId(id)),
      data: { list: id, info, ports: [OUT] },
    };
  });
  const promptNode: PromptNode = {
    id: PROMPT_NODE,
    type: "prompt",
    ...at(pos, PROMPT_NODE),
    data: {
      name: p.name,
      pick_seed: p.pick_seed,
      segments: p.segments.map((s) => ({ ...s })),
      exclusions: p.exclusions.map((e) => ({ ...e })),
      sets: Object.fromEntries(p.sets.map(({ id, list: _list, ...settings }) =>
        [id, { ...settings, weights: { ...settings.weights } }])),
      ports: [...p.sets.map((s): GraphPort => ({ id: s.id, label: s.name, t: "data", dir: "in" })), OUT],
    },
  };
  const nodes: SetGraphNode[] = [...listNodes, promptNode];
  const edges: SetGraphEdge[] = p.sets.map((s) => ({
    id: edgeId(listNodeId(s.list), PROMPT_NODE, s.id),
    source: listNodeId(s.list), sourceHandle: "out", target: PROMPT_NODE, targetHandle: s.id,
  }));
  if (p.module !== null) {
    nodes.push({
      id: MODEL_NODE, type: "model", ...at(pos, MODEL_NODE),
      data: { module: p.module, quality: p.quality, ports: [IN] },
    });
    edges.push({
      id: edgeId(PROMPT_NODE, MODEL_NODE, "in"),
      source: PROMPT_NODE, sourceHandle: "out", target: MODEL_NODE, targetHandle: "in",
    });
  }
  return { nodes, edges, view };
}

/** The graph as the stored Prompt. Throws a plain sentence when the graph
 *  cannot be one Prompt (no Prompt node, a set with no list wired in). */
export function graphToPrompt(g: SetGraph): PromptModel {
  const prompts = g.nodes.filter((n): n is PromptNode => n.type === "prompt");
  if (prompts.length !== 1) throw new Error("a canvas holds exactly one Prompt node");
  const pn = prompts[0]!;
  const byId = new Map(g.nodes.map((n) => [n.id, n]));

  const sets: PromptSetSpec[] = pn.data.ports.filter((port) => port.dir === "in").map((port) => {
    const wire = g.edges.find((e) => e.target === pn.id && e.targetHandle === port.id);
    const src = wire ? byId.get(wire.source) : undefined;
    if (!src || (src.type !== "list" && src.type !== "ai-list")) {
      throw new Error(`the set “${port.label}” has no list wired in`);
    }
    const settings = pn.data.sets[port.id];
    if (!settings) throw new Error(`the set “${port.label}” has no settings`);
    const rule: SetRule = settings.rule;
    return {
      id: port.id, name: settings.name, list: src.data.list, rule, n: settings.n,
      fixed: settings.fixed, weights: { ...settings.weights },
    };
  });

  const toModel = g.edges.find((e) => e.source === pn.id && byId.get(e.target)?.type === "model");
  const model = toModel ? (byId.get(toModel.target) as ModelNode) : null;

  const positions: Record<string, XY> = {};
  for (const n of g.nodes) if (n.position) positions[n.id] = { ...n.position };
  const layout: Record<string, unknown> = { ...g.view };
  if (Object.keys(positions).length) layout.nodes = positions;

  return {
    name: pn.data.name,
    module: model ? model.data.module : null,
    quality: model ? model.data.quality : null,
    pick_seed: pn.data.pick_seed,
    segments: pn.data.segments.map((s) => ({ ...s })),
    sets,
    exclusions: pn.data.exclusions.map((e) => ({ ...e })),
    layout,
  };
}
