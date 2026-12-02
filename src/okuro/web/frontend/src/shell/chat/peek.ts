// SPDX-License-Identifier: Apache-2.0
/**
 * THE PHONE'S PEEK — co-presence on the phone frame (overnight build 2026-11-05).
 *
 * On a phone the chat is a full-screen sheet (ChatPanel R6), so okuro cannot be
 * seen working: the sheet covers the page. So when okuro leaves home, the sheet
 * LOWERS to a slim peek at the bottom — okuro's spot and the stage's caption —
 * the page shows, and the blob flies out from there. When the trip is over the
 * blob flies back into the peek and the sheet RISES again, unless the user
 * touched the page meanwhile: then it stays at the peek, and a tap raises it.
 *
 * THE MACHINE (pure: `peekStep`). Who sends what:
 *
 *   out     the store — okuro left home (`at` went from null to an item)
 *   home    the store — okuro is home again (`at` went back to null)
 *   landed  the layer — the blob has landed in the peek's spot
 *   touch   the peek  — a pointer went down on the page while lowered
 *   tap     the peek  — the user raised it (carries whether okuro is still out)
 *   close   the panel — the chat closed or co-presence went off
 *
 *   state            out        home          landed              touch          tap
 *   raised           lowered    ·             ·                   ·              ·
 *   lowered          ·          ·             raised (rises)      lowered+touch  raised
 *   lowered+touched  ·          ·             · (stays)           ·              raised
 *   raised+held      · (stays)  raised        ·                   ·              ·
 *
 * THE RISE WAITS FOR THE BLOB (`landed`, not `home`): the owner's order is "flies
 * back into the peek and the sheet rises" — the blob comes home first, then the
 * chat comes up around it.
 *
 * HELD: a tap while okuro is still out raises the sheet and keeps it up until
 * okuro is home (`home`) — the user's explicit act wins over the next step of
 * the same trip; the layer brings the blob home to the stage meanwhile.
 *
 * Never a trap: the peek is always tappable (raise) and has its own close; the
 * browser's Back is never taken — it walks the page's history as before.
 */
import { useSyncExternalStore } from "react";

export interface PeekState {
  /** The sheet is down at the peek; the page shows. */
  lowered: boolean;
  /** The user touched the page while lowered — the sheet stays down. */
  touched: boolean;
  /** Raised by the user while okuro was out: stays up until okuro is home. */
  held: boolean;
}

export type PeekEvent =
  | { type: "out" }
  | { type: "home" }
  | { type: "landed" }
  | { type: "touch" }
  | { type: "tap"; out: boolean }
  | { type: "close" };

export const PEEK_REST: PeekState = Object.freeze({ lowered: false, touched: false, held: false });

/** One step of the peek. Returns `s` itself when nothing changes. */
export function peekStep(s: PeekState, e: PeekEvent): PeekState {
  switch (e.type) {
    case "out":
      return s.lowered || s.held ? s : { lowered: true, touched: false, held: false };
    case "home":
      return s.held ? { ...s, held: false } : s;
    case "landed":
      return s.lowered && !s.touched ? PEEK_REST : s;
    case "touch":
      return s.lowered && !s.touched ? { ...s, touched: true } : s;
    case "tap":
      if (!s.lowered) return s;
      return e.out ? { lowered: false, touched: false, held: true } : PEEK_REST;
    case "close":
      return s.lowered || s.touched || s.held ? PEEK_REST : s;
  }
}

// ── the store ─────────────────────────────────────────────────────────

let state: PeekState = PEEK_REST;
const listeners = new Set<() => void>();

export const phonePeek = {
  get(): PeekState {
    return state;
  },
  subscribe(listener: () => void): () => void {
    listeners.add(listener);
    return () => listeners.delete(listener);
  },
  send(e: PeekEvent): void {
    const next = peekStep(state, e);
    if (next === state) return;
    state = next;
    for (const l of listeners) l();
  },
  /** Tests only. */
  _reset(): void {
    state = PEEK_REST;
    for (const l of listeners) l();
  },
};

/** The peek, live. Always at rest on the desktop frame (nothing sends to it). */
export function usePhonePeek(): PeekState {
  return useSyncExternalStore(phonePeek.subscribe, phonePeek.get);
}
