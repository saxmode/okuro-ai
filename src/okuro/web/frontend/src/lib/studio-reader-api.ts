// <!-- AGENT_HEADER
// role: code
// purpose: Client of okuro-studio's READER (S2-a routes under /api/make, S2-b
//   page): a Thing on the canvas — a picture (a Made or uploaded item) or
//   words — is read into at most 5 handles, each with a family (who · look ·
//   words, or a user lens) and a peek. POST /read answers at once when the
//   reading is cached, else 202 waiting/reading; the page then polls GET
//   /read/{id}?asset= (naming its own item) until done or failed. A focus
//   ("only the jacket") or a saved lens reads again, cached per content.
//   Every call goes through api(), so a write carries the page's isolation
//   stamp; an answer that lands after the scope changed is dropped by the
//   caller (lib/studio-flows-api scopeMark). Errors are {detail: {message,
//   details}} in plain words — `whyNot` shows the message, never raw text.
//   PRE-LOAD (Studio speed, owner 2026-11-08): POST /read/warm keeps the
//   reader engine(s) ready while Studio is shown — free room only, nothing is
//   ever evicted for it; it answers at once with each reader's state and when
//   to ask again (retry_s). See studio/studio-reader-warm.
// index: ReadingState | Unread | Handle | Reading | Lens | ThingRef | ThingKind | WarmState |
//   WarmEngine | WarmAnswer | ReadOpts (a lens · one property by its word · a focus) | readerApi | isReading
//   | FAMILY_SLOT | FAMILY_WORD | handleKey | readingKey | refOf | readingQuery | whyNot
//   | Handles | handlesQuery | readerOf (which reader a medium needs: the server's
//   reads_as) | canRead
// AGENT_HEADER_END -->
import type { QueryClient } from "@tanstack/react-query";
import { api } from "./api";
import { plainReason, scopeMark } from "./studio-flows-api";
import type { StudioNode } from "./studio-graph";

export type ReadingState = "waiting" | "reading" | "done" | "failed" | "refused";

/** What GET /api/make/read answers when okuro has not read a Thing yet: nothing was started. */
export interface Unread { state: "unread"; asset: string | null; says: string }

/** One thing okuro found in a Thing: a name, its family, and what it holds. */
export interface Handle {
  id: string;
  name: string;
  family: "who" | "look" | "words" | "lens" | (string & {});
  peek: string;
}

export interface Reading {
  id: string;
  state: ReadingState;
  thing: "picture" | "words";
  asset: string | null;
  cached: boolean;
  handles: Handle[];
  description: string;
  lens: { name: string; question: string } | null;
  focus: { text: string } | null;
  /** what an open reading is doing, in plain words */
  says: string | null;
  /** why a failed or refused reading has no handles, in plain words */
  error: string | null;
}

export interface Lens {
  id: string;
  name: string;
  question: string;
  created_at?: string;
}

/** What a Thing node reads: an item (a picture) or words. */
export type ThingRef = { asset: string } | { text: string };

/** The kinds of Thing the reader reads. */
export type ThingKind = "picture" | "words";

/** A reader's pre-load state: up and ready · being loaded · no free room now
 *  (it loads when there is room) · not activated (its first reading does it)
 *  · refused (inside an isolation, not on this computer) · not reachable. */
export type WarmState = "ready" | "loading" | "waiting_room" | "cold" | "refused" | "unreachable";

export interface WarmEngine {
  kinds: ThingKind[];
  engine: string | null;
  state: WarmState;
  /** what it is doing, in plain words (null when ready) */
  says: string | null;
  gpu: number | null;
}

export interface WarmAnswer {
  /** the least ready reader's state */
  state: WarmState;
  engines: WarmEngine[];
  /** ask again after this many seconds while Studio is shown */
  retry_s: number;
}

const post = (body: unknown): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

/** How a Thing is read: a saved lens (by name), ONE property by its word (read on
 *  demand: "+ Property", a handle the reading did not pick — the server names it by
 *  the handle the word means, "lighting" is Light), or a focus. */
export type ReadOpts = { lens?: string; property?: string; focus?: string };

export const readerApi = {
  /** Read a Thing (with a lens, a property or a focus): the reading, done or still open. */
  read: (thing: ThingRef, opts: ReadOpts = {}) =>
    api<Reading>("/api/make/read", post({
      ...thing,
      ...(opts.lens ? { lens: opts.lens } : opts.property ? { lens: { name: opts.property } } : {}),
      ...(opts.focus ? { focus: { text: opts.focus } } : {}),
    })),
  /** The reading okuro ALREADY HAS of a Thing — a GET that never starts one (class A11: opening
   *  a page never writes). Unread: nothing is known yet; `read` starts it when the person asks. */
  stored: (thing: ThingRef, opts: ReadOpts = {}) => {
    const q = new URLSearchParams("asset" in thing ? { asset: thing.asset } : { text: thing.text });
    if (opts.lens) q.set("lens", opts.lens);
    else if (opts.property) q.set("property", opts.property);
    if (opts.focus) q.set("focus", opts.focus);
    return api<Reading | Unread>(`/api/make/read?${q.toString()}`);
  },
  /** An open reading, polled — naming the item the poll asks about. */
  get: (id: string, asset?: string | null) =>
    api<Reading>(`/api/make/read/${encodeURIComponent(id)}${asset ? `?asset=${encodeURIComponent(asset)}` : ""}`),
  /** Keep the reader(s) ready — every kind, or the ones named. Answers at once. */
  warm: (kinds?: ThingKind[]) => api<WarmAnswer>("/api/make/read/warm", post(kinds ? { kinds } : {})),
  lenses: () => api<Lens[]>("/api/make/lenses"),
  /** The handle vocabulary and which media a Thing may be (``readable``:
   *  read as it is, or through a way the live palette has — a sound written
   *  down by a Module, a clip through its frame), and which reader each
   *  readable medium needs (``reads_as``, the server's own rule). */
  handles: () => api<Handles>("/api/make/handles"),
  addLens: (name: string, question?: string) =>
    api<Lens>("/api/make/lenses", post(question ? { name, question } : { name })),
  removeLens: (id: string) => api<{ deleted: string }>(`/api/make/lenses/${encodeURIComponent(id)}`, { method: "DELETE" }),
};

/** A reading still being made (poll it). */
export function isReading(r: Reading | null | undefined): boolean {
  return !!r && (r.state === "waiting" || r.state === "reading");
}

/** The colour slot of each family — the kit's category colours only. */
export const FAMILY_SLOT: Record<string, string> = {
  words: "category-1", who: "category-3", look: "category-4", lens: "category-5",
};

export const FAMILY_WORD: Record<string, string> = {
  who: "who or what", look: "look", words: "words", lens: "your question",
};

/** The key a handle is wired by in the flow doc: its name (stable across
 *  readings), a lens's handle by the lens's name. */
export function handleKey(h: Pick<Handle, "name" | "family">): string {
  return h.family === "lens" ? `lens:${h.name}` : h.name;
}

/** The cache key of one reading of one Thing — under the page's scope: a
 *  reading made in an isolation never fills another scope's cache. */
export function readingKey(scope: string, thing: ThingRef | null, opts: ReadOpts = {}) {
  const what = thing ? ("asset" in thing ? `asset:${thing.asset}` : `text:${thing.text}`) : "";
  return ["studio", "reading", scope, what, opts.lens ?? (opts.property ? `property:${opts.property}` : ""), opts.focus ?? ""] as const;
}

/** The Thing a node reads (null = nothing to read yet). */
export function refOf(node: StudioNode): ThingRef | null {
  if (node.thing?.asset?.id) return { asset: node.thing.asset.id };
  const text = node.thing?.text?.trim();
  return text ? { text } : null;
}

/** What okuro already has of a Thing, as a query: GET only — never starts a reading (class A11:
 *  opening a page never writes). A done reading lands in the reading's own entry
 *  (:func:`readingKey`), so the query that starts one when the person asks finds it there. */
export function storedReadingQuery(scope: string, qc: QueryClient, thing: ThingRef | null, opts: ReadOpts = {}) {
  const key = readingKey(scope, thing, opts);
  return {
    queryKey: [...key, "stored"] as const,
    enabled: !!thing,
    retry: false,
    staleTime: Infinity,
    queryFn: async (): Promise<Reading | Unread> => {
      const same = scopeMark();
      const got = await readerApi.stored(thing!, opts);
      if (!same()) throw new Error("the isolation scope changed while this was read");
      if (got.state === "done" && qc.getQueryData(key) === undefined) qc.setQueryData(key, got);
      return got;
    },
  } as const;
}

/** One reading of a Thing as a query: POST once, then poll GET while okuro
 *  reads it. Cached under the page's scope; an answer that lands after the
 *  scope changed is dropped, never written into another scope's cache. The
 *  Thing node and every Maker it feeds share these entries. `enabled` false:
 *  nothing is asked (a page starts a reading only when the person asks for one). */
export function readingQuery(scope: string, qc: QueryClient, thing: ThingRef | null, opts: ReadOpts = {}, enabled = true) {
  const key = readingKey(scope, thing, opts);
  return {
    queryKey: key,
    enabled: !!thing && enabled,
    retry: false,
    staleTime: Infinity,
    queryFn: async (): Promise<Reading> => {
      const same = scopeMark();
      const before = qc.getQueryData<Reading>(key);
      const asset = thing && "asset" in thing ? thing.asset : null;
      const got = before && isReading(before)
        ? await readerApi.get(before.id, asset)
        : await readerApi.read(thing!, opts);
      if (!same()) throw new Error("the isolation scope changed while this was read");
      return got;
    },
    refetchInterval: (q: { state: { data?: Reading } }) => (isReading(q.state.data) ? 1000 : false),
  } as const;
}

/** Why a reader call did not work, in plain words (its 422 / 404 / 503
 *  message; FastAPI's own validation or a network failure gets `fallback`). */
export function whyNot(e: unknown, fallback = "okuro could not read this right now."): string {
  return plainReason(e, fallback);
}

/** What GET /api/make/handles says about media (the rest of it is the vocabulary). */
export interface Handles {
  readable?: string[];
  not_read_yet?: string[];
  /** medium -> the reader it needs (media/studio_readable.reads_as: a clip
   *  through its frame is a picture, a sound a Module writes down is words) */
  reads_as?: Record<string, ThingKind>;
}

/** The handles answer as one shared query (the strip, every Thing, the pre-load). */
export const handlesQuery = { queryKey: ["studio", "handles"], queryFn: () => readerApi.handles(), staleTime: 60_000 } as const;

/** Which reader a file of this medium needs — the SERVER's rule (``reads_as``),
 *  never the page's own: the Thing's reader and the drag-start pre-load ask
 *  it. null = not known (the answer not here yet, no medium) or not readable
 *  here. An older server without ``reads_as``: pictures and words as they are. */
export function readerOf(media: string | null | undefined, handles: Handles | null | undefined): ThingKind | null {
  if (!media || !handles) return null;
  if (handles.reads_as) return handles.reads_as[media] ?? null;
  return media === "image" || media === "mask" ? "picture" : media === "text" ? "words" : null;
}

/** Can a file of this medium be a Thing? The server's list (derived from the
 *  live palette); without it (an older server), pictures only. */
export function canRead(media: string | null, readable: readonly string[] | null | undefined): boolean {
  if (!media) return false;                         // not known what it is: not offered
  return readable ? readable.includes(media) : media === "image" || media === "mask";
}
