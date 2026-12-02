/**
 * THE FILE READER'S ADDRESS AND ITS ARITHMETIC — pure, so the reader, the
 * chat context publisher and the tests agree on one meaning.
 *
 * `?unit=N` is the N-th unit of the file IN READING ORDER, 1-based, the way a
 * person says "page 4". It is a position, not the backend's `unit_idx`
 * (0-based), so the URL reads like the pager. `?loc=<locator>` is a one-shot
 * hand-over from a search hit: the backend's hit names a locator ("page 5 ·
 * part 2") but not a unit index, so the reader resolves it to `?unit=` once
 * the units are loaded and drops `loc`.
 */
import type { FileKind, FileUnit } from "@/lib/files-api";

export const UNIT_PARAM = "unit";
export const LOCATOR_PARAM = "loc";

/** `?unit=` → a 0-based position, clamped into the file; anything unreadable is 0. */
export function unitFromParam(raw: string | null, count: number): number {
  if (count <= 0) return 0;
  const n = Number.parseInt(raw ?? "", 10);
  if (!Number.isFinite(n) || n < 1) return 0;
  return Math.min(n, count) - 1;
}

/** A 0-based position → the `?unit=` value. */
export const unitParam = (position: number) => String(position + 1);

/** The unit's own locator, or its position when the extractor gave none. */
export const locatorLabel = (unit: Pick<FileUnit, "locator">, position: number) =>
  unit.locator ?? `#${position + 1}`;

/** Position of the first unit carrying exactly `locator`; -1 when none does. */
export function resolveLocator(units: Pick<FileUnit, "locator">[], locator: string | null): number {
  if (!locator) return -1;
  return units.findIndex((u) => u.locator === locator);
}

export interface FindHit {
  /** 0-based position of the unit */
  position: number;
  /** how often the term occurs in it */
  count: number;
  /** ~120 characters around the first occurrence */
  snippet: string;
}

/**
 * Find-in-file: every unit containing `term`, case-insensitive, in reading
 * order. Literal text, not semantic — the whole file is already loaded, and
 * the backend's semantic search has no per-file route.
 */
export function findInUnits(units: Pick<FileUnit, "text">[], term: string, radius = 60): FindHit[] {
  const needle = term.trim().toLowerCase();
  if (!needle) return [];
  const hits: FindHit[] = [];
  units.forEach((u, position) => {
    const hay = u.text.toLowerCase();
    let at = hay.indexOf(needle);
    if (at < 0) return;
    const first = at;
    let count = 0;
    while (at >= 0) {
      count += 1;
      at = hay.indexOf(needle, at + needle.length);
    }
    const start = Math.max(0, first - radius);
    const end = Math.min(u.text.length, first + needle.length + radius);
    const snippet =
      (start > 0 ? "…" : "") + u.text.slice(start, end).replace(/\s+/g, " ").trim() + (end < u.text.length ? "…" : "");
    hits.push({ position, count, snippet });
  });
  return hits;
}

/** `text` split around every case-insensitive occurrence of `term`, for <mark>. */
export function splitOnTerm(text: string, term: string): { text: string; hit: boolean }[] {
  const needle = term.trim();
  if (!needle) return [{ text, hit: false }];
  const re = new RegExp(needle.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "gi");
  const out: { text: string; hit: boolean }[] = [];
  let last = 0;
  for (const m of text.matchAll(re)) {
    const i = m.index ?? 0;
    if (i > last) out.push({ text: text.slice(last, i), hit: false });
    out.push({ text: m[0], hit: true });
    last = i + m[0].length;
  }
  if (last < text.length) out.push({ text: text.slice(last), hit: false });
  return out.length ? out : [{ text, hit: false }];
}

/**
 * The page strip: first, last, and `radius` either side of the current page,
 * with a gap where two or more pages are skipped (one skipped page is shown
 * instead of a gap that hides a single number). Positions are 0-based.
 *   pageStrip(6, 27) → [0, "gap", 4, 5, 6, 7, 8, "gap", 26]
 */
export function pageStrip(current: number, total: number, radius = 2): (number | "gap")[] {
  if (total <= 0) return [];
  const keep = new Set<number>([0, total - 1]);
  for (let i = current - radius; i <= current + radius; i++) if (i >= 0 && i < total) keep.add(i);
  const sorted = [...keep].sort((a, b) => a - b);
  const out: (number | "gap")[] = [];
  sorted.forEach((p, i) => {
    const prev = sorted[i - 1];
    if (i > 0 && prev !== undefined && p - prev > 1) out.push(p - prev === 2 ? prev + 1 : "gap");
    out.push(p);
  });
  return out;
}

/** What one unit is called for this kind of file — "Next page", "Next slide". */
const NOUN: Partial<Record<FileKind, string>> = {
  document: "page",
  slides: "slide",
  audio: "segment",
  video: "segment",
  image: "caption",
};
export const unitNoun = (kind: FileKind) => NOUN[kind] ?? "part";
