// SPDX-License-Identifier: Apache-2.0
/**
 * What an inbox item asks of the owner — ONE definition for every surface that
 * groups inbox items (the Inbox, the Now page's "Needs a decision").
 * Rulebook: `rule.collection-groups-by-ask`.
 */
import type { InboxItem, InboxKind } from "@/lib/inbox-api";

/**
 * WHAT AN ITEM ASKS OF YOU — the collection's groups (owner, 2026-11-21,
 * Inbox option A, "A + system"; rulebook `rule.collection-groups-by-ask`).
 * Decide, then do, then know; rank order inside a group, gates first among
 * the decisions. Every kind sits in exactly one group (row-groups.test pins it).
 */
export const ASK_GROUPS: {
  key: "decide" | "do" | "know";
  label: string;
  kinds: InboxKind[];
  preview?: number;
  moreNoun: string;
}[] = [
  { key: "decide", label: "Needs a decision", kinds: ["gate", "model", "role", "charter", "ask", "lesson", "question"], moreNoun: "to decide" },
  { key: "do", label: "To do", kinds: ["task", "reminder", "commitment", "continue"], preview: 5, moreNoun: "to do" },
  {
    key: "know",
    label: "For your information",
    kinds: ["notice", "signal", "research", "saved", "note", "forgotten"],
    preview: 3,
    moreNoun: "for your information",
  },
];

const DECIDE: readonly InboxKind[] = ASK_GROUPS[0]!.kinds;

/** The items that need a decision, in rank order with the gates first. */
export function decisionsOf(items: readonly InboxItem[]): InboxItem[] {
  return items
    .filter((it) => DECIDE.includes(it.kind))
    .sort((a, b) => Number(b.kind === "gate") - Number(a.kind === "gate"));
}
