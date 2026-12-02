// <!-- AGENT_HEADER
// role: code
// purpose: Made PLAYLISTS — the page's side of media/made_playlists
//   (/api/made/playlists): named, ordered lists of clips that Made plays full
//   screen, again and again. The lists are kept SERVER-SIDE in the store of the
//   scope the page runs in (an isolated scope has lists of its own, and a list
//   can only hold clips of its own store), so nothing here keys a list by
//   scope: the server's answer IS the scope, `api()` stamps every write with the
//   scope the page knows (lib/isolation-scope) and PRODUCE resets every cached
//   read when the scope changes. The loop logic is plain functions so it is
//   testable without a player: where the next clip is (stepIndex: last → first),
//   reorder / remove, and which file to ask for — the clip itself, or its
//   VP9/WebM variant where the viewer cannot decode H.264 (the desktop app's Qt
//   WebEngine: memory b19f6fa5; `?variant=webm` on the file route,
//   assets/playable).
// index: Playlist | PlaylistSummary | playlistApi | stepIndex | moveItem | removeAt
//   | needsWebm | playUrl | PLAYLIST_KEY
// AGENT_HEADER_END -->
import { api } from "./api";
import type { MadeItem } from "./make-api";
import { tokenizeApiSrc } from "./slides-api";

export interface PlaylistSummary {
  id: string;
  name: string;
  /** the clips it plays now (a deleted result is not counted) */
  count: number;
  updated_at: string;
}

export interface Playlist {
  id: string;
  name: string;
  updated_at: string;
  ids: string[];
  /** the clips it plays now, in order (Made items) */
  items: MadeItem[];
}

/** The query keys, under "made" so any Made refresh reaches them. */
export const PLAYLIST_KEY = {
  all: ["made", "playlists"] as const,
  one: (id: string) => ["made", "playlist", id] as const,
};

const BASE = "/api/made/playlists";
const at = (id: string) => `${BASE}/${encodeURIComponent(id)}`;
const json = (method: string, body?: unknown) =>
  ({ method, ...(body === undefined ? {} : { body: JSON.stringify(body) }) });

/** The playlists of the scope the page runs in. */
export const playlistApi = {
  list: () => api<{ playlists: PlaylistSummary[] }>(BASE),
  get: (id: string) => api<Playlist>(at(id)),
  create: (name: string, ids: string[] = []) => api<Playlist>(BASE, json("POST", { name, ids })),
  rename: (id: string, name: string) => api<Playlist>(at(id), json("PATCH", { name })),
  /** save a new order (reorder / remove): the whole list, in play order */
  save: (id: string, ids: string[]) => api<Playlist>(at(id), json("PATCH", { ids })),
  /** the clips among `ids` go to the end; others and repeats are skipped */
  add: (id: string, ids: string[]) =>
    api<{ playlist: Playlist; added: number; skipped: number }>(`${at(id)}/items`, json("POST", { ids })),
  remove: (id: string) => api<{ deleted: string }>(at(id), json("DELETE")),
};

/** The place after (`dir` 1) or before (-1) `i` in a loop of `n`: the last
 *  clip is followed by the first, the first preceded by the last. */
export function stepIndex(i: number, n: number, dir: 1 | -1 = 1): number {
  if (n <= 0) return 0;
  return (((i + dir) % n) + n) % n;
}

/** `list` with the entry at `from` moved to `to` (both clamped to the list). */
export function moveItem<T>(list: readonly T[], from: number, to: number): T[] {
  const out = [...list];
  if (!out.length || from < 0 || from >= out.length) return out;
  const [it] = out.splice(from, 1);
  out.splice(Math.min(Math.max(to, 0), out.length), 0, it as T);
  return out;
}

/** `list` without the entry at `i` (an index outside the list changes nothing). */
export function removeAt<T>(list: readonly T[], i: number): T[] {
  return i < 0 || i >= list.length ? [...list] : [...list.slice(0, i), ...list.slice(i + 1)];
}

/** Can this viewer NOT decode H.264? The desktop app's Qt WebEngine cannot (its
 *  PySide6 wheels ship without the proprietary codecs): `canPlayType` answers
 *  "" there, "probably" / "maybe" in a browser. */
export function needsWebm(video?: Pick<HTMLVideoElement, "canPlayType">): boolean {
  try {
    const v = video ?? document.createElement("video");
    return v.canPlayType('video/mp4; codecs="avc1.42E01E"') === "";
  } catch {
    return false; // cannot ask: the clip itself
  }
}

/** The file to play for a clip: itself, or — where H.264 does not decode and the
 *  clip is not WebM already — its VP9/WebM variant (made once by the server). */
export function playUrl(item: Pick<MadeItem, "url" | "mime">, webm: boolean): string {
  const asWebm = webm && !/webm/i.test(item.mime ?? "");
  const url = asWebm ? `${item.url}${item.url.includes("?") ? "&" : "?"}variant=webm` : item.url;
  return tokenizeApiSrc(url) ?? url;
}
