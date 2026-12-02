/**
 * PEOPLE-NG — the Activity list's shape (r1 FINAL §6, §9): people events
 * first, system events folded into one counted line, both grouped by month.
 *
 * Measured on the live 360 (r1 §1): 107 of one person's 123 timeline rows
 * were translations. A translation, a source row, a recorded change, an
 * engagement or a legacy connection is something okuro did with the record;
 * a delivery, a survey, a note, a session or a merge is something that
 * happened with the person. The kinds are split here ONCE.
 *
 * Owner-logged activity (note · met · follow-up · pin) is not in this list:
 * B4's ActivityPanel renders it above (B4-R9, the 360 timeline excludes it).
 */

import type { TimelineItem, TimelineKind } from "@/lib/people-ng-api";
import { groupByMonth, type MonthGroup } from "./dates";

const SYSTEM_KINDS: ReadonlySet<TimelineKind> = new Set<TimelineKind>([
  "translation",
  "translation_other",
  "source",
  "change",
  "engagement",
  "connection",
]);

export function isSystemKind(kind: TimelineKind | string): boolean {
  return SYSTEM_KINDS.has(kind as TimelineKind);
}

/** Plural nouns for the fold line, by kind. */
const NOUN: Record<string, [string, string]> = {
  // "translation" counts exactly what MAP's "N adapted" badge counts (one
  // definition, server side); the rest is named for what it is.
  translation: ["translation", "translations"],
  translation_other: ["failed or draft translation", "failed or draft translations"],
  source: ["source row", "source rows"],
  change: ["change", "changes"],
  engagement: ["engagement", "engagements"],
  connection: ["connection", "connections"],
};

export type FoldedTimeline = {
  /** People events by month, newest first — or every event when `expanded`. */
  months: MonthGroup<TimelineItem>[];
  /** How many system events are folded away (0 when expanded or none). */
  folded: number;
  /** "107 translations, 2 connections" — the counted line's detail. */
  foldedDetail: string;
  systemTotal: number;
};

export function foldTimeline(items: readonly TimelineItem[], expanded = false): FoldedTimeline {
  const system = items.filter((i) => isSystemKind(i.kind));
  const counts = new Map<string, number>();
  for (const s of system) counts.set(s.kind, (counts.get(s.kind) ?? 0) + 1);
  const foldedDetail = [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([kind, n]) => {
      const [one, many] = NOUN[kind] ?? [kind, kind];
      return `${n} ${n === 1 ? one : many}`;
    })
    .join(", ");
  const shown = expanded ? items : items.filter((i) => !isSystemKind(i.kind));
  return {
    months: groupByMonth(shown),
    folded: expanded ? 0 : system.length,
    foldedDetail,
    systemTotal: system.length,
  };
}
