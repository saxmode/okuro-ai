// <!-- AGENT_HEADER
// role: code
// purpose: Made's VIEW settings, set in the view and kept until changed (owner
//   2026-11-04): how the grid is grouped — NONE, one continuous stream of
//   images, no separation (owner 2026-11-05, the default) · by run · by
//   folder — the names under the tiles (yes/no), the tile size (a slider,
//   rem — the design system's unit), and
//   how the folder list sorts (newest / oldest first by the newest result in
//   a folder and below it, most / fewest results first), and — inside an
//   isolation — whether what comes from normal okuro is hidden (default off:
//   both shown; media/made_scope). Kept per viewer in
//   localStorage like the folder list's width (lib/made-layout): read
//   defensively — storage can throw or hold nonsense; anything unreadable is
//   the default, a size out of range is clamped. Also the readable folder
//   label: a name that STARTS with its date and time ("2026-10-15 22:27:17 ·
//   Tidehaven") reads as its words first, the date short beside it; the
//   stored name is never changed. A folder shows its OWN name — never its
//   models' (owner 2026-11-17, retiring the 2026-11-05 model-name title);
//   a run's quiet day comes from its newest result (runDay).
// index: GroupBy | FolderSort | MadeViewPrefs | TILE_SIZE | DEFAULT_PREFS | loadPrefs |
//   savePrefs | useMadeViewPrefs | folderLabel | folderTitle | runDay | folderMetas | sortFolders |
//   folderLevels | folderOrder | tilePx
// AGENT_HEADER_END -->
import { useCallback, useEffect, useState } from "react";
import { clampWidth } from "@/components/ui/resize-handle";
import type { MadeFolder } from "./make-api";

export type FolderSort = "newest" | "oldest" | "most" | "fewest";

/** How the grid is cut: not at all (one stream), by run, by folder. */
export type GroupBy = "none" | "run" | "folder";

export const GROUPINGS: { id: GroupBy; label: string }[] = [
  { id: "none", label: "No grouping" },
  { id: "run", label: "By run" },
  { id: "folder", label: "By folder" },
];

export const FOLDER_SORTS: { id: FolderSort; label: string; short: string }[] = [
  { id: "newest", label: "Newest first", short: "Newest" },
  { id: "oldest", label: "Oldest first", short: "Oldest" },
  { id: "most", label: "Most results first", short: "Most" },
  { id: "fewest", label: "Fewest results first", short: "Fewest" },
];

export interface MadeViewPrefs {
  /** how the grid is cut ("none" = one continuous stream) */
  groupBy: GroupBy;
  /** the result's name under its tile */
  names: boolean;
  /** the smallest a tile is, in rem (it grows to fill its row) */
  size: number;
  folderSort: FolderSort;
  /** inside an isolation: hide what comes from normal okuro (default off = show both) */
  hideNormal: boolean;
}

/** The tile size slider, in rem: 6rem ≈ 48 px at the shell's 8 px root. */
export const TILE_SIZE = { min: 6, max: 30, step: 1 } as const;

export const DEFAULT_PREFS: MadeViewPrefs = {
  groupBy: "none", names: true, size: 10, folderSort: "newest", hideNormal: false,
};

const KEY = "okuro.made.view";

export function loadPrefs(): MadeViewPrefs {
  try {
    const raw = localStorage.getItem(KEY);
    const got = raw ? (JSON.parse(raw) as Partial<MadeViewPrefs> & { byFolder?: unknown }) : {};
    return {
      // the setting kept before 2026-11-05 was a yes/no "group by folder"
      groupBy: GROUPINGS.some((g) => g.id === got.groupBy) ? (got.groupBy as GroupBy)
        : got.byFolder === true ? "folder" : DEFAULT_PREFS.groupBy,
      names: typeof got.names === "boolean" ? got.names : DEFAULT_PREFS.names,
      size: typeof got.size === "number" && Number.isFinite(got.size)
        ? clampWidth(got.size, TILE_SIZE.min, TILE_SIZE.max) : DEFAULT_PREFS.size,
      folderSort: FOLDER_SORTS.some((s) => s.id === got.folderSort)
        ? (got.folderSort as FolderSort) : DEFAULT_PREFS.folderSort,
      hideNormal: got.hideNormal === true,
    };
  } catch {
    return { ...DEFAULT_PREFS };
  }
}

export function savePrefs(p: MadeViewPrefs): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(p));
  } catch {
    // a private window or full storage: the settings last this visit only
  }
}

/** The view settings and a setter that merges a change and keeps it. */
export function useMadeViewPrefs(): [MadeViewPrefs, (change: Partial<MadeViewPrefs>) => void] {
  const [prefs, setPrefs] = useState<MadeViewPrefs>(loadPrefs);
  useEffect(() => savePrefs(prefs), [prefs]);
  const set = useCallback((change: Partial<MadeViewPrefs>) =>
    setPrefs((prev) => ({ ...prev, ...change })), []);
  return [prefs, set];
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const LEADING_WHEN = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})(?::\d{2})?\s*(?:[·|–—-]\s*)?(.*)$/u;

/** A folder's name for reading: its words first, the date it starts with
 *  short beside them ("29 Sep 00:47"; the year when it is not this one —
 *  `day` and `time` apart). A name that does not start with a date is its
 *  own title. */
export function folderLabel(name: string, now: Date = new Date()): {
  title: string; when: string | null; day: string | null; time: string | null;
} {
  const m = LEADING_WHEN.exec(name.trim());
  if (!m) return { title: name, when: null, day: null, time: null };
  const [, y, mo, d, h, mi, rest] = m;
  const month = MONTHS[Number(mo) - 1];
  if (!month) return { title: name, when: null, day: null, time: null };
  const year = Number(y) === now.getFullYear() ? "" : ` ${y}`;
  const day = `${Number(d)} ${month}${year}`;
  const time = `${h}:${mi}`;
  const when = `${day} ${time}`;
  return rest?.trim()
    ? { title: rest.trim(), when, day, time }
    : { title: when, when: null, day: null, time: null };
}

/** A folder as the list shows it: its OWN name (owner 2026-11-17: a model's
 *  name never names anything in Made's list — the 2026-11-05 rule that showed
 *  a folder's models in place of its name is retired), the date it starts
 *  with apart (`day`, `time`). */
export function folderTitle(f: Pick<MadeFolder, "name">, now: Date = new Date()): {
  title: string; day: string | null; time: string | null;
} {
  const label = folderLabel(f.name, now);
  return { title: label.title, day: label.day, time: label.time };
}

/** A run's quiet day in the list ("16 Nov"; the year when it is not this
 *  one), from when its newest result was made — local time. Null when unknown. */
export function runDay(latest: string | null | undefined, now: Date = new Date()): string | null {
  if (!latest) return null;
  const at = new Date(latest);
  if (Number.isNaN(at.getTime())) return null;
  const year = at.getFullYear() === now.getFullYear() ? "" : ` ${at.getFullYear()}`;
  return `${at.getDate()} ${MONTHS[at.getMonth()]}${year}`;
}

/** Each folder's quiet date in the list: its day ("15 Oct"), with the time
 *  only where a sibling shows the same name on the same day — the date is
 *  there to tell folders apart, no more. */
export function folderMetas(folders: readonly Pick<MadeFolder, "id" | "name" | "parent_id" | "models">[],
  now: Date = new Date()): Map<string, { title: string; date: string | null }> {
  const titled = folders.map((f) => ({ f, t: folderTitle(f, now) }));
  const seen = new Map<string, number>();
  for (const { f, t } of titled) {
    const k = `${f.parent_id ?? ""}\n${t.title}\n${t.day ?? ""}`;
    seen.set(k, (seen.get(k) ?? 0) + 1);
  }
  const out = new Map<string, { title: string; date: string | null }>();
  for (const { f, t } of titled) {
    const twin = (seen.get(`${f.parent_id ?? ""}\n${t.title}\n${t.day ?? ""}`) ?? 0) > 1;
    out.set(f.id, { title: t.title, date: t.day ? (twin ? `${t.day} ${t.time}` : t.day) : null });
  }
  return out;
}

interface Sortable {
  name: string;
  total?: number;
  count: number;
  latest?: string | null;
}

/** Folders of one level in the chosen order; ties by name. A folder with no
 *  result anywhere below it goes last in both date orders. */
export function sortFolders<T extends Sortable>(folders: readonly T[], by: FolderSort): T[] {
  const total = (f: T) => f.total ?? f.count;
  const byName = (a: T, b: T) => a.name.localeCompare(b.name, undefined, { numeric: true });
  return [...folders].sort((a, b) => {
    if (by === "most" || by === "fewest") {
      const d = by === "most" ? total(b) - total(a) : total(a) - total(b);
      return d || byName(a, b);
    }
    const x = a.latest ?? null;
    const y = b.latest ?? null;
    if (x === y) return byName(a, b);
    if (x === null) return 1;
    if (y === null) return -1;
    return by === "newest" ? (x < y ? 1 : -1) : (x < y ? -1 : 1);
  });
}

/** The folders by parent, each level in the chosen order. */
export function folderLevels(folders: readonly MadeFolder[], sort: FolderSort): Map<string | null, MadeFolder[]> {
  const m = new Map<string | null, MadeFolder[]>();
  for (const f of folders) {
    const k = f.parent_id ?? null;
    (m.get(k) ?? m.set(k, []).get(k)!).push(f);
  }
  for (const [k, level] of m) m.set(k, sortFolders(level, sort));
  return m;
}

/** Every folder in list order (parents first), each with its depth — the
 *  sections "group by folder" shows, and the "Move to folder" menu. */
export function folderOrder(byParent: Map<string | null, MadeFolder[]>, from: string | null = null,
  depth = 0, seen = new Set<string>()): { f: MadeFolder; depth: number }[] {
  const out: { f: MadeFolder; depth: number }[] = [];
  for (const f of byParent.get(from) ?? []) {
    if (seen.has(f.id)) continue;
    seen.add(f.id);
    out.push({ f, depth }, ...folderOrder(byParent, f.id, depth + 1, seen));
  }
  return out;
}

/** A tile's width in CSS px for the preview's `sizes` hint: the size it
 *  starts at grows to fill its row, at most about half again. */
export function tilePx(sizeRem: number, rootPx: number): number {
  return Math.round(sizeRem * rootPx * 1.5);
}
