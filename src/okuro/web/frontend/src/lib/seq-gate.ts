// SPDX-License-Identifier: Apache-2.0
/**
 * A SESSION EVENT IS NEW ONCE — NOT "NEW IF ITS SEQ IS THE HIGHEST SO FAR".
 *
 * A session's seq is drawn under a lock, but the event is sent after the lock
 * is released, from whichever thread made it (the adapter, the approval gate,
 * an okuro-authored event such as ui_point — bridge/streaming/registry.py).
 * Two of them racing reach the page out of order: measured, seq 27 arrived
 * before seq 26, and a `seq <= last` gate then dropped the ui_point at 26 — the
 * blob never flew (about 1 turn in 25).
 *
 * So a consumer asks `fresh(seq)`: true the first time a seq is seen, false
 * for a repeat (a reconnect replays from its cursor; a panel attaching replays
 * the whole transcript before it arms). Order does not matter.
 *
 * Memory is bounded: a seq more than WINDOW below the highest one seen counts
 * as seen — an event that late is a replay, never a live one.
 */

export const SEQ_WINDOW = 256;

export interface SeqGate {
  /** True the first time `seq` is offered; false for every repeat. */
  fresh(seq: number): boolean;
  /** A new session: a fresh seq line (each session numbers from 0). */
  reset(): void;
}

export function createSeqGate(window: number = SEQ_WINDOW): SeqGate {
  let max = -1;
  const seen = new Set<number>();
  return {
    fresh(seq) {
      if (seq <= max - window || seen.has(seq)) return false;
      seen.add(seq);
      if (seq > max) {
        max = seq;
        if (seen.size > 2 * window) for (const s of seen) if (s <= max - window) seen.delete(s);
      }
      return true;
    },
    reset() {
      max = -1;
      seen.clear();
    },
  };
}
