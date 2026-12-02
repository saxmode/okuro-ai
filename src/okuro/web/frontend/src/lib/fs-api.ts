/**
 * The filesystem browser's client — GET /api/fs/browse and /api/fs/roots
 * (src/okuro/web/app.py). Read-only: it lists folders on the okuro host so a
 * path field can be filled by browsing instead of typing. Secrets stores come
 * back as `locked` entries and are refused when asked for directly.
 */
import { api } from "@/lib/api";

export type FsEntryKind = "dir" | "file";

export interface FsEntry {
  name: string;
  path: string;
  kind: FsEntryKind;
  /** Bytes; null for folders. */
  size: number | null;
  /** Seconds since the epoch; null when the entry could not be stat'ed. */
  mtime: number | null;
  /** A secrets store (keyring, .ssh, .gnupg) — shown, never entered. */
  locked?: boolean;
}

export interface FsListing {
  path: string;
  parent: string | null;
  entries: FsEntry[];
  /** More entries exist than the listing returns (cap 2000). */
  truncated: boolean;
}

export interface FsRoot {
  label: string;
  path: string;
}

export interface BrowseOptions {
  showHidden?: boolean;
  /** List files as well as folders. Default true. */
  files?: boolean;
  /** Narrow the files to these extensions (".pdf"). */
  ext?: string[];
}

export const fsApi = {
  browse: (path: string, opts: BrowseOptions = {}) => {
    const qs = new URLSearchParams({ path });
    if (opts.showHidden) qs.set("show_hidden", "true");
    if (opts.files === false) qs.set("files", "false");
    if (opts.ext?.length) qs.set("ext", opts.ext.join(","));
    return api<FsListing>(`/api/fs/browse?${qs.toString()}`);
  },
  roots: () => api<{ roots: FsRoot[] }>("/api/fs/roots"),
};

/** Breadcrumb segments of an absolute path: "/" first, then each folder. */
export function pathSegments(path: string): { label: string; path: string }[] {
  const parts = path.split("/").filter(Boolean);
  const out = [{ label: "/", path: "/" }];
  let acc = "";
  for (const part of parts) {
    acc += `/${part}`;
    out.push({ label: part, path: acc });
  }
  return out;
}

/** The folder containing `path`, or null at the top. Works on typed text. */
export function parentOf(path: string): string | null {
  const trimmed = path.replace(/\/+$/, "");
  if (!trimmed || trimmed === "~") return null;
  const cut = trimmed.lastIndexOf("/");
  if (cut < 0) return null;
  return cut === 0 ? "/" : trimmed.slice(0, cut);
}

/** True when `name` ends with one of `ext` (case-insensitive, dot optional). */
export function matchesExt(name: string, ext: string[] | undefined): boolean {
  if (!ext?.length) return true;
  const lower = name.toLowerCase();
  return ext.some((e) => lower.endsWith((e.startsWith(".") ? e : `.${e}`).toLowerCase()));
}
