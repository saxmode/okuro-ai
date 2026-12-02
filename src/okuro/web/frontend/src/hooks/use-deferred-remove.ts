// <!-- AGENT_HEADER
// role: code
// purpose: useDeferredRemove — DELETE WITH UNDO for a store whose delete is final (owner rule
//   2026-11-27: destructive = an Undo toast, never a confirm, a modal or a two-click arm). The item
//   leaves the page at once (`hidden`), the Dock's toast offers Undo, and the real delete is sent
//   only when the toast is gone "ended" — "undone" brings the item back untouched. What still
//   waits when the page goes away (route change, tab close) is sent then, never left half-done.
//   The Notes pattern (pages/notes.tsx deleteNotes) as one hook for every DELIVER page.
//   useDeferredAct is the same wait for an act that does not take the item off (retire a hat,
//   withdraw an import): the toast says it with Undo, the act is sent when the toast ends.
// index: DeferredRemove | useDeferredRemove | useDeferredAct
// AGENT_HEADER_END -->
import * as React from "react";
import { useDockToast } from "@/components/ui/dock";

export interface DeferredRemove {
  /** ids out of the page while their toast is up (filter the list with it) */
  hidden: ReadonlySet<string>;
  /** take `ids` off the page now, say `text` with Undo, send `commit(ids)` when the toast ends */
  remove(ids: string[], text: string): void;
}

/** `commit` sends the final delete; `failed` is said when it is refused (the item comes back). */
export function useDeferredRemove(
  commit: (ids: string[]) => Promise<unknown>,
  failed = "It could not be deleted — it is back",
): DeferredRemove {
  const toast = useDockToast();
  const [hidden, setHidden] = React.useState<ReadonlySet<string>>(() => new Set());
  const pending = React.useRef(new Map<number, string[]>());
  const seq = React.useRef(0);
  const commitRef = React.useRef(commit);
  commitRef.current = commit;
  const unhide = React.useCallback((ids: string[]) => setHidden((h) => {
    const next = new Set(h);
    ids.forEach((i) => next.delete(i));
    return next;
  }), []);
  const send = React.useCallback((tid: number) => {
    const ids = pending.current.get(tid);
    if (!ids) return;
    pending.current.delete(tid);
    void Promise.resolve()
      .then(() => commitRef.current(ids))
      .catch(() => {
        unhide(ids);
        toast(failed);
      });
  }, [unhide, toast, failed]);
  const remove = React.useCallback((ids: string[], text: string) => {
    if (!ids.length) return;
    setHidden((h) => new Set([...h, ...ids]));
    const tid = ++seq.current;
    pending.current.set(tid, ids);
    toast(text, {
      action: { label: "Undo", onClick: () => unhide(ids) },
      onGone: (how) => {
        if (how === "ended") send(tid);
        else pending.current.delete(tid);
      },
    });
  }, [toast, unhide, send]);
  // the page leaving (or the tab closing): what waits is deleted now
  React.useEffect(() => {
    const waiting = pending.current;
    const flush = () => { for (const tid of [...waiting.keys()]) send(tid); };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [send]);
  return { hidden, remove };
}

/** Say `text` with Undo now and `run()` the act only when the toast ends ("undone": nothing is sent). */
export function useDeferredAct(): (text: string, run: () => void) => void {
  const toast = useDockToast();
  return React.useCallback((text: string, run: () => void) => {
    toast(text, { action: { label: "Undo", onClick: () => undefined }, onGone: (how) => { if (how === "ended") run(); } });
  }, [toast]);
}
