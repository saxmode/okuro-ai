// SPDX-License-Identifier: Apache-2.0
/**
 * WHAT OKURO'S STAGE SAYS — the line under the blob in the chat panel's stage
 * (ChatPanel.tsx OkuroStage) and on the phone's peek. Plain words, never a
 * tool name or an id.
 *
 *   1. Why okuro could not show something (copresence.ts REACH) wins.
 *   2. Working (a turn in flight between words): what okuro is doing now, from
 *      the running tool ("reading your notes…"), else "working…".
 *   3. A question at home: the chat's consent dock holds it, below.
 *   4. Otherwise the mood's own word.
 */
import type { CoSnapshot, CoState } from "./copresence";

export const STAGE_CAPTION: Readonly<Record<CoState, string>> = {
  idle: "okuro",
  listen: "listening…",
  answer: "answering…",
  work: "working…",
  read: "on the page — reading",
  write: "on the page — writing",
  ask: "on the page — waiting for you",
  show: "on the page — showing you",
};

/** The stage's line for a store snapshot. */
export function stageWords(s: Pick<CoSnapshot, "caption" | "state" | "at" | "doing">): string {
  if (s.caption) return s.caption;
  if (s.state === "work") return s.doing ?? STAGE_CAPTION.work;
  if (s.state === "ask" && s.at === null) return "waiting for your answer…";
  return STAGE_CAPTION[s.state];
}
