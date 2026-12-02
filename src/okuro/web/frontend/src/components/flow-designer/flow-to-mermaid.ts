// <!-- AGENT_HEADER
// role: code
// purpose: flowToMermaid — pure converter from an okuro-flow graph (the collapsed
//   serialize() form: nodes + edges, groups folded with data.members/innerEdges and
//   go_/gi_ proxy handles) into Mermaid `flowchart` source. okuro-flow is a visualizer,
//   not a flowchart engine — ports/positions have no Mermaid equivalent and are dropped;
//   nodes, edges, edge labels, category shapes/colours, and nested groups are preserved.
// AGENT_HEADER_END -->

import { CAT } from "@/components/graph/nodes";
import { resolvePaint } from "@/lib/palette";

/** The collapsed serialize() form this reads — only the fields it uses. Everything else rides along. */
export interface MermaidNode {
  id: string;
  type?: string;
  data?: {
    title?: string;
    tag?: string;
    cat?: string;
    images?: ({ id?: string } | null)[];
    /** a collapsed group's members (groups nest) and the edges between them */
    members?: MermaidNode[];
    innerEdges?: MermaidEdge[];
    [k: string]: unknown;
  };
}
export interface MermaidEdge {
  id?: string;
  source?: string | null;
  target?: string | null;
  sourceHandle?: string | null;
  targetHandle?: string | null;
  data?: { label?: string; _oout?: string; _oin?: string; [k: string]: unknown };
}
export interface MermaidGraph { nodes?: MermaidNode[]; edges?: MermaidEdge[] }
export interface MermaidOptions {
  direction?: "LR" | "TB" | "RL" | "BT";
  accent?: string;
}

type Shaped = "process" | "input" | "output" | "decision" | "note" | "group";
// category -> Mermaid node shape. {0} is the quoted label.
const SHAPE: Record<Shaped, (l: string) => string> = {
  process: (l) => `["${l}"]`, // rectangle
  input: (l) => `(["${l}"])`, // stadium — entry
  output: (l) => `[/"${l}"/]`, // parallelogram — exit
  decision: (l) => `{"${l}"}`, // rhombus — branch
  note: (l) => `>"${l}"]`, // flag — annotation
  group: (l) => `["${l}"]`, // unused (groups become subgraphs) — fallback only
};

// category -> stroke/fill for classDef fidelity. Mermaid classDef needs a
// LITERAL colour, so the canvas's own value — the design engine var in
// graph.ts CAT (owner ruling 2026-10-05) — is resolved against the live sheet
// at generation time. The engine declares --category-N and the foreground
// ladder on :root, so reading the document root finds them (the old
// --fd-cat-* aliases are scoped to the canvas and always missed here).
// The categories that get a classDef (groups become subgraphs, titles/mdnotes
// are plain text).
const STYLED_CATS = new Set(["process", "input", "output", "decision", "note"]);

function resolveCat(cat: string): string {
  return resolvePaint((CAT as Record<string, string>)[cat] || CAT.group);
}

// Mermaid ids must be alnum/underscore. okuro ids already are, but coerce defensively
// and guarantee a leading letter so numeric-led ids never break the parser.
const mid = (id: unknown): string => {
  const s = String(id).replace(/[^A-Za-z0-9_]/g, "_");
  return /^[A-Za-z_]/.test(s) ? s : "n_" + s;
};

// escape a label for inside Mermaid quotes: kill double-quotes, flatten newlines to <br/>
const esc = (s: unknown): string =>
  String(s == null ? "" : s)
    .replace(/"/g, "&quot;")
    .replace(/\s*\n\s*/g, "<br/>")
    .trim();

// decode a go_/gi_ proxy handle back to the real member id it points at.
// handle shape: "go_<memberId>__<port>" / "gi_<memberId>__<port>" (graph.ts::decode).
const proxyMember = (handle: unknown): string | null => {
  if (typeof handle !== "string") return null;
  if (handle.indexOf("go_") !== 0 && handle.indexOf("gi_") !== 0) return null;
  const r = handle.slice(3);
  const i = r.indexOf("__");
  return i < 0 ? r : r.slice(0, i);
};

// Mermaid has no image or icon-library node, so node media degrades to a
// count under the label: the export still says a node HAS screenshots. The
// icon (an okuro icon-library id) has no Mermaid equivalent and is dropped.
const labelOf = (n: MermaidNode | undefined): string => {
  const d = n?.data || {};
  const base = esc(d.title || d.tag || n?.id || "node");
  const shots = Array.isArray(d.images) ? d.images.filter((i) => i && i.id).length : 0;
  if (!shots || n?.type === "group") return base;
  return `${base}<br/><small>${shots} screenshot${shots === 1 ? "" : "s"}</small>`;
};

/**
 * flowToMermaid(graph, opts?) -> string
 *   graph: { nodes, edges } in collapsed serialize() form. Nested collapsed groups
 *          (type:"group" with data.members + data.innerEdges) recurse into subgraphs.
 *   opts.direction: "LR" (default) | "TB" | "RL" | "BT"
 *   opts.accent: CSS colour for edge strokes (resolved --color-accent) — edges
 *                inherit the user's accent, mirroring the canvas. Category node
 *                hues stay semantic and are unaffected.
 */
export function flowToMermaid(graph: MermaidGraph | null | undefined, opts: MermaidOptions = {}): string {
  const dir = opts.direction || "LR";
  const nodes = (graph && graph.nodes) || [];
  const edges = (graph && graph.edges) || [];

  const lines = [`flowchart ${dir}`];
  const usedCats = new Set<string>();
  const classOf: [string, string][] = []; // [mermaidId, cat]
  const allEdges: MermaidEdge[] = []; // flattened real edges (real ids, proxy handles decoded)

  // emit one node (or recurse a group into a subgraph). `indent` is cosmetic.
  const emitNode = (n: MermaidNode, indent: number): void => {
    const pad = "  ".repeat(indent);
    const id = mid(n.id);

    if (n.type === "group") {
      // subgraph header carries the group title; members render inside, recursively.
      lines.push(`${pad}subgraph ${id}["${labelOf(n)}"]`);
      lines.push(`${pad}  direction ${dir}`);
      const members = (n.data && n.data.members) || [];
      members.forEach((m) => emitNode(m, indent + 1));
      lines.push(`${pad}end`);
      usedCats.add("group");
      classOf.push([id, "group"]);
      // inner edges live between real member ids — collect for the flat edge pass
      ((n.data && n.data.innerEdges) || []).forEach((e) => allEdges.push(e));
      return;
    }

    const cat = (n.data && n.data.cat) || "process";
    const shape = (SHAPE[cat as Shaped] || SHAPE.process)(labelOf(n));
    lines.push(`${pad}${id}${shape}`);
    if (STYLED_CATS.has(cat)) {
      usedCats.add(cat);
      classOf.push([id, cat]);
    }
  };

  nodes.forEach((n) => emitNode(n, 0));
  edges.forEach((e) => allEdges.push(e));

  // edges: decode proxy handles back to the real member node so arrows cross
  // subgraph boundaries to the actual node rather than the group shell.
  const seen = new Set<string>();
  allEdges.forEach((e) => {
    if (!e || e.source == null || e.target == null) return;
    // collapsed groups expose merged handles; the real member id lives in the
    // stashed proxy (data._oout/_oin). Fall back to legacy gi_/go_ handles.
    const src = proxyMember((e.data && e.data._oout) || e.sourceHandle) || e.source;
    const tgt = proxyMember((e.data && e.data._oin) || e.targetHandle) || e.target;
    const key = `${src}->${tgt}::${(e.data && e.data.label) || ""}::${e.id || ""}`;
    if (seen.has(key)) return;
    seen.add(key);
    const a = mid(src);
    const b = mid(tgt);
    const lbl = e.data && e.data.label ? `|"${esc(e.data.label)}"|` : "";
    lines.push(`  ${a} -->${lbl} ${b}`);
  });

  // classDefs for category colours (visualizer parity with the canvas)
  if (usedCats.size) {
    lines.push("");
    usedCats.forEach((cat) => {
      const c = resolveCat(cat); // canonical --fd-cat-* with hex fallback
      // A 13 % wash of the hue for the fill, and the ground's body ink for the
      // text — both from the engine, resolved like the hue.
      const ink = resolvePaint("var(--color-foreground-primary)");
      const fill = /^#[0-9a-f]{6}$/i.test(c) ? `${c}22` : c;
      lines.push(`  classDef ${cat} stroke:${c},stroke-width:1.5px,color:${ink},fill:${fill}`);
    });
    classOf.forEach(([id, cat]) => lines.push(`  class ${id} ${cat}`));
  }

  // Edges inherit the user's chosen accent — mirrors the canvas, where every edge
  // is stroked with the resolved --color-accent. Category node hues stay semantic.
  if (opts.accent) {
    lines.push("");
    lines.push(`  linkStyle default stroke:${opts.accent},stroke-width:1.7px;`);
  }

  return lines.join("\n");
}
