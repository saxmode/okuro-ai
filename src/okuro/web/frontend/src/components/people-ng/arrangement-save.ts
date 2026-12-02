/**
 * MAP › People — saving the arrangement (PEOPLE-PORT W4, R4 §4–§5, L4).
 *
 * THE SERVER IS THE ONLY STORE. No localStorage: the arrangement is read once
 * (hydrated) before the People view mounts, held in the query cache, and every
 * edit is written back as the WHOLE document:
 *
 *   - debounced 800 ms, so a burst of edits is one PUT;
 *   - ONE value-fingerprint guard: a document equal to what the server is
 *     known to hold is never sent, and a pending send whose change was undone
 *     is cancelled — looking at the map never writes (v1's measured defect);
 *   - flushed at once on `pagehide` (and when the tab hides), with
 *     `keepalive`, so closing the tab mid-debounce keeps the last change;
 *   - a failed send (a 403 after a lock, a network error) rolls the
 *     fingerprint back, so the next edit re-sends, and reports "not-saved";
 *   - a send the page never hears back from (a pagehide flush after the
 *     15-minute owner session ran out answers 403 to nobody) is said on the
 *     NEXT load (L4): every send leaves a note in this browser — a HASH of the
 *     document, never the arrangement — that a confirmed send clears; the
 *     next server read compares it with what the server holds;
 *   - ONE save chain at a time (W4 review m3, delta N1): an edit made while a
 *     save — or its 409 re-read and re-send — is out waits and goes next, the
 *     newest only, on the revision the chain ended with;
 *   - every save carries the `revision` it was edited from; when the store
 *     moved since (409 stale_layout: an erase, a merge, an agent's member add,
 *     another tab — W4 review M2) the saver re-reads, re-applies the owner's
 *     change on the fresh document (people-map.rebase) and saves once more —
 *     or, when that cannot be done safely or is refused again, takes the
 *     fresh document and says "Changed elsewhere — reloaded".
 *
 * The timer here calls `put`, never setNodes (R4 §4). Framework-free so the
 * debounce and the flush are unit-tested with fake timers.
 */

import { fingerprint, rebase, type Arrangement } from "./people-map";

export const SAVE_DEBOUNCE_MS = 800;

/**
 * idle: nothing to send · pending: waiting (debounce, or a save in flight) ·
 * saving: in flight · not-saved: a send failed and none has succeeded since ·
 * reloaded: the store changed elsewhere and the owner's change could not be
 * re-applied — the fresh document is shown.
 */
export type SaveState = "idle" | "pending" | "saving" | "not-saved" | "reloaded";

/** What the server holds: the document and its revision (null before the server had one). */
export type ServerLayout = Arrangement & { revision?: string | null };

export type ArrangementSaver = {
  /** The server holds this document now (a fresh read). */
  hydrate(doc: ServerLayout): void;
  /** An edit: send it after the debounce, unless the server already holds it. */
  schedule(doc: Arrangement): void;
  /** Send a pending edit now (pagehide, leaving MAP); a no-op without one. */
  flush(opts?: { keepalive?: boolean }): void;
  state(): SaveState;
  dispose(): void;
};

/** This browser's note between page loads: a hash of a document sent but not confirmed. */
export type UnsavedMemo = { read(): string | null; write(hash: string): void; clear(): void };

export const UNSAVED_KEY = "okuro.people-map.unsent";

/** localStorage, failing quietly (a private window, blocked storage): then there is no next-load note. */
const browserMemo: UnsavedMemo = {
  read: () => {
    try {
      return window.localStorage.getItem(UNSAVED_KEY);
    } catch {
      return null;
    }
  },
  write: (h) => {
    try {
      window.localStorage.setItem(UNSAVED_KEY, h);
    } catch {
      /* no note: the live "not saved" still shows */
    }
  },
  clear: () => {
    try {
      window.localStorage.removeItem(UNSAVED_KEY);
    } catch {
      /* nothing to clear */
    }
  },
};

/** FNV-1a, twice (two seeds) → 16 hex digits: a document's identity without its content. */
export function docHash(text: string): string {
  const one = (seed: number) => {
    let h = seed >>> 0;
    for (let i = 0; i < text.length; i += 1) {
      h ^= text.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h.toString(16).padStart(8, "0");
  };
  return one(0x811c9dc5) + one(0x2b8e1f63);
}

type Timers = {
  set: (fn: () => void, ms: number) => unknown;
  clear: (handle: unknown) => void;
};

const realTimers: Timers = {
  set: (fn, ms) => setTimeout(fn, ms),
  clear: (h) => clearTimeout(h as ReturnType<typeof setTimeout>),
};

/** 409 stale_layout, or 428 revision_required (a save that carried no revision): re-read. */
const isStale = (e: unknown) => [409, 428].includes((e as { status?: number } | null)?.status ?? 0);
const plain = (d: Arrangement): Arrangement => ({ positions: d.positions, groups: d.groups });

export function createArrangementSaver(opts: {
  put: (doc: Arrangement, o: { keepalive: boolean; baseRevision: string | null }) => Promise<{ revision?: string | null } | unknown>;
  /** Re-read the server's document after a 409. Without it a 409 is a plain failure. */
  refetch?: () => Promise<ServerLayout>;
  /** The owner's change re-applied on a fresh read: show this document. */
  onRebased?: (doc: ServerLayout) => void;
  /** The change could not be re-applied: show the fresh document. */
  onReloaded?: (fresh: ServerLayout) => void;
  onState?: (s: SaveState) => void;
  debounceMs?: number;
  timers?: Timers;
  memo?: UnsavedMemo;
}): ArrangementSaver {
  const { put, refetch, onRebased, onReloaded, onState, debounceMs = SAVE_DEBOUNCE_MS, timers = realTimers, memo = browserMemo } = opts;
  /** What the server CONFIRMED it holds; null = not hydrated, nothing is ever sent. */
  let base: { doc: Arrangement; revision: string | null } | null = null;
  /** The fingerprint of the save in flight: what the server will hold if it lands. */
  let sentFp: string | null = null;
  let pending: Arrangement | null = null;
  let timer: unknown = null;
  let inFlight = 0;
  /**
   * A save chain is running — the PUT, and after a 409 the re-read and the
   * one re-send. THE one queue (W4 delta N1): it holds until the chain ends,
   * so an edit made meanwhile waits and only the newest goes, on the
   * revision the chain ended with.
   */
  let busy = false;
  let failed = false;
  let reloaded = false;
  let current: SaveState = "idle";

  const report = () => {
    // A failure stays on show until a later send succeeds (L4).
    const next: SaveState = failed
      ? "not-saved"
      : reloaded
        ? "reloaded"
        : pending
          ? "pending"
          : inFlight || busy
            ? "saving"
            : "idle";
    if (next !== current) {
      current = next;
      onState?.(next);
    }
  };

  const stopTimer = () => {
    if (timer !== null) timers.clear(timer);
    timer = null;
  };

  /** What the server will hold when everything sent so far lands. */
  const heldFp = () => sentFp ?? (base ? fingerprint(base.doc) : null);

  const take = (fresh: ServerLayout) => {
    base = { doc: plain(fresh), revision: fresh.revision ?? null };
  };

  const reload = (fresh: ServerLayout) => {
    take(fresh);
    pending = null;
    stopTimer();
    reloaded = true;
    memo.clear(); // said now, not again on the next load
    onReloaded?.(fresh);
    report();
  };

  /** After a save chain ends: the newest edit that waited for it goes now. */
  const next = () => {
    if (pending && timer === null && !busy) send(false);
    else report();
  };

  /** The chain that owns the queue lets go of it. */
  const end = (owned: boolean) => {
    if (owned) busy = false;
    next();
  };

  const dispatch = (doc: Arrangement, keepalive: boolean, retried: boolean, owned: boolean) => {
    if (!base) return;
    const fp = fingerprint(doc);
    const note = docHash(fp);
    sentFp = fp; // an edit made while this is in flight compares against it
    memo.write(note); // until the server confirms it — read back on the next load (L4)
    inFlight += 1;
    report();
    put(doc, { keepalive, baseRevision: base.revision }).then(
      (res) => {
        inFlight -= 1;
        sentFp = null;
        base = { doc, revision: (res as { revision?: string | null } | null)?.revision ?? base?.revision ?? null };
        failed = false;
        reloaded = false;
        if (memo.read() === note) memo.clear();
        end(owned);
      },
      async (err: unknown) => {
        inFlight -= 1;
        sentFp = null;
        if (!isStale(err) || !refetch || !base) {
          failed = true; // the server holds what it held: the next edit re-sends
          return end(owned);
        }
        try {
          // The queue stays held while the re-read is out (N1): an edit made
          // now waits in `pending` and is the one re-applied below.
          const fresh = await refetch();
          if (retried) {
            reload(fresh); // refused twice: do not loop
            return end(owned);
          }
          const mine = pending ?? doc; // the newest local document carries this one's change
          const r = rebase(base.doc, mine, plain(fresh));
          if (r.conflict) {
            reload(fresh);
            return end(owned);
          }
          take(fresh);
          pending = null;
          stopTimer();
          onRebased?.({ ...r.doc, revision: fresh.revision ?? null });
          if (fingerprint(r.doc) === fingerprint(base.doc)) {
            if (memo.read() === note) memo.clear();
            return end(owned);
          }
          dispatch(r.doc, keepalive, true, owned);
        } catch {
          failed = true; // the re-read failed, or the page locked meanwhile
          end(owned);
        }
      },
    );
  };

  function send(keepalive: boolean): void {
    stopTimer();
    if (!base || !pending) return report();
    // ONE chain at a time: the newest edit waits (next()). A pagehide cannot
    // wait: it goes now, on the revision we have — when the running chain
    // lands first, it is refused (409) and said on the next load (L4). That
    // window is accepted (W4 delta review).
    if (busy && !keepalive) return report();
    const doc = pending;
    pending = null;
    if (fingerprint(doc) === heldFp()) return report();
    const owned = !busy;
    if (owned) busy = true;
    dispatch(doc, keepalive, false, owned);
  }

  return {
    hydrate(doc) {
      take(doc);
      stopTimer();
      pending = null;
      reloaded = false;
      // A document sent before (this page or the last one) and never confirmed:
      // not saved, unless the server holds it after all. Said once.
      const note = memo.read();
      failed = note !== null && note !== docHash(fingerprint(base!.doc));
      if (note !== null) memo.clear();
      report();
    },
    schedule(doc) {
      if (!base) return;
      reloaded = false;
      if (fingerprint(doc) === heldFp()) {
        // The change was undone: nothing to send, and nothing to flush.
        stopTimer();
        pending = null;
        return report();
      }
      pending = doc;
      stopTimer();
      timer = timers.set(() => {
        timer = null;
        send(false);
      }, debounceMs);
      report();
    },
    flush(o = {}) {
      if (pending) send(!!o.keepalive);
    },
    state: () => current,
    dispose() {
      stopTimer();
      pending = null;
    },
  };
}
