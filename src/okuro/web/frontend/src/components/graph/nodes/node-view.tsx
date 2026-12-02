// <!-- AGENT_HEADER
// role: code
// purpose: The per-view configuration ONE node component takes, so /flow,
//   /workflows and the orchestrator's run view share it instead of each
//   re-implementing the same card. Business logic as data, not as branches.
// AGENT_HEADER_END -->
import { paintOf } from "@/lib/palette";
import React from "react";

/** Which slots a view lets an author edit by double-clicking ON the node.
 *  Named for the SLOT, not the data key — /workflows' "sub" is its prompt. */
export type NodeField = "title" | "tag" | "sub";

/** Where the ports are and what they can do.
 *
 *  "data"     — /flow's own: derived from data.ports, any of four sides,
 *               typed, tap-to-add, long-press-to-move
 *  "stack-tb" — one fixed input on top, one output below. A workflow reads as
 *               a vertical stack, and the shape then states where work begins
 *               and ends without anyone reading a label.
 *  "stack-lr" — the same pair, sideways: a wide fan-out is easier to follow
 *  "none"     — no ports at all
 */
export type PortPolicy = "data" | "stack-tb" | "stack-lr" | "none";

/** A slot is either a KEY into node.data, or a function of the whole node.
 *
 *  Returning null from a function HIDES that slot. Returning undefined renders
 *  it empty — which is what /flow does today for a node with no tag, and that
 *  behaviour has to survive. */
export type SlotSource = string | ((data: NodeDataLike) => unknown);

export type NodeDataLike = Record<string, unknown>;

/** A placeholder is ALWAYS drawn — never only while selected. A placeholder
 *  that appears on click changes the node's height under the pointer; that
 *  option existed and was removed (owner, 2026-10-11). Selection may change
 *  an outline, never a node's size or content. */
export interface EmptySlot {
  text: string;
}

export interface NodeBadge {
  key: string;
  text: React.ReactNode;
  title?: string;
  /** "bad" (error tone) · "accent" · omit for the default outline */
  className?: string;
}

/** One of a node's "data" ports, as `data.ports[]` holds it (graph.ts). */
export interface NodePort {
  id: string;
  label?: string;
  t?: string;
  dir?: "in" | "out";
  side?: string;
}

/** A port a keyboard can reach: its label is a BUTTON with this name. Enter,
 *  Space or a click calls the bridge's PORT_OPEN(nodeId, portId) — what that
 *  opens is the view's business (the Prompt Sets canvas: the set's rule). */
export interface PortOpen {
  /** the button's accessible name */
  name: string;
  /** what it opens is open now (aria-expanded); omit when it opens nothing that stays */
  expanded?: boolean;
}

/**
 * ONE node component, three views.
 *
 * What separates /flow, /workflows and the orchestrator's run view is BUSINESS
 * LOGIC, not visual ability. So it is handed to the component as data; the
 * component never asks which view it is in, it asks its config.
 *
 * | axis       | /flow                  | /workflows              | orchestrator   |
 * |------------|------------------------|-------------------------|----------------|
 * | editable   | title, tag             | title, sub (= prompt)   | nothing        |
 * | colorOf    | data.color, engine slot| derived: risk + validity| server status  |
 * | fields     | tag / title / sub      | role / title / prompt   | same, read-only|
 * | ports      | "data"                 | "stack-tb"              | "stack-tb"     |
 * | badges     | none                   | risk, tier, criteria, … | run state      |
 *
 * Colour is the axis a review said forced three separate renderers. It does
 * not: it is one function whose OUTPUT is a colour. Three inputs, one slot.
 */
export interface NodeViewConfig {
  id: string;
  /** Empty list = read-only. The same markup renders; the double-click handler
   *  is simply absent. That is what lets a run view reuse this component. */
  editable: readonly NodeField[];
  colorOf: (data: NodeDataLike) => string | undefined;
  fields: { chip: SlotSource; title: SlotSource; sub: SlotSource };
  ports: PortPolicy;
  /** Content under the body. The view returns a list; the node renders it. */
  badges: ((data: NodeDataLike) => readonly NodeBadge[]) | null;
  /** Right-hand slot in the header, beside the chip (/workflows: the phase). */
  headerRight: ((data: NodeDataLike) => React.ReactNode) | null;
  minW: number;
  minH: number;
  /** Cap the width of a node the author has NOT resized, so one long line
   *  cannot stretch it across the canvas. null = size by content (/flow). */
  maxW: number | null;
  /** Clamp the body to N lines until the author resizes the node.
   *
   *  A /workflows prompt is a full subtask brief — hundreds of words. Drawn
   *  unclamped it turns every node into a wall of text and the GRAPH stops
   *  being readable, which is the one thing a canvas is for. Resizing lifts the
   *  clamp, so dragging a node taller actually reveals more. null = no clamp
   *  (/flow's subtitle is one short line by construction). */
  subClamp: number | null;
  /** What to draw in a slot that is empty. /flow shows its em dash. */
  emptyTitle: EmptySlot;
  /** A function answers per node — a /workflows subtask lacks a prompt, a
   *  note has none to lack. null (or a function returning null) = nothing. */
  emptySub: EmptySlot | ((data: NodeDataLike) => EmptySlot | null) | null;
  /** OPTIONAL, "data" ports only — absent in /flow and /workflows, so their
   *  DOM does not change. For each port it answers (non-null), the port's
   *  label is a button a keyboard reaches by Tab (see PortOpen). A drag handle
   *  is not focusable, so without this a port has no keyboard path at all. */
  portOpen?: ((data: NodeDataLike, port: NodePort) => PortOpen | null) | null;
  /** OPTIONAL, "data" ports only — /flow's "tap an empty port to add a
   *  connected node": the "+" on every port without an edge. Absent = on
   *  (/flow); false = a view where an empty port adds nothing, so it must not
   *  offer to. */
  portAdd?: boolean;
}

/** /flow's config — and the default, so anything rendering these nodes without
 *  a provider behaves exactly as it did before configuration existed. */
export const NODE_VIEW_FLOW: NodeViewConfig = {
  id: "flow",
  editable: ["title", "tag"],
  // A stored slot (or a legacy hex, mapped to its nearest category) becomes the
  // engine var it names — lib/palette is the one place that decides.
  colorOf: (data) => paintOf(data.color),
  fields: { chip: "tag", title: "title", sub: "sub" },
  ports: "data",
  badges: null,
  headerRight: null,
  minW: 230,
  minH: 96,
  maxW: null,
  subClamp: null,
  emptyTitle: { text: "—" },
  emptySub: null,
};

export const NodeViewContext = React.createContext<NodeViewConfig>(NODE_VIEW_FLOW);
export const useNodeView = () => React.useContext(NodeViewContext);

/** Read a slot through the view's field mapping. */
export function slot(cfg: NodeViewConfig, data: NodeDataLike, name: keyof NodeViewConfig["fields"]) {
  const f = cfg.fields[name];
  return typeof f === "function" ? f(data) : data[f];
}

/** May this slot be edited inline in this view? */
export function canEdit(cfg: NodeViewConfig, name: NodeField): boolean {
  return cfg.editable.indexOf(name) >= 0;
}
