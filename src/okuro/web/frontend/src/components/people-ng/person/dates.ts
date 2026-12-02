/**
 * PEOPLE-NG — how a date reads on the person page and in the Directory
 * (r1 FINAL §6, critique m8; GOV.UK A–Z "Dates").
 *
 *   lists and tables   "6 Jul"            ("6 Jul 2025" outside the current year)
 *   sentences          "6 July 2026"
 *   month headings     "July 2026"
 *
 * No seconds, no clock, no browser locale: the old `when()` printed
 * "7/6/2026, 8:41:32 PM" under a headless en-US browser (r1 §2). The month
 * names are a fixed table, so "Sept" vs "Sep" never depends on the ICU build.
 * An absent or unparseable date reads as the project's dash (`UNKNOWN_TIME`).
 *
 * TWO KINDS OF VALUE, TWO RULES. A 10-character "YYYY-MM-DD" is a calendar
 * DAY (an activity's `at` entered as a date, every `due_at`): it is that day
 * wherever the browser is, with no timezone conversion. Read as midnight UTC
 * it would be the day BEFORE west of Greenwich. Only a full timestamp is an
 * instant, converted to local time (`parseApiDate`: naive = UTC).
 */

import { parseApiDate, UNKNOWN_TIME } from "@/lib/format";

const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
] as const;

const DAY_ONLY = /^(\d{4})-(\d{2})-(\d{2})$/;

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const day = DAY_ONLY.exec(iso);
  if (day) {
    // A calendar day: build it in LOCAL time so its date parts are the ones written.
    const [y, m, d] = [Number(day[1]), Number(day[2]), Number(day[3])];
    const local = new Date(y, m - 1, d);
    return local.getFullYear() === y && local.getMonth() === m - 1 && local.getDate() === d ? local : null;
  }
  const d = parseApiDate(iso);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "6 Jul" — the year only when it is not the current one ("6 Jul 2025"). */
export function listDate(iso: string | null | undefined, now: Date = new Date()): string {
  const d = parse(iso);
  if (!d) return UNKNOWN_TIME;
  const day = `${d.getDate()} ${MONTHS[d.getMonth()]!.slice(0, 3)}`;
  return d.getFullYear() === now.getFullYear() ? day : `${day} ${d.getFullYear()}`;
}

/** "6 July 2026" — always with the year, for a sentence or a header slot. */
export function sentenceDate(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return UNKNOWN_TIME;
  return `${d.getDate()} ${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

/**
 * "still true · 20 November 2026" — the owner's last interview "Still true"
 * (`confirmed_at`, migration 274), shown after a value's own date only when
 * it is NEWER than it; null otherwise. `format` is the date rule of the place
 * that shows it: a sentence slot (the default) or a list chip (`listDate`).
 */
export function stillTrueText(
  updatedAt: string | null | undefined,
  confirmedAt: string | null | undefined,
  format: (iso: string) => string = sentenceDate,
): string | null {
  const confirmed = parse(confirmedAt);
  if (!confirmed || !confirmedAt) return null;
  const updated = parse(updatedAt);
  if (updated && confirmed.getTime() <= updated.getTime()) return null;
  return `still true · ${format(confirmedAt)}`;
}

/** "July 2026" — the heading over one month of a list. */
export function monthHeading(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return UNKNOWN_TIME;
  return `${MONTHS[d.getMonth()]} ${d.getFullYear()}`;
}

/** A sortable month key ("2026-07"), or "" for an unknown date. */
export function monthKey(iso: string | null | undefined): string {
  const d = parse(iso);
  if (!d) return "";
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

export type MonthGroup<T> = { key: string; heading: string; items: T[] };

/**
 * Newest first, grouped by the month each item is dated (`at`) — the one
 * grouping for the timeline and B4's activity list (review m8).
 */
export function groupByMonth<T extends { at: string }>(items: readonly T[]): MonthGroup<T>[] {
  const sorted = [...items].sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
  const groups: MonthGroup<T>[] = [];
  for (const item of sorted) {
    const key = monthKey(item.at);
    const last = groups[groups.length - 1];
    if (last && last.key === key) last.items.push(item);
    else groups.push({ key, heading: monthHeading(item.at), items: [item] });
  }
  return groups;
}
