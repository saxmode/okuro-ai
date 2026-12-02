/**
 * Board API client — GET /api/board (okuro/sense/board.py).
 *
 * The board section of START · INBOX: one swimlane per project that has a
 * card, five lanes in a fixed order, a done-this-week count. Read-only — every
 * verb on a card goes through the endpoint that already owns it.
 */

import { api } from "./api";
import { formatAge } from "./format";
import type { InboxItem } from "./inbox-api";

/** The board's lanes, LEFT TO RIGHT BY PROGRESS (owner, 2026-10-29: "the
 *  more right the more done"). The server sends them in this order. */
export type BoardLane = "inbox" | "next" | "doing" | "other" | "you" | "done";

export const LANE_ORDER: BoardLane[] = ["inbox", "next", "doing", "other", "you", "done"];

/** The lanes the board draws as COLUMNS, in the ruled order. "Waiting on you"
 *  is not one of them: owner ruling 2026-11-01 (option B) — its items lead
 *  each swimlane as full-width rows, because an ask is the longest text on
 *  the board and a column is the narrowest box on it. */
export const FLOW_LANES: BoardLane[] = ["inbox", "next", "doing", "other", "done"];

export const LANE_LABEL: Record<BoardLane, string> = {
  inbox: "Inbox",
  next: "Next",
  doing: "Doing",
  other: "Blocked",
  you: "Waiting on you",
  done: "Done",
};

/** One line under the column title — what puts an item in it. At most three
 *  words (board redesign 2026-11-01): the old sentences wrapped to four lines
 *  in a 156 px column, so the head of the board was taller than its first
 *  card. */
export const LANE_MEANING: Record<BoardLane, string> = {
  inbox: "not looked at",
  next: "not started",
  doing: "being worked",
  other: "waits on others",
  you: "your answer",
  done: "last 7 days",
};

export interface BoardRunCard {
  type: "run";
  id: string;
  title: string;
  status: string;
  href: string;
  at: string;
  /** A recurring schedule's runs fold to the newest; this counts them. */
  runs?: number;
}

export interface BoardInboxCard {
  type: "inbox";
  item: InboxItem;
}

/** A todo finished this week. Finished runs arrive as run cards. */
export interface BoardDoneCard {
  type: "done";
  id: string;
  title: string;
  kind: "todo";
  at: string;
}

export type BoardCard = BoardRunCard | BoardInboxCard | BoardDoneCard;

export interface BoardSwimlane {
  /** "" = no project resolved — an honest swimlane, never a silent drop. */
  project: string;
  counts: Record<BoardLane, number>;
  total: number;
  done: number;
  staged: number;
  stale_gates: number;
  newest_at: string | null;
  /** The server's default: collapsed when nothing waits on you and nothing
   *  runs, or above `collapse_at` cards. */
  collapsed: boolean;
  too_big: boolean;
  lanes: Record<BoardLane, { total: number; cards: BoardCard[] }>;
  resume: {
    next_steps: string | null;
    agent: string | null;
    status: string | null;
    age_days: number | null;
  } | null;
}

/** Where the release stands (okuro.release.state) — null on a machine
 *  without a release clone, i.e. every installed okuro. Counts are null when
 *  unknown, never 0. */
export interface BoardRelease {
  version: string | null;
  written_at: string | null;
  subject: string | null;
  /** origin/main's version AS LAST FETCHED — nothing here fetches. */
  public_version: string | null;
  unpushed: number | null;
  source_sha: string | null;
  source_behind: number | null;
  dev_head: string | null;
  receipt: {
    /** Tri-state: false = findings; null = clean but slow gates skipped. */
    ok: boolean | null;
    summary: string | null;
    at: string | null;
    sha: string | null;
    command: string | null;
    version: string | null;
    behind: number | null;
  } | null;
}

export interface BoardResponse {
  swimlanes: BoardSwimlane[];
  totals: Record<BoardLane, number>;
  waiting_on_you: number;
  stale_gates: number;
  running: number;
  done_this_week: number;
  staged: number;
  off_board: { count: number; projects: string[] };
  older_stuck_runs: number;
  lanes: BoardLane[];
  per_lane: number;
  collapse_at: number;
  generated_at: string;
  release: BoardRelease | null;
}

/** The release strip renders only while something about the release is
 *  pending (decision 6: conditional, never dead pixels). */
export function releasePending(r: BoardRelease): boolean {
  return (r.unpushed ?? 0) > 0 || (r.source_behind ?? 0) > 0 || r.receipt?.ok === false;
}

export function releaseLine(r: BoardRelease): string[] {
  const parts: string[] = [];
  const v = r.version ?? "?";
  if (r.unpushed === null) {
    parts.push(`${v} written ${r.written_at ? formatAge(r.written_at) : "?"} — no upstream known`);
  } else if (r.unpushed > 0) {
    parts.push(
      `${v} written ${r.written_at ? formatAge(r.written_at) : "?"}, not pushed` +
        (r.public_version ? ` — public is ${r.public_version}` : ""),
    );
  } else {
    parts.push(`${v} is public`);
  }
  if (r.source_behind !== null) {
    parts.push(
      r.source_behind === 0
        ? "built from main's head"
        : `built from a source ${r.source_behind.toLocaleString("en-US")} commits behind main`,
    );
  }
  const g = r.receipt;
  if (!g) {
    parts.push("gates: no receipt yet");
  } else {
    const when = g.at ? ` (${g.command ?? "run"}, ${formatAge(g.at)})` : "";
    // false and null both print the receipt's own summary, which already
    // says which: "N finding(s) in …" or "8 of 10 gates clean — not run: …".
    const head = g.ok === true ? "gates clean" : `gates: ${g.summary}`;
    const stale = g.behind ? ` — for a tree ${g.behind.toLocaleString("en-US")} commits behind main` : "";
    parts.push(head + when + stale);
  }
  return parts;
}

export const boardApi = {
  get: () => api<BoardResponse>("/api/board"),
};
