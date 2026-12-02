// <!-- AGENT_HEADER
// role: code
// purpose: THE FLOWING WIRE — one wire state of the shared graph module (owner
//   2026-11-25, "B"): a wire into a node that is making something flows from its
//   source to its target. The look lives in graph.css (.fd-wire-flowing), built
//   from design-engine values only; reduced motion holds it still. Any React Flow
//   mount marks its wires with flowingWires(); Studio is the first.
// index: FLOWING_WIRE | flowingWires
// AGENT_HEADER_END -->
import type { Edge } from "@xyflow/react";

/** The class a flowing wire carries (graph.css). */
export const FLOWING_WIRE = "fd-wire-flowing";

/** Every wire whose TARGET is making something flows; the others stay as they are.
 *  Nothing making = the same array back, so React Flow keeps its edge references.
 *  React Flow's own `animated` dash is turned off on a flowing wire: one look, the engine's. */
export function flowingWires<E extends Edge>(edges: E[], making: (nodeId: string) => boolean): E[] {
  if (!edges.some((e) => making(e.target))) return edges;
  return edges.map((e) => (making(e.target)
    ? { ...e, animated: false, className: e.className ? `${e.className} ${FLOWING_WIRE}` : FLOWING_WIRE }
    : e));
}
