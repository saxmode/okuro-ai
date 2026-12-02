// <!-- AGENT_HEADER
// role: code
// purpose: UNDO / REDO shared by the graph editors (/flow, /workflows) — a
//   bounded stack of serialized snapshots, committed on a debounce after the
//   graph settles, reset when a document loads.
// AGENT_HEADER_END -->
import React from "react";

/** Steps kept in each direction. /flow's value since it had undo at all. */
export const HISTORY_LIMIT = 20;
/** A drag or a burst of typing settles into ONE step, not one per frame. */
export const HISTORY_DEBOUNCE_MS = 300;

export interface GraphHistoryOptions {
  /** The graph as one string — what an undo step restores. A view leaves out
   *  everything that is not an edit (selection above all), or a click becomes
   *  an undo step. Equal strings are never two steps. */
  snapshot: () => string;
  /** Put a snapshot back on the canvas. Called with one of `snapshot`'s
   *  strings; the view owns parsing it and marking the document dirty. */
  apply: (snap: string) => void;
  /** Re-checked for a new step whenever one of these changes identity
   *  (the view's nodes and edges). */
  watch: readonly unknown[];
  /** Status line for "nothing to undo" / "undo · N left". Optional. */
  onFlash?: (msg: string) => void;
}

export interface GraphHistory {
  undo: () => void;
  redo: () => void;
  /** Forget every step. Call it when a DOCUMENT loads: the next settled state
   *  becomes the baseline. Without it an undo after opening a second document
   *  restored the FIRST one's graph into it — and autosave then wrote that. */
  reset: () => void;
  /** Whether a step waits in each direction — for an Undo / Redo control that is
   *  off when it would do nothing. */
  canUndo: boolean;
  canRedo: boolean;
}

/**
 * One history, every editor.
 *
 * /flow had this inline and /workflows had none, so deleting a part there had
 * no way back (owner ruling 2026-10-11, option A: editing behaviour lives in
 * the shared module, each view opts in). The mechanism is /flow's, unchanged:
 * after the graph settles for HISTORY_DEBOUNCE_MS, the previous snapshot is
 * pushed if the current one differs; applying a snapshot is not itself a step.
 */
export function useGraphHistory({ snapshot, apply, watch, onFlash }: GraphHistoryOptions): GraphHistory {
  const past = React.useRef<string[]>([]);
  const future = React.useRef<string[]>([]);
  const last = React.useRef("");
  // The next settled state is taken as-is, not recorded as a step: true after
  // an undo/redo put a snapshot back, and after reset() for a loaded document.
  const baseline = React.useRef(false);
  const timer = React.useRef<ReturnType<typeof setTimeout> | null>(null);
  // the stacks live in refs (a timer reads them); this only re-renders the view when
  // their sizes change, so canUndo / canRedo stay true to them
  const [sizes, setSizes] = React.useState("0/0");
  const told = () => setSizes(`${past.current.length}/${future.current.length}`);

  // Live callbacks: the commit fires from a timer, and a closure captured at
  // an earlier render would serialize a stale graph (the /flow clobber story).
  const live = React.useRef({ snapshot, apply, onFlash });
  live.current = { snapshot, apply, onFlash };

  const push = (stack: React.MutableRefObject<string[]>, s: string) => {
    stack.current.push(s);
    if (stack.current.length > HISTORY_LIMIT) stack.current.shift();
  };

  const commit = () => {
    const key = live.current.snapshot();
    if (baseline.current) {
      last.current = key;
      baseline.current = false;
      return;
    }
    if (key === last.current) return;
    if (last.current) {
      push(past, last.current);
      future.current = [];
      told();
    }
    last.current = key;
  };

  const restore = (s: string) => {
    baseline.current = true;
    last.current = s;
    live.current.apply(s);
  };

  const undo = React.useCallback(() => {
    const prev = past.current.pop();
    if (prev === undefined) {
      live.current.onFlash?.("nothing to undo");
      return;
    }
    push(future, live.current.snapshot());
    restore(prev);
    told();
    live.current.onFlash?.("undo · " + past.current.length + " left");
  }, []);

  const redo = React.useCallback(() => {
    const next = future.current.pop();
    if (next === undefined) {
      live.current.onFlash?.("nothing to redo");
      return;
    }
    push(past, live.current.snapshot());
    restore(next);
    told();
    live.current.onFlash?.("redo");
  }, []);

  const reset = React.useCallback(() => {
    past.current = [];
    future.current = [];
    baseline.current = true;
    told();
  }, []);

  React.useEffect(() => {
    last.current = live.current.snapshot();
  }, []);

  React.useEffect(() => {
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(commit, HISTORY_DEBOUNCE_MS);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, watch);

  React.useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );

  const [nPast, nFuture] = sizes.split("/").map(Number);
  return { undo, redo, reset, canUndo: nPast! > 0, canRedo: nFuture! > 0 };
}
