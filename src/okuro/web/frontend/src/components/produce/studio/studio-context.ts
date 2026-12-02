// <!-- AGENT_HEADER
// role: code
// purpose: The one channel between okuro-studio's canvas (studio-tab) and its
//   nodes (studio-nodes): the flow, the node palette, each node's state in the
//   server's run (S1-e: lib/studio-runs-api nodeShow), its takes, the page's
//   isolation scope (S2-b: a Thing's readings are cached under it), and the
//   actions a node may take (S3d: role edges into a Maker — give, answer,
//   focus, remove — S3 its Prompt slot: connect an input, unwire — and each Maker's compile, reported so a run pins its
//   model and a Maker that cannot run stops every verb that would run it).
//   React Context, never a module-level object, so
//   two canvases on one page cannot steal each other's callbacks.
// index: MakerReport | StudioActions | StudioState | StudioContext | useStudio
// AGENT_HEADER_END -->
import { createContext, useContext } from "react";
import type { PaletteEntry, StudioDoc, StudioNode } from "@/lib/studio-graph";
import type { FlowRun, NodeShow, NodeView } from "@/lib/studio-runs-api";

/** What a Maker's compile says, for the canvas: why it cannot run (null =
 *  it can) and the model its plan ends with (pinned when the user runs). */
export interface MakerReport {
  reason: string | null;
  engine: string | null;
}

export interface StudioActions {
  setText: (id: string, text: string) => void;
  setQuality: (id: string, q: "quick" | "best") => void;
  setAsset: (id: string, asset: StudioNode["asset"]) => void;
  /** Run to here: this node, and what feeds it that has nothing yet */
  run: (id: string) => void;
  remove: (id: string) => void;
  /** choose / lock / unlock one of a node's takes */
  take: (node: string, take: string, action: "choose" | "lock" | "unlock") => void;
  /** another take of this node (the server gives it a new seed) */
  anotherTake: (node: string) => void;
  /** change a node's own fields (a Thing's words, focus, lenses) */
  update: (id: string, p: Partial<StudioNode>) => void;
  /** give a Thing — a chip (handle name), its description, a lens's answer,
   *  or the whole Thing (handle null) — to a Maker: a role edge, use_as not
   *  answered yet. The same as dragging it there (WCAG 2.5.7: a way without
   *  dragging); `focus` goes with a focused answer. */
  wireChip: (from: { node: string; handle: string | null }, to: { node: string }, focus?: string | null) => void;
  /** answer what a role edge is used as (null = let okuro pick) */
  setUseAs: (edge: string, useAs: string | null) => void;
  /** name the part of the thing a role edge uses ("only the top"); null = all of it */
  setRoleFocus: (edge: string, focus: string | null) => void;
  /** take a role edge away */
  removeEdge: (edge: string) => void;
  /** S3: wire a canvas thing into a step's port ("@" picked an input or a result) —
   *  the canvas's own wire rule decides; its refusal is said on the canvas */
  connect: (w: { from: string; to: string; port: string }) => void;
  /** S3: take the wire out of a step's Prompt slot — its typed words come back */
  unwire: (step: string) => void;
  /** a Maker's latest compile (null = none: no roles, or not compiled yet) */
  report: (maker: string, r: MakerReport | null) => void;
  /** MAKE ANYWAY (Film plan A3): the run that waits on a step's lost facts goes on with its words */
  anyway: () => void;
  /** MAKE AGAIN (Character I): a step whose picture may not show the kept person gets a new take */
  again: () => void;
  /** KEEP IT ANYWAY (Character I): that picture is kept and the run goes on */
  keep: () => void;
}

export interface StudioState {
  doc: StudioDoc;
  palette: readonly PaletteEntry[];
  /** each Module node's state, in plain words (null = never made) */
  shows: Readonly<Record<string, NodeShow | null>>;
  /** each Module node's takes (undefined = not read yet) */
  views: Readonly<Record<string, NodeView | undefined>>;
  /** a run of this flow has not ended: nothing else starts */
  busy: boolean;
  /** the page's isolation scope (extension switches, "base" = none) */
  scope: string;
  /** the flow's run the page follows (a Maker shows its plan steps from it) */
  run: FlowRun | null;
  /** each Maker's latest compile: why it cannot run, the model its plan ends with */
  reports: Readonly<Record<string, MakerReport>>;
  actions: StudioActions;
}

export const StudioContext = createContext<StudioState | null>(null);

export function useStudio(): StudioState {
  const ctx = useContext(StudioContext);
  if (!ctx) throw new Error("a studio node outside the studio");
  return ctx;
}
