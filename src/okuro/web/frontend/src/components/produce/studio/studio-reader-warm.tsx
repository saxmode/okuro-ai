// <!-- AGENT_HEADER
// role: code
// purpose: Studio speed (owner 2026-11-08, option A "make the wait invisible"):
//   the READER is loaded before anything is dropped. While Studio is shown the
//   page asks okuro to keep its reader engine(s) ready (POST /api/make/read/
//   warm — free room only, nothing is ever evicted, queued or alerted for it;
//   a picture that needs the room still wins):
//   - when Studio opens (every Thing kind the reader reads),
//   - when a drag of a Made item starts (THAT item's reader — the server's
//     reads_as for its medium, GET /api/make/handles; unknown: none — the drop
//     is seconds away),
//   - and again after the server's retry_s while the tab is VISIBLE (a touch
//     well inside the gateway's idle clock while ready; soon while loading;
//     now and then while there is no room).
//   Hidden or closed: the heartbeat stops AT ONCE (HIDDEN_GRACE_MS = 0) — the
//   gateway's own idle clock (30 min by default) is the grace, so a reader is
//   freed that long after Studio was left, never later; shown again, it asks
//   at once. Each Thing node reads its reader's state from here (studio-thing:
//   "Loading the reader…" before its reading has started). Quiet by design: a
//   failed ask says nothing — the reading itself still loads its reader.
// index: HIDDEN_GRACE_MS | RETRY_ON_ERROR_S | ReaderWarmProvider | useReaderWarm
// AGENT_HEADER_END -->
import { createContext, useCallback, useContext, useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { scopeMark } from "@/lib/studio-flows-api";
import { handlesQuery, readerApi, readerOf, type ThingKind, type WarmAnswer, type WarmEngine } from "@/lib/studio-reader-api";
import { useMadeDrag } from "../made-drag";

/** How long a HIDDEN Studio keeps touching its readers (N): none. The gateway's
 *  idle clock (30 min by default, OKURO_LOCAL_IDLE_UNLOAD_S) already keeps a
 *  reader that long after its last touch, so a hidden tab adds no hold of its
 *  own; a quick look at another tab costs nothing (shown again = asked at
 *  once). Documented as a constant so the choice is visible and testable. */
export const HIDDEN_GRACE_MS = 0;
/** When an ask failed (okuro restarting, offline): ask again after this long. */
export const RETRY_ON_ERROR_S = 60;

type Readers = Partial<Record<ThingKind, WarmEngine>>;

const ReaderWarm = createContext<Readers | null>(null);

/** This Thing kind's reader as the last pre-load answer saw it (null = not
 *  known, or no kind: a Thing whose reader is not known yet reads no state). */
export function useReaderWarm(kind: ThingKind | null): WarmEngine | null {
  const readers = useContext(ReaderWarm);
  return kind ? readers?.[kind] ?? null : null;
}

function byKind(a: WarmAnswer): Readers {
  const out: Readers = {};
  for (const e of a.engines) for (const k of e.kinds ?? []) out[k] = e;
  return out;
}

const shown = () => typeof document === "undefined" || document.visibilityState !== "hidden";

/** Keeps the reader(s) ready while Studio is shown (see the header). */
export function ReaderWarmProvider({ children }: { children: React.ReactNode }) {
  const [readers, setReaders] = useState<Readers>({});
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const flying = useRef(false);
  const alive = useRef(true);
  const askRef = useRef<(kinds?: ThingKind[]) => Promise<void>>(async () => {});

  const stop = useCallback(() => {
    if (timer.current !== null) clearTimeout(timer.current);
    timer.current = null;
  }, []);
  const schedule = useCallback((seconds: number) => {
    stop();
    if (!alive.current || !shown()) return;          // hidden: the heartbeat stops
    timer.current = setTimeout(() => void askRef.current(), Math.max(1, seconds) * 1000);
  }, [stop]);

  askRef.current = async (kinds?: ThingKind[]) => {
    if (flying.current || !alive.current) return;
    flying.current = true;
    const same = scopeMark();
    let next = RETRY_ON_ERROR_S;
    try {
      const got = await readerApi.warm(kinds);
      if (!alive.current || !same()) return;
      if (got && Array.isArray(got.engines)) {
        setReaders((cur) => ({ ...cur, ...byKind(got) }));
        if (typeof got.retry_s === "number" && got.retry_s > 0) next = got.retry_s;
      }
    } catch {
      // quiet: the reading itself still loads its reader
    } finally {
      flying.current = false;
    }
    schedule(next);
  };

  useEffect(() => {
    alive.current = true;
    void askRef.current();                               // Studio opened
    // shown again: ask at once; hidden: the heartbeat stops (HIDDEN_GRACE_MS = 0)
    const onVisible = () => (shown() ? void askRef.current() : stop());
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      alive.current = false;
      stop();
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [schedule, stop]);

  // a Made item is being dragged: the drop on the canvas is seconds away — keep
  // ITS reader ready (the server's reads_as for the dragged item's medium); a
  // drag whose medium is unknown or not readable here pre-loads nothing
  const drag = useMadeDrag();
  const handles = useQuery(handlesQuery);
  const dragKind = drag ? readerOf(drag.media, handles.data) : null;
  useEffect(() => {
    if (dragKind) void askRef.current([dragKind]);
  }, [dragKind]);

  return <ReaderWarm.Provider value={readers}>{children}</ReaderWarm.Provider>;
}
