// THE status vocabulary: which ROLE a state word plays, for every state the
// backend does NOT already annotate with `color_class`.
//
// Ownership, so nothing is decided twice:
//   * a payload that carries `color_class` (task lifecycle, phase, subtask —
//     orchestrator/api/state_reader.py) is rendered AS-IS; never re-map it here.
//   * everything else — client-only states (thinker, tool calls, inline
//     sessions, process steps) and BE payloads without `color_class`
//     (deliberation graph nodes, positions) — asks `roleOf(state)`.
//   * lib/color-class.ts turns the role into classes / var() names. Nothing
//     else in the app may map a state to a colour (gate:
//     src/__tests__/correctness/status-vocabulary-gate.test.ts).
//
// Role meanings (owner ruling 2026-10-05):
//   accent  = in flight — an agent or the engine is doing the work now
//   info    = waiting on the SYSTEM — queued, approved, parked on a job
//   warning = waiting on a HUMAN — a gate, an approval, a decision, a pause
//   success = done · error = failed · neutral = not started / closed
// A word shared with state_reader's tables MUST play the same role there;
// tests/orchestrator/test_status_vocabulary_parity.py holds the two together.

import type { ColorClass } from "@/types/api";

export const STATE_ROLE: Readonly<Record<string, ColorClass>> = {
  // -- in flight -------------------------------------------------------------
  running: "accent",
  active: "accent",
  executing: "accent",
  planning: "accent",
  deliberating: "accent",
  generating: "accent",
  thinking: "accent",
  reviewing: "accent",
  // -- waiting on a human ----------------------------------------------------
  waiting: "warning",
  waiting_user: "warning",
  awaiting_decision: "warning",
  blocked_review: "warning",
  waiting_approval: "warning",
  "pending-approval": "warning",
  question: "warning",
  paused: "warning",
  blocked: "warning",
  halted: "warning",
  // the studio's node words (studio-nodes.tsx): an out-of-date result and a
  // node set aside both want attention; a locked node is simply not editable
  stale: "warning",
  parked: "warning",
  // a Module tested here that waits only for the owner's go (lib/readiness)
  waiting_for_go: "warning",
  // -- waiting on the system -------------------------------------------------
  approved: "info",
  queued: "info",
  waiting_job: "info",
  // a Module getting ready by itself: a download, a test, the graphics card (lib/readiness)
  busy: "info",
  // -- outcomes --------------------------------------------------------------
  done: "success",
  completed: "success",
  complete: "success",
  finished: "success",
  failed: "error",
  error: "error",
  denied: "error",
  // -- not started / closed --------------------------------------------------
  pending: "neutral",
  skipped: "neutral",
  superseded: "neutral",
  cancelled: "neutral",
  dismissed: "neutral",
  stopped: "neutral",
  idle: "neutral",
  locked: "neutral",
  // a Module with no model for it yet, or that this computer cannot run (lib/readiness)
  needs_model: "neutral",
  unavailable: "neutral",
};

/** The role a state word plays. Unknown words are neutral — the same default
 *  as `_color_for` server-side, so a new state renders quiet, never loud. */
export function roleOf(state: string | null | undefined): ColorClass {
  return STATE_ROLE[state ?? ""] ?? "neutral";
}
