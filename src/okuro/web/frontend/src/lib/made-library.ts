// <!-- AGENT_HEADER
// role: code
// purpose: THE ONE DATA SOURCE for Made inside Studio (slice S4, 2026-11-22).
//   Before it, Studio showed about 7 of 5,606 results: `madeApi.list({limit: 12})`
//   then a reader filter, copied into three places (the Library strip, a picture
//   input's "From Made", a shot's "Pick a picture from Made"). Every place that
//   offers Made in Studio reads it here instead — the WHOLE of Made, one page of
//   PAGE items at a time, asked for only when the list shows it.
//   A view is a library kind (what an item IS on a wire: media/made MEDIA), the
//   search words and a Made folder. Its first page carries the view's INDEX: a
//   count per kind (the chips) and the view cut by the viewer's day in list order
//   (made.day_runs) — so the list lays out EVERY item at its place before reading
//   it: nothing moves when a page arrives, and any day is one scroll away. An
//   older server sends no index: the days of the pages read so far stand in.
//   Pure layout (libraryRows / rowsIn) is here too, so it is tested without a page.
// index: LIBRARY_KINDS | LibraryKind | LibraryView | PAGE | useLibraryHead | useLibraryPages | useMadeLibrary | libraryRows | rowsIn | daysOf | timeZone
// AGENT_HEADER_END -->
import { useCallback, useMemo, useRef, useState } from "react";
import { keepPreviousData, useQueries, useQuery } from "@tanstack/react-query";
import { madeApi, type MadeDayRun, type MadeItem, type MadeList, type MadeMedium } from "./make-api";
import { MEDIA_WORD } from "./studio-graph";
import { parseWhen } from "./make-words";

export type LibraryKind = MadeMedium;

/** The kind chips, in this order, each named in Studio's media words. */
export const LIBRARY_KINDS: readonly { id: LibraryKind; label: string }[] = (
  ["image", "video", "audio", "text", "3d", "mask", "depth"] as const
).map((id) => ({ id, label: MEDIA_WORD[id] ?? id }));

/** What the list shows: one kind (null = every kind), the words, a folder (null = all of Made). */
export interface LibraryView {
  kind: LibraryKind | null;
  q: string;
  folder: string | null;
}

/** Items per request. */
export const PAGE = 60;

/** How long a page read stays fresh: scrolling back never asks again. */
const FRESH_MS = 60_000;

/** The viewer's own time zone, so a day is the day the viewer lived. */
export function timeZone(): string | undefined {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
  } catch {
    return undefined;
  }
}

const key = (scope: string, v: LibraryView, page: number) =>
  ["made", "library", scope, v.kind ?? "all", v.q, v.folder ?? "", page] as const;

function read(v: LibraryView, page: number, tz: string | undefined): Promise<MadeList> {
  return madeApi.list({
    filter: "all", limit: PAGE, offset: page * PAGE,
    ...(v.kind ? { medium: v.kind } : {}),
    ...(v.q.trim() ? { q: v.q.trim() } : {}),
    ...(v.folder ? { folder: v.folder } : {}),
    ...(page === 0 ? { index: 1 as const, ...(tz ? { tz } : {}) } : {}),
  });
}

const localDay = (d: Date) =>
  `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

/** The days of items read so far, in their order (an older server sends no index). */
export function daysOf(items: readonly Pick<MadeItem, "made_at">[]): MadeDayRun[] {
  const out: MadeDayRun[] = [];
  for (const it of items) {
    const at = it.made_at ? parseWhen(it.made_at) : null;
    const day = at ? localDay(at) : "";
    const last = out[out.length - 1];
    if (last && last.day === day) last.n += 1;
    else out.push({ day, n: 1 });
  }
  return out;
}

export interface LibraryState {
  /** the first page answered (the layout is known) */
  ready: boolean;
  /** the view is being read: nothing yet, or the list of the view before (a new search) */
  loading: boolean;
  /** why okuro could not read Made, in plain words */
  error: string | null;
  /** every item of the view */
  total: number;
  days: readonly MadeDayRun[];
  /** how many items each kind holds in the view (null: the server does not say) */
  media: Partial<Record<LibraryKind, number>> | null;
  /** the item at a place of the view, or null while its page is read */
  itemAt: (i: number) => MadeItem | null;
  /** the places the list shows now: their pages are read */
  show: (first: number, last: number) => void;
}

/** A view's FIRST PAGE and its index: what the bar shows (the kind chips' counts) and
 *  the layout of every row. Changes only when the view or Made does — never on a scroll. */
export interface LibraryHead {
  ready: boolean;
  /** the view is being read: nothing yet, or the list of the view before (a new search) */
  loading: boolean;
  /** why okuro could not read Made, in plain words */
  error: string | null;
  /** every item of the view */
  total: number;
  days: readonly MadeDayRun[];
  /** how many items each kind holds in the view (null: the server does not say) */
  media: Partial<Record<LibraryKind, number>> | null;
  /** page 0's items (null while it is read, or while a view before stands in) */
  first: readonly MadeItem[] | null;
  /** the view and scope it is of (its pages are read under the same key) */
  view: LibraryView;
  scope: string;
  enabled: boolean;
}

export function useLibraryHead(view: LibraryView, scope: string, enabled = true): LibraryHead {
  const tz = useMemo(() => timeZone(), []);
  const head = useQuery({
    queryKey: key(scope, view, 0),
    queryFn: () => read(view, 0, tz),
    enabled,
    staleTime: FRESH_MS,
    // a new search keeps the list it had until the new one answers: no flash of nothing
    placeholderData: keepPreviousData,
  });
  const data = head.data;
  // an answer of another shape (an older server) reads as what it holds, never a crash
  const first = useMemo(() => (Array.isArray(data?.items) ? data.items : []), [data]);
  const days = useMemo(() => (Array.isArray(data?.days) ? data.days : daysOf(first)), [data, first]);
  const total = useMemo(() => days.reduce((n, d) => n + d.n, 0), [days]);
  const media = data?.media && typeof data.media === "object" ? data.media : null;
  const loading = head.isLoading || head.isPlaceholderData;
  const error = head.isError ? "okuro could not read Made just now. Try again in a moment." : null;
  const { kind, q, folder } = view;
  return useMemo(() => ({
    ready: !!data, loading, error, total, days, media,
    first: data ? first : null,
    view: { kind, q, folder }, scope, enabled,
  }), [data, loading, error, total, days, media, first, kind, q, folder, scope, enabled]);
}

/** THE PAGES A LIST SHOWS — read as they scroll into view. Its state lives where the
 *  list is, so a scroll re-renders the list alone (never the bar above it). */
export function useLibraryPages(h: LibraryHead): Pick<LibraryState, "itemAt" | "show"> {
  const tz = useMemo(() => timeZone(), []);
  const [want, setWant] = useState<readonly [number, number]>([0, 0]);
  const wantRef = useRef(want);
  const pages = useMemo(() => {
    const out: number[] = [];
    for (let p = Math.max(1, want[0]); p <= want[1]; p += 1) out.push(p);
    return out;
  }, [want]);
  const more = useQueries({
    queries: pages.map((p) => ({
      queryKey: key(h.scope, h.view, p),
      queryFn: () => read(h.view, p, tz),
      enabled: h.enabled && h.ready && !h.loading,
      staleTime: FRESH_MS,
    })),
  });
  const loaded = new Map<number, readonly MadeItem[]>();
  if (h.first) loaded.set(0, h.first);
  pages.forEach((p, i) => {
    const got = more[i]?.data?.items;
    if (Array.isArray(got)) loaded.set(p, got);
  });
  const itemAt = (i: number) => loaded.get(Math.floor(i / PAGE))?.[i % PAGE] ?? null;
  const show = useCallback((first: number, last: number) => {
    const next = [Math.floor(Math.max(0, first) / PAGE), Math.floor(Math.max(0, last) / PAGE)] as const;
    const cur = wantRef.current;
    if (cur[0] === next[0] && cur[1] === next[1]) return;
    wantRef.current = next;
    setWant(next);
  }, []);
  return { itemAt, show };
}

/** Made, the whole of it, as one view — read a page at a time, as it is shown (the head
 *  and the pages together, for a caller that draws both in one place). */
export function useMadeLibrary(view: LibraryView, scope: string, enabled = true): LibraryState {
  const h = useLibraryHead(view, scope, enabled);
  const { itemAt, show } = useLibraryPages(h);
  return { ready: h.ready, loading: h.loading, error: h.error, total: h.total, days: h.days, media: h.media, itemAt, show };
}

/** One row of the list: a day's head, or a row of items. */
export interface LibraryRow {
  top: number;
  height: number;
  /** a day's head (its label and count), else a row of tiles */
  head: boolean;
  /** the day it belongs to (index into the days) */
  day: number;
  /** the place of its first item in the view */
  first: number;
  /** items in it (a head: the day's whole count) */
  count: number;
}

/** EVERY ROW of a view, laid out before a single item is read: per day its head,
 *  then its items `cols` to a row — from the day runs alone. */
export function libraryRows(
  days: readonly MadeDayRun[], cols: number, headH: number, rowH: number,
): { rows: LibraryRow[]; height: number } {
  const rows: LibraryRow[] = [];
  const c = Math.max(1, Math.floor(cols));
  let top = 0;
  let first = 0;
  days.forEach((d, day) => {
    rows.push({ top, height: headH, head: true, day, first, count: d.n });
    top += headH;
    for (let k = 0; k < d.n; k += c) {
      rows.push({ top, height: rowH, head: false, day, first: first + k, count: Math.min(c, d.n - k) });
      top += rowH;
    }
    first += d.n;
  });
  return { rows, height: top };
}

/** The rows that meet [top, bottom): [from, to) into `rows` (binary search). */
export function rowsIn(rows: readonly LibraryRow[], top: number, bottom: number): [number, number] {
  let lo = 0;
  let hi = rows.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    const r = rows[mid]!;
    if (r.top + r.height <= top) lo = mid + 1;
    else hi = mid;
  }
  let to = lo;
  while (to < rows.length && rows[to]!.top < bottom) to += 1;
  return [lo, to];
}
