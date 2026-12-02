// <!-- AGENT_HEADER
// role: code
// purpose: The gantt's WRITER — saves a persisted gantt only when the author
//   changed it. Dirty is an explicit call at a real mutation site, a payload equal
//   to what was loaded is never sent, and a document that is not a gantt is never
//   written.
// AGENT_HEADER_END -->
import React from "react";
import type { NodeChange } from "@xyflow/react";

/** Long enough that a drag coalesces into one write. Same figure as the shared
 *  editors' coordinator (graph/editor), which the gantt may not import. */
export const GANTT_SAVE_DEBOUNCE_MS = 800;

/**
 * WHY THIS IS NOT AN EFFECT OVER `nodes`.
 *
 * The page used to save from `useEffect(..., [nodes, edges, flows, ...])`. An
 * effect over state cannot tell an edit from anything else that changes state,
 * so it wrote on: the document loading, ReactFlow measuring a bar, a selection
 * click, the flow list arriving late, a zoom change reloading the same gantt.
 * Measured 2026-11-08: 4 of 4 cold opens of an untouched gantt wrote a PUT whose
 * graph was byte-identical to the stored one — rev 7 -> 10 on a real gantt with
 * nobody editing it.
 *
 * So the rule is the one /workflows already follows: the caller says WHEN
 * something really changed (`markDirty`, at the mutation site), and two guards
 * stand behind it so a wrong call can never cost a revision:
 *
 *   * `adopt` takes the baseline from the document just LOADED, synchronously,
 *     so there is no timing window for load-time work to fall into;
 *   * a payload equal to the baseline is not a write, whatever raised the flag.
 *
 * This is deliberately NOT the shared coordinator (`graph/editor`). The module
 * boundary (graph-module-boundary.test.ts) gives the gantt the canvas and the time
 * scale only, and the gantt's one save is a single PUT at a stable id. What it
 * does not have, and the coordinator does: base_rev conflict handling and a
 * pagehide flush. Those are separate defects of the same writer and are not
 * changed here.
 */

export interface GanttDoc {
  id: string;
  /** Written back as loaded — saving an edit never renames or re-describes. */
  name: string;
  description: string;
}

export interface GanttAutosaveOptions<G> {
  /** One write at a stable id. A rejection is swallowed: the flag stays up, so the
   *  next edit carries the change again. */
  persist: (id: string, body: { name: string; description: string; graph: G }) => Promise<unknown>;
  /** The graph as it would be written NOW. Must read live refs — it runs from a
   *  timer, long after the render that scheduled it. */
  serialize: () => G;
  /** A graph that must never be autosaved over a stored gantt — an empty canvas. The old
   *  effect refused `!nodes.length`; that rule is kept, because a blank canvas mid-switch
   *  is how a populated gantt gets wiped, and a deliberate clear-all is not worth that.
   *  Delete the gantt instead. */
  isBlank?: (graph: G) => boolean;
}

/** True when a batch of node changes contains an EDIT: a move, a resize, an add or a
 *  remove. Selection is the viewer's, and a bare `dimensions` change is the canvas
 *  measuring itself; a NodeResizer drag is also `dimensions`, but it carries
 *  `setAttributes` (which writes width/height) or `resizing`, and the bar's width IS
 *  the epic's duration, so losing it would look right until reload. */
export function isGanttEdit(changes: readonly NodeChange[]): boolean {
  return changes.some((c) => {
    if (c.type === "select") return false;
    if (c.type === "dimensions") return !!c.setAttributes || c.resizing === true;
    return true;
  });
}

export function useGanttAutosave<G>(opts: GanttAutosaveOptions<G>) {
  // Refs, not state: the writer reads them from a timer and must never need a render.
  const optsRef = React.useRef(opts);
  React.useLayoutEffect(() => {
    optsRef.current = opts;
  });
  const docRef = React.useRef<GanttDoc | null>(null); // null = nothing writable is open
  const baselineRef = React.useRef<string | null>(null); // what the server holds, as serialize() spells it
  const dirtyRef = React.useRef(false);
  const busyRef = React.useRef(false);
  const genRef = React.useRef(0); // bumped by adopt — a save in flight for the old document self-cancels
  const timerRef = React.useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimer = React.useCallback(() => {
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  // schedule -> doSave -> schedule: a ref breaks the cycle and keeps both stable.
  const doSaveRef = React.useRef<() => Promise<void>>(async () => {});
  const schedule = React.useCallback(() => {
    clearTimer();
    timerRef.current = setTimeout(() => {
      timerRef.current = null; // fired — so "is one pending?" below is a true question
      void doSaveRef.current();
    }, GANTT_SAVE_DEBOUNCE_MS);
  }, [clearTimer]);

  const doSave = React.useCallback(async () => {
    const doc = docRef.current;
    if (!dirtyRef.current || !doc) return;
    if (busyRef.current) {
      schedule(); // one write at a time — run after the first lands
      return;
    }
    const o = optsRef.current;
    const graph = o.serialize();
    if (o.isBlank?.(graph)) {
      dirtyRef.current = false;
      return;
    }
    const shape = JSON.stringify(graph);
    if (shape === baselineRef.current) {
      dirtyRef.current = false; // the document is what the server already holds
      return;
    }
    const gen = genRef.current;
    busyRef.current = true;
    // Cleared BEFORE the request: everything in the payload is accounted for, so a
    // flag raised from here on is a NEW edit this write does not carry.
    dirtyRef.current = false;
    let failed = false;
    try {
      await o.persist(doc.id, { name: doc.name, description: doc.description, graph });
      if (gen === genRef.current) baselineRef.current = shape;
    } catch {
      failed = true;
      if (gen === genRef.current) dirtyRef.current = true; // not saved; the next edit carries it again
    } finally {
      busyRef.current = false;
    }
    // An edit landed while this write was in flight and is NOT on the server. A FAILED
    // write does not re-arm itself: a server that is down would be hit every debounce.
    if (!failed && dirtyRef.current && gen === genRef.current && timerRef.current === null) schedule();
  }, [schedule]);
  React.useLayoutEffect(() => {
    doSaveRef.current = doSave;
  }, [doSave]);

  /** A document was loaded (or written whole). Takes the baseline from the graph
   *  exactly as `serialize` spells it, and cancels whatever the previous document
   *  had pending. `doc === null` opens something that must never be written. */
  const adopt = React.useCallback(
    (doc: GanttDoc | null, loaded: G) => {
      genRef.current += 1;
      clearTimer();
      dirtyRef.current = false;
      docRef.current = doc;
      baselineRef.current = doc ? JSON.stringify(loaded) : null;
    },
    [clearTimer],
  );

  /** The author changed the document. Ignored when nothing writable is open. */
  const markDirty = React.useCallback(() => {
    if (!docRef.current) return;
    dirtyRef.current = true;
    schedule();
  }, [schedule]);

  React.useEffect(() => clearTimer, [clearTimer]);

  return { adopt, markDirty };
}
