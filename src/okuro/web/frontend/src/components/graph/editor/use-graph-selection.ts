// <!-- AGENT_HEADER
// role: code
// purpose: SELECTION shared by the graph editors — derived from the canvas's
//   own `node.selected`, never kept as a second copy.
// AGENT_HEADER_END -->
import React from "react";

interface Selectable {
  id: string;
  selected?: boolean;
}

export interface GraphSelection<N extends Selectable> {
  /** Every selected node, in canvas order. */
  nodes: N[];
  count: number;
  /** The node when exactly ONE is selected — what an inspector edits. */
  single: N | null;
}

/**
 * One selection source.
 *
 * React Flow already knows what is selected — click, shift-drag box, ctrl /
 * cmd-click all write `node.selected`. /workflows kept its own `selectedId`
 * beside that, set from onNodeClick only, so a box or a ctrl-click selected
 * nodes on the canvas that its side panel never heard of (parity audit,
 * 2026-10-11). Derive, do not mirror: a second copy is a second truth.
 */
export function useGraphSelection<N extends Selectable>(nodes: readonly N[]): GraphSelection<N> {
  return React.useMemo(() => {
    const sel = nodes.filter((n) => n.selected);
    return { nodes: sel, count: sel.length, single: sel.length === 1 ? sel[0]! : null };
  }, [nodes]);
}
