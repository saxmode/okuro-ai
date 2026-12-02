// <!-- AGENT_HEADER
// role: code
// purpose: WHERE THE DOCK IS IN A GRAPH EDITOR (component.dock element mode, plan
//   e4390f7c §2.7, the okuro-action-bar M3) — one answer for /flow and /workflows:
//   one picked node (found, outlined, brought into the part of the canvas the chrome
//   leaves free FIRST — the camera, never a scroll — then the bar flies), several
//   picked nodes (the box around them all), or one picked connection. React Flow owns
//   clicks and the pan, so useDockSelection runs with native:false; Esc deselects
//   (armed only while this pane is on screen, never from a field). The bar holds the
//   selection while any of it is in sight and goes home while the person's pan or
//   zoom has it out of sight: in these editors a selection also holds the inspector,
//   so a pan never drops it (a deliberate difference from Studio, which deselects).
// index: GraphDockPick | GraphDockTarget | GraphDockOptions | useGraphDock
// AGENT_HEADER_END -->
import { useReactFlow, useStore, type ReactFlowState } from "@xyflow/react";
import * as React from "react";

import { useInsetView } from "@/components/graph/canvas";
import { useDockSelection, type DockAnchor } from "@/components/ui/dock";

/** What is picked on the canvas: React Flow's own node.selected, and a connection. */
export interface GraphDockPick {
  nodes: readonly string[];
  /** the one picked connection — counts only while no node is picked */
  edge?: string | null;
}

/** Where the Dock is: the key it is at (stable per pick) and the box it flies to. */
export type GraphDockTarget =
  | { kind: "node"; key: string; id: string; element: HTMLElement }
  | { kind: "nodes"; key: string; ids: string[]; element: DockAnchor }
  | { kind: "edge"; key: string; id: string; element: HTMLElement };

export interface GraphDockOptions {
  /** the person asked to go home (Esc): deselect everything */
  onClear(how: string): void;
  /** this pane is the one on screen (usePaneKeyboardArmed) */
  armed: boolean;
}

const SEP = "\u0001";

function nodeEl(box: HTMLElement | null, id: string): HTMLElement | null {
  return box?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`) ?? null;
}

/** The box around every picked node, read live (they move while dragged). */
function unionOf(box: HTMLElement | null, ids: readonly string[]): DOMRect {
  let l = Infinity, t = Infinity, r = -Infinity, b = -Infinity;
  for (const id of ids) {
    const e = nodeEl(box, id)?.getBoundingClientRect();
    if (!e) continue;
    l = Math.min(l, e.left); t = Math.min(t, e.top); r = Math.max(r, e.right); b = Math.max(b, e.bottom);
  }
  if (l === Infinity) { l = 0; t = 0; r = 0; b = 0; }
  return { left: l, top: t, right: r, bottom: b, x: l, y: t, width: r - l, height: b - t, toJSON: () => ({}) } as DOMRect;
}

export function useGraphDock(
  containerRef: React.RefObject<HTMLElement | null>,
  pick: GraphDockPick,
  opts: GraphDockOptions,
): GraphDockTarget | null {
  const rf = useReactFlow();
  const view = useInsetView();
  const one = pick.nodes.length === 1 ? pick.nodes[0]! : null;
  const edge = !pick.nodes.length && pick.edge ? pick.edge : null;
  const hookKey = one ? `n:${one}` : edge ? `e:${edge}` : null;
  const many = pick.nodes.length > 1 ? pick.nodes.join(SEP) : null;

  const sel = useDockSelection(containerRef, null, {
    native: false,
    find: (k) => {
      const box = containerRef.current;
      const id = k.slice(2);
      if (k.startsWith("e:")) return box?.querySelector<HTMLElement>(`.react-flow__edge[data-id="${CSS.escape(id)}"]`) ?? null;
      return nodeEl(box, id);
    },
    // half visible: the camera brings it into the free part first (a programmatic move never deselects)
    reveal: (el) => {
      const r = el.getBoundingClientRect();
      if (!r.width && !r.height) return undefined;
      const a = rf.screenToFlowPosition({ x: r.left, y: r.top });
      const z = rf.screenToFlowPosition({ x: r.right, y: r.bottom });
      return view.reveal({ x: a.x, y: a.y, w: z.x - a.x, h: z.y - a.y }, { duration: 200 });
    },
  });
  const { select, clear } = sel;
  React.useEffect(() => { if (hookKey) select(hookKey); else clear("deselect"); }, [hookKey, select, clear]);

  const anchor = React.useMemo<DockAnchor | null>(() => {
    if (!many) return null;
    const ids = many.split(SEP);
    return { getBoundingClientRect: () => unionOf(containerRef.current, ids) };
  }, [many, containerRef]);

  const element: HTMLElement | DockAnchor | null = many ? anchor
    : sel.selected && sel.selected.key === hookKey ? sel.selected.element : null;

  // in sight? Worked out in the canvas's own store (flow box × the camera), so the editor
  // re-renders only when the answer flips, never on every frame of a pan. A connection is
  // in sight while one of its ends is; a canvas nothing laid out (a test's jsdom) counts
  // as in sight.
  const watched = many ?? one ?? edge ?? "";
  const inSight = useStore(React.useCallback((s: ReactFlowState) => {
    if (!watched || !s.width || !s.height) return true;
    const ids = many ? many.split(SEP) : one ? [one] : (() => {
      const e = s.edgeLookup.get(watched);
      return e ? [e.source, e.target] : [];
    })();
    const [tx, ty, k] = s.transform;
    for (const id of ids) {
      const n = s.nodeLookup.get(id);
      if (!n) continue;
      // not measured yet: nothing says it is out of sight
      if (!n.measured?.width || !n.measured?.height) return true;
      const p = n.internals.positionAbsolute;
      const l = p.x * k + tx, t = p.y * k + ty;
      const r = l + n.measured.width * k, b = t + n.measured.height * k;
      if (r > 0 && l < s.width && b > 0 && t < s.height) return true;
    }
    return !ids.length;
  }, [watched, many, one]));

  // Esc goes home: deselect (never from a field, never while a Dock tool has it — the Dock
  // takes Esc first, in the capture phase, and stops it)
  const clearRef = React.useRef(opts.onClear);
  clearRef.current = opts.onClear;
  const picked = !!(one || many || edge);
  React.useEffect(() => {
    if (!opts.armed || !picked) return undefined;
    const key = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || e.defaultPrevented) return;
      const t = e.target;
      if (t instanceof HTMLElement && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))) return;
      clearRef.current("Esc");
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  }, [opts.armed, picked]);

  const target: GraphDockTarget | null = !element || !inSight ? null
    : many && anchor ? { kind: "nodes", key: `m:${many}`, ids: many.split(SEP), element: anchor }
    : one ? { kind: "node", key: hookKey!, id: one, element: element as HTMLElement }
    : edge ? { kind: "edge", key: hookKey!, id: edge, element: element as HTMLElement }
    : null;
  // a pick moving to another node while the camera brings it into view (pending): the target before
  // stays, so the bar goes A → B in one move, never through home; out of sight still goes home
  const lastTarget = React.useRef<GraphDockTarget | null>(null);
  if (target) lastTarget.current = target;
  else if (!picked) lastTarget.current = null;
  if (target) return target;
  const prev = lastTarget.current;
  const prevEl = prev && prev.kind !== "nodes" ? prev.element : null;
  if (prev && sel.pending && (!prevEl || prevEl.isConnected)) return prev;
  return null;
}
