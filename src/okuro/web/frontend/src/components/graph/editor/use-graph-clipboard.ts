// <!-- AGENT_HEADER
// role: code
// purpose: COPY / PASTE / DUPLICATE shared by the graph editors — the selected
//   nodes plus the edges between them, pasted with fresh ids, selected, and
//   placed by the one placement rule (free-spot: beside the copy, never on a
//   node — D1's class, 2026-11-24).
// AGENT_HEADER_END -->
import React from "react";
import { blockBox, freeSpot, type Box } from "./free-spot";

interface ClipNode {
  id: string;
  selected?: boolean;
  position?: { x: number; y: number };
  style?: { opacity?: unknown };
  /** React Flow's: a child's position is relative to this node */
  parentId?: string;
  /** React Flow's measured size — what the placement measures against */
  measured?: { width?: number; height?: number };
  width?: number;
  height?: number;
}
interface ClipEdge {
  id: string;
  source: string;
  target: string;
  sourceHandle?: string | null;
  targetHandle?: string | null;
}

/** handle id → new handle id, for one pasted node */
export type PortRemap = Record<string, string>;

export interface GraphClipboardOptions<N extends ClipNode, E extends ClipEdge> {
  /** Live reads — refs, never render-time state. */
  getNodes: () => N[];
  getEdges: () => E[];
  setNodes: (fn: (ns: N[]) => N[]) => void;
  setEdges: (fn: (es: E[]) => E[]) => void;
  /** A fresh, unique id for a pasted node or edge; `base` is the copied one's. */
  newId: (base: string, kind: "node" | "edge") => string;
  /** A view's own rewrite of a pasted node, AFTER id/position/selection are
   *  set (/flow: a group's members and ports). Return a handle remap when the
   *  node's handle ids changed, so edges into it are rewired. */
  prepare?: (pasted: N, original: N) => PortRemap | void;
  /** After the paste landed — refresh internals, mark dirty, fit containers. */
  afterPaste?: (pasted: N[]) => void;
  onFlash?: (msg: string) => void;
  /** "node" (/flow) or "part" (/workflows), for the status line. */
  noun?: string;
}

/** Each paste of the same clip is meant this much further down-right; the
 *  placement rule then moves it to the nearest spot no node covers. */
export const PASTE_OFFSET = 40;

const boxOf = (n: ClipNode, at = n.position ?? { x: 0, y: 0 }): Box =>
  ({ x: at.x, y: at.y, w: n.measured?.width ?? n.width ?? 0, h: n.measured?.height ?? n.height ?? 0 });

/**
 * One clipboard, every editor — /flow's copy/paste lifted out, its group
 * handling passed back in as `prepare` (owner ruling 2026-10-11, option A,
 * step 3).
 */
export function useGraphClipboard<N extends ClipNode, E extends ClipEdge>(opts: GraphClipboardOptions<N, E>) {
  const clip = React.useRef<{ nodes: N[]; edges: E[]; shift: number } | null>(null);
  const live = React.useRef(opts);
  live.current = opts;

  const plural = (n: number) => (live.current.noun || "node") + (n > 1 ? "s" : "");
  const clone = <T,>(v: T): T => JSON.parse(JSON.stringify(v));

  const copy = React.useCallback((): boolean => {
    const o = live.current;
    const s = o.getNodes().filter((n) => n.selected);
    if (!s.length) return false;
    const ids = new Set(s.map((n) => n.id));
    const inner = o.getEdges().filter((e) => ids.has(e.source) && ids.has(e.target));
    clip.current = {
      nodes: s.map((n) => clone({ ...n, selected: false })),
      edges: inner.map((e) => clone(e)),
      shift: 0,
    };
    o.onFlash?.("copied " + s.length + " " + plural(s.length));
    return true;
  }, []);

  const paste = React.useCallback((): boolean => {
    const o = live.current;
    const c = clip.current;
    if (!c || !c.nodes.length) return false;
    c.shift += PASTE_OFFSET;
    const idmap: Record<string, string> = {};
    const portRemap: Record<string, PortRemap> = {};
    // Where it goes (D1's class): one block per frame (the canvas, or the
    // parent a child sits in — a pasted node keeps its parentId), meant
    // PASTE_OFFSET further down-right per paste, and moved as a whole to the
    // nearest spot no node of that frame covers; inside a block nothing moves.
    const onCanvas = o.getNodes();
    const delta: Record<string, { x: number; y: number }> = {};
    const frames = new Map<string, N[]>();
    for (const n of c.nodes) {
      const f = n.parentId ?? "";
      frames.set(f, [...(frames.get(f) ?? []), n]);
    }
    for (const [f, roots] of frames) {
      const block = blockBox(roots.map((n) => boxOf(n, { x: (n.position?.x ?? 0) + c.shift, y: (n.position?.y ?? 0) + c.shift })))!;
      const others = onCanvas.filter((n) => (n.parentId ?? "") === f).map((n) => boxOf(n));
      const spot = freeSpot(block, block, others);
      for (const n of roots) delta[n.id] = { x: spot.x - block.x + c.shift, y: spot.y - block.y + c.shift };
    }
    const pasted = c.nodes.map((orig) => {
      const nn = clone(orig);
      const nid = o.newId(nn.id, "node");
      idmap[nn.id] = nid;
      nn.id = nid;
      nn.selected = true;
      const d = delta[orig.id]!;
      nn.position = {
        x: (nn.position ? nn.position.x : 0) + d.x,
        y: (nn.position ? nn.position.y : 0) + d.y,
      };
      if (nn.style) nn.style.opacity = undefined;
      const pr = o.prepare?.(nn, orig);
      if (pr) portRemap[orig.id] = pr;
      return nn;
    });
    const pastedEdges = c.edges.map((e) => {
      let sh = e.sourceHandle;
      let th = e.targetHandle;
      if (sh && portRemap[e.source]?.[sh]) sh = portRemap[e.source]![sh];
      if (th && portRemap[e.target]?.[th]) th = portRemap[e.target]![th];
      return {
        ...e,
        id: o.newId(e.id, "edge"),
        source: idmap[e.source] || e.source,
        target: idmap[e.target] || e.target,
        sourceHandle: sh,
        targetHandle: th,
      };
    });
    o.setNodes((ns) => ns.map((n): N => ({ ...n, selected: false })).concat(pasted));
    o.setEdges((es) => es.concat(pastedEdges));
    o.afterPaste?.(pasted);
    o.onFlash?.("pasted " + pasted.length + " " + plural(pasted.length));
    return true;
  }, []);

  /** Copy the selection, then paste it — offset and reselected. */
  const duplicate = React.useCallback(() => {
    if (!copy()) {
      live.current.onFlash?.("select a " + (live.current.noun || "node") + " first");
      return;
    }
    paste();
  }, [copy, paste]);

  return { copy, paste, duplicate };
}
