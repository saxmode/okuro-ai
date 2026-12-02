// SPDX-License-Identifier: Apache-2.0
/**
 * THE CHAT TRANSCRIPT'S SHAPE — messages and tool RUNS, not bubbles and cards.
 *
 * Owner, 2026-10-14: "there is too much space needed for the tools". Measured
 * in the side panel (403px at a 1440 window) before this file: a done card
 * 39px folded and 165px open, the newest five open by default, and every
 * tool-only agent step drew its own "ASSISTANT" label above its card — eight
 * calls took 1,560px, and not one card fit the 577px transcript whole.
 *
 * THE CLASS: every tool call rendered as a full card in its own message frame.
 * So the transcript is rebuilt from two rules, both pure and both tested here:
 *
 *   1. A RUN is the maximal sequence of consecutive tool calls that no visible
 *      text interrupts. Text-less assistant messages (the loop's tool-only
 *      steps) do not break a run; assistant text and user messages do.
 *   2. A run is OPEN while it needs the user's eye (a call running, drafting,
 *      waiting for approval, or failed) and FOLDS to one line when it is done.
 *      A user's own toggle wins over the default.
 */
import type { ToolCard, TranscriptMessage } from "@/types/inline";

export type TranscriptItem =
  | { kind: "message"; message: TranscriptMessage }
  | { kind: "run"; id: string; cards: ToolCard[] };

/** Messages and runs in reading order (rule 1). */
export function buildTranscriptItems(
  messages: TranscriptMessage[],
  toolMap: Map<string, ToolCard>,
): TranscriptItem[] {
  const items: TranscriptItem[] = [];
  let run: { kind: "run"; id: string; cards: ToolCard[] } | null = null;
  for (const m of messages) {
    const cards = m.tool_call_ids
      .map((id) => toolMap.get(id))
      .filter((c): c is ToolCard => !!c);
    // A user message always shows; an assistant message shows when it has
    // text, or when it is still streaming and has no tool calls yet (the
    // "thinking" gap the cursor fills).
    const visible =
      m.role === "user" || !!m.text || (m.streaming && cards.length === 0);
    if (visible) {
      run = null;
      items.push({ kind: "message", message: m });
    }
    for (const c of cards) {
      if (!run) {
        run = { kind: "run", id: c.call_id, cards: [] };
        items.push(run);
      }
      run.cards.push(c);
    }
  }
  return items;
}

/** A call still being written (arguments streaming, no start yet). */
export function isDrafting(card: ToolCard): boolean {
  return card.args_text !== undefined;
}

export function isTerminal(card: ToolCard): boolean {
  return card.state === "done" || card.state === "denied" || card.state === "error";
}

export function isFailed(card: ToolCard): boolean {
  return card.state === "denied" || card.state === "error";
}

export interface RunSummary {
  count: number;
  /** Sum of the calls' own durations (ms); null when none reported one. */
  durationMs: number | null;
  running: number;
  pending: number;
  failed: number;
  /** The state a single dot stands for: the most urgent of the run. */
  state: ToolCard["state"];
  /** Distinct human labels, in first-seen order. */
  labels: string[];
}

export function summarizeRun(cards: ToolCard[]): RunSummary {
  let duration = 0;
  let timed = false;
  let running = 0;
  let pending = 0;
  let failed = 0;
  const labels: string[] = [];
  for (const c of cards) {
    if (c.duration_ms != null) {
      duration += c.duration_ms;
      timed = true;
    }
    if (c.state === "running" || isDrafting(c)) running += 1;
    if (c.state === "pending-approval") pending += 1;
    if (isFailed(c)) failed += 1;
    const l = toolLabel(c.tool_name);
    if (!labels.includes(l)) labels.push(l);
  }
  const state: ToolCard["state"] = pending
    ? "pending-approval"
    : running
      ? "running"
      : failed
        ? "error"
        : "done";
  return { count: cards.length, durationMs: timed ? duration : null, running, pending, failed, state, labels };
}

/** Rule 2 — whether a run starts open. */
export function defaultRunOpen(cards: ToolCard[]): boolean {
  return cards.some(
    (c) => c.state === "running" || c.state === "pending-approval" || isDrafting(c) || isFailed(c),
  );
}

/**
 * The name a person reads. `mcp__okuro__read_memory` -> "Read memory",
 * `ext__github__list_issues` -> "List issues" (the server is its own badge),
 * `ToolSearch` -> "Tool search". Generic on purpose: no per-tool table to go
 * stale when a tool is added.
 */
export function toolLabel(name: string): string {
  let n = name;
  const mcp = /^mcp__[^_]+(?:_[^_]+)*?__(.+)$/.exec(n);
  if (mcp?.[1]) n = mcp[1];
  if (n.startsWith("ext__")) {
    const rest = n.slice(5);
    const cut = rest.indexOf("__");
    if (cut > 0 && cut + 2 < rest.length) n = rest.slice(cut + 2);
  }
  const words = n
    .replace(/([a-z0-9])([A-Z])/g, "$1 $2")
    .replace(/[_\-.]+/g, " ")
    .trim()
    .toLowerCase();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : name;
}

/** The argument a person recognises a call by, first match wins. */
const SUMMARY_KEYS = [
  "query",
  "command",
  "file_path",
  "path",
  "url",
  "pattern",
  "file_id",
  "slug",
  "name",
  "title",
  "topic",
  "id",
  "prompt",
  "task_hint",
  "content",
] as const;

const SUMMARY_MAX = 120;

function oneLine(v: string): string {
  const s = v.replace(/\s+/g, " ").trim();
  return s.length > SUMMARY_MAX ? `${s.slice(0, SUMMARY_MAX - 1)}…` : s;
}

/** One short line of arguments; "" when a call took none worth showing. */
export function argSummary(args: Record<string, unknown> | undefined): string {
  if (!args) return "";
  for (const k of SUMMARY_KEYS) {
    const v = args[k];
    if (typeof v === "string" && v.trim()) return oneLine(v);
    if (typeof v === "number") return `${k} ${v}`;
  }
  for (const [k, v] of Object.entries(args)) {
    if (typeof v === "string" && v.trim()) return oneLine(`${k}: ${v}`);
    if (typeof v === "number" || typeof v === "boolean") return `${k} ${String(v)}`;
  }
  return "";
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return "";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const m = Math.floor(ms / 60_000);
  const s = Math.round((ms % 60_000) / 1000);
  return `${m} min ${s} s`;
}
