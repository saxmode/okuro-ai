// SPDX-License-Identifier: Apache-2.0
/**
 * THE TURN — one message from the user and everything okuro does for it, until
 * the agent says it is done. Okuro's activity (the blob at home in the chat,
 * shell/chat/copresence.ts, and the transcript's working row,
 * components/inline/transcript.tsx) follows the TURN, not the messages in it.
 *
 * WHY NOT THE MESSAGES. An assistant step ends with `message_stop` — and claude
 * sends one before EVERY tool call, so a turn of five tool steps is five
 * message ends. Read as "done", the blob went idle between every step and fell
 * still during any slow tool (measured on the panel 2026-11-05: idle ↔ answer
 * per tool, the engine paused 22 s into a running turn).
 *
 * WHERE A TURN ENDS. Every chat adapter (bridge/streaming: claude, codex,
 * antigravity, local) ends each turn of a conversation with the same marker,
 * `{"type":"status","state":"running","detail":{"turn":"complete"|"error"}}`.
 * A terminal status (done / cancelled / error) or an `error` event ends it too.
 *
 * WHERE A TURN STARTS. The user's send (`user_echo`) — and any event that
 * starts work: a step, words, a tool, a question, a model warming up. So a turn
 * an `error` closed early, or a second message queued behind the first, is
 * open again the moment its work shows.
 */

/** The longest SILENCE (no event, no tool running, no question waiting) a turn
 *  can have before okuro stops believing it is still in flight. It exists for a
 *  turn whose end never comes (okuro restarted mid-turn); every adapter sends
 *  its marker otherwise.
 *
 *  MEASURED 2026-11-06 over every inline transcript on this host (1 482
 *  sessions, 1 216 chat turns): silent gaps inside a turn that ended in more
 *  work (the next event a step, words or a question) — claude chat p99.9 =
 *  110 s, 11 gaps > 300 s, max 603 s; codex max 69 s; local 33 s; antigravity
 *  43 s. What claude did in its long gaps is not in the transcript. Five
 *  minutes keeps okuro working through all but those 11 (~0.9 % of claude chat
 *  turns) — and in those the next event opens the turn again — while a turn
 *  that truly died lets go within five minutes. */
export const TURN_SILENCE_MS = 300_000;

/** The slice of a stream event the turn reads. */
export interface TurnEvent {
  type: string;
  state?: string;
  detail?: unknown;
}

const TERMINAL = new Set(["done", "cancelled", "error"]);

/** Events that mean a turn is running: the send, and anything that starts work. */
const STARTS = new Set([
  "user_echo",
  "message_start",
  "token",
  "tool_input_delta",
  "tool_call_start",
  "tool_approval_required",
]);

/** The adapter's end-of-turn marker (status `running` + `detail.turn`). */
export function isTurnMarker(e: TurnEvent): boolean {
  if (e.type !== "status" || e.state !== "running") return false;
  const d = e.detail;
  if (!d || typeof d !== "object") return false;
  const turn = (d as Record<string, unknown>).turn;
  return turn === "complete" || turn === "error";
}

/** The turn is over: its marker, a terminal status, or an error event. */
export function endsTurn(e: TurnEvent): boolean {
  if (e.type === "error") return true;
  if (e.type !== "status") return false;
  return TERMINAL.has(e.state ?? "") || isTurnMarker(e);
}

/** The event starts work (or the turn itself). A model warming up counts. */
export function startsTurn(e: TurnEvent): boolean {
  return STARTS.has(e.type) || (e.type === "status" && e.state === "loading");
}
