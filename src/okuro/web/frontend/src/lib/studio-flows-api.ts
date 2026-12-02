// <!-- AGENT_HEADER
// role: code
// purpose: Client of okuro-studio's server flow store, /api/make/flows
//   (okuro-studio v2 S1-a/S1-c). A flow lives on the server per isolation
//   scope: every call goes through api(), so a write carries the page's
//   X-Okuro-Scope stamp (lib/isolation-scope) and the server answers in the
//   scope the request runs in. A save names the version it was read at; the
//   server refuses a stale one. refusalOf turns the server's refusals into
//   what the page does next: the flow moved on (reload it), an empty canvas
//   over a flow that has nodes (reload it), another isolation keeps it, it is
//   normal okuro's (read-only inside an isolation: copy it first), or it is
//   gone. flowDoc reads a stored doc back as the canvas's StudioDoc, every
//   key it does not know kept. Inside an isolation the list and a get also
//   give normal okuro's flows (`from_scope: "normal"`, `read_only`); copy
//   makes one the scope's own (a new flow). A FILM'S flow (Film plan A2:
//   doc.from_film {id, name}, the list's `from_film`) is written only by the film's
//   planner: the page opens it read-only (filmOf) and a write is refused
//   with film_owned — "change it in Shots".
// index: FlowSummary | StoredFlow | FlowSave | studioFlowsApi | FlowRefusal | FilmMark | filmOf
//   | VERSION_CONFLICT | EMPTY_OVER_POPULATED | OTHER_SCOPE | READ_ONLY_NORMAL | FILM_OWNED | refusalOf | flowDoc
//   | plainReason | scopeMark | scopedRead
// AGENT_HEADER_END -->
import { api, ApiError } from "./api";
import { scopeNow } from "./isolation-scope";
import type { StudioDoc2 } from "./studio-contract";
import { migrateDoc, type StudioDoc } from "./studio-graph";

const BASE = "/api/make/flows";

/** One flow in the list: GET /api/make/flows, and every write's answer. */
export interface FlowSummary {
  id: string;
  name: string;
  version: number;
  updated_at: string;
  /** inside an isolation: normal okuro's flow, read through — opened read-only */
  from_scope?: "normal";
  read_only?: boolean;
  /** the id of the film this flow is made from (Film plan A2): opened read-only */
  from_film?: string;
}

/** The film a flow is made from: its stored doc's `film` marker. */
export interface FilmMark {
  id: string;
  name: string | null;
}

/** The film a stored doc is made from (its `from_film` marker), or null (a flow of its own). */
export function filmOf(doc: unknown): FilmMark | null {
  const f = doc && typeof doc === "object" ? (doc as { from_film?: unknown }).from_film : null;
  if (!f || typeof f !== "object") return null;
  const m = f as { id?: unknown; name?: unknown };
  return typeof m.id === "string" && m.id ? { id: m.id, name: typeof m.name === "string" ? m.name : null } : null;
}

/** One flow as stored: GET /api/make/flows/{id}. `doc` is JSON as written. */
export interface StoredFlow extends FlowSummary {
  doc: unknown;
  created_at?: string;
}

/** A PUT: the doc, the version it was read at, the name when it changes.
 *  `allow_empty` only from Clear canvas — the one way an empty canvas
 *  replaces a flow that has nodes. */
export interface FlowSave {
  /** the Studio page writes the v2 doc (lib/studio-contract); the old tree its own */
  doc: StudioDoc | StudioDoc2;
  version: number;
  name?: string;
  allow_empty?: boolean;
}

function one(id: string): string {
  return `${BASE}/${encodeURIComponent(id)}`;
}

function write(method: "POST" | "PUT", body: unknown, keepalive = false): RequestInit {
  return { method, body: JSON.stringify(body), ...(keepalive ? { keepalive } : {}) };
}

export const studioFlowsApi = {
  /** The live flows of the scope the page runs in, the most recently changed first. */
  list: async (): Promise<FlowSummary[]> => {
    const got = await api<unknown>(BASE);
    return Array.isArray(got) ? (got as FlowSummary[]) : [];
  },
  get: (id: string) => api<StoredFlow>(one(id)),
  /** A new flow at version 1 (no name = the server's own). */
  create: (body: { name?: string; doc?: StudioDoc | StudioDoc2 }) => api<FlowSummary>(BASE, write("POST", body)),
  /** A flow this browser kept (Studio B1, localStorage) as a new server flow, verbatim. */
  importDoc: (doc: unknown, name?: string) =>
    api<FlowSummary>(`${BASE}/import`, write("POST", name ? { doc, name } : { doc })),
  /** `keepalive`: the save made while the page goes away. */
  save: (id: string, body: FlowSave, keepalive = false) => api<FlowSummary>(one(id), write("PUT", body, keepalive)),
  remove: (id: string) => api<{ deleted: string }>(one(id), { method: "DELETE" }),
  /** A NEW flow of the scope the page runs in with this flow's doc — inside an
   *  isolation, normal okuro's flow made its own ("Copy into this mode"). */
  copy: (id: string) => api<FlowSummary>(`${one(id)}/copy`, write("POST", {})),
};

/** The `code` of every 409 the flow routes answer ({code, error, current | scope}). */
export const VERSION_CONFLICT = "version_conflict";
/** an empty doc over a flow that has nodes, without allow_empty (S1-a guard) */
export const EMPTY_OVER_POPULATED = "empty_over_populated";
export const OTHER_SCOPE = "other_scope";
/** normal okuro's flow, written from inside an isolation: never written there */
export const READ_ONLY_NORMAL = "read_only_normal";
/** a film's flow, written by anyone but the film's planner: changed in Shots */
export const FILM_OWNED = "film_owned";

/** Why the server did not keep a write — each one stops the autosave. */
export type FlowRefusal =
  /** the flow moved on since it was read (another tab or window saved it) */
  | { kind: "stale"; current: StoredFlow | null }
  /** an empty canvas over a flow that has nodes, without Clear canvas */
  | { kind: "empty"; current: StoredFlow | null }
  /** another isolation keeps it (or the page now runs in another one) */
  | { kind: "scope"; scope: string | null }
  /** normal okuro's flow, read inside an isolation: copy it to change it */
  | { kind: "readonly" }
  /** a film's flow: only the film's Shots change it */
  | { kind: "film"; film: FilmMark | null }
  /** no such flow here any more */
  | { kind: "gone" };

function innerOf(e: ApiError): Record<string, unknown> {
  const body = e.details;
  const inner = body && typeof body === "object" ? (body as { detail?: unknown }).detail : undefined;
  return inner && typeof inner === "object" && !Array.isArray(inner) ? (inner as Record<string, unknown>) : {};
}

function storedOf(v: unknown): StoredFlow | null {
  if (!v || typeof v !== "object") return null;
  const s = v as Partial<StoredFlow>;
  return typeof s.id === "string" && typeof s.version === "number" ? (s as StoredFlow) : null;
}

/** The refusal a failed flow call carries, or null when it is not one (a
 *  network failure, a 422, a 5xx, a 409 of no known code: the edit is kept
 *  and tried again). The flow routes' 409s are read by their `code`; the
 *  isolation stamp's own 409 (extensions/web.py, {error, scope}, no code)
 *  is another isolation too. */
export function refusalOf(e: unknown): FlowRefusal | null {
  if (!(e instanceof ApiError)) return null;
  if (e.status === 404) return { kind: "gone" };
  if (e.status !== 409) return null;
  const inner = innerOf(e);
  const scope = typeof inner.scope === "string" ? inner.scope : null;
  switch (inner.code) {
    case VERSION_CONFLICT: return { kind: "stale", current: storedOf(inner.current) };
    case EMPTY_OVER_POPULATED: return { kind: "empty", current: storedOf(inner.current) };
    case OTHER_SCOPE: return { kind: "scope", scope };
    case READ_ONLY_NORMAL: return { kind: "readonly" };
    case FILM_OWNED: return { kind: "film", film: filmOf({ from_film: inner.from_film }) };
    case undefined: return "scope" in inner ? { kind: "scope", scope } : null;
    default: return null;
  }
}

/** Mark the page's isolation scope before an await; the returned check says
 *  whether it is still the same after. STRICT: an unknown scope (null) is
 *  never the same scope — the page writes nothing before the scope is known
 *  (StudioTab stays closed until the extensions answered), so a mark without
 *  a scope is a write that should not have happened. An answer that lands
 *  after red locked (red → normal) is DROPPED, never written into the other
 *  scope's cache (S1-e review, red visibility). */
export function scopeMark(): () => boolean {
  const at = scopeNow();
  return () => at !== null && scopeNow() === at;
}

/** A read that never fills another scope's cache: it throws when the
 *  isolation scope changed while ``what`` was read (the flows list, the lenses
 *  and the readings guard the same way, inline). */
export async function scopedRead<T>(read: () => Promise<T>, what: string): Promise<T> {
  const same = scopeMark();
  const got = await read();
  if (!same()) throw new Error(`the isolation scope changed while ${what} was read`);
  return got;
}

/** Why a call failed, in plain words for the page — never raw error text: a
 *  {message, details} body (okuro.notify.errors.plain_error — S1-a's 422s,
 *  the reader's 404 / 422 / 503) says its message at ANY status, it was
 *  written to be shown; below 500 a refusal's {code, error} or a plain-text
 *  detail is a sentence too; FastAPI's own validation 422 (a list of field
 *  errors), a raw 5xx and a network failure get `fallback`. */
export function plainReason(e: unknown, fallback: string): string {
  if (!(e instanceof ApiError)) return fallback;
  const detail = e.details && typeof e.details === "object" ? (e.details as { detail?: unknown }).detail : undefined;
  const d = detail && typeof detail === "object" && !Array.isArray(detail) ? detail as { message?: unknown; error?: unknown } : null;
  if (d && typeof d.message === "string" && d.message.trim()) return d.message;
  if (e.status >= 500) return fallback;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (d && typeof d.error === "string" && d.error.trim()) return d.error;
  return fallback;
}

/** A stored doc as the canvas's flow: nodes and edges lists (else null), `v`
 *  set, every other key kept as it was written — an old-grammar flow read into
 *  the one Prompt slot and reference slot (S3, studio-graph migrateDoc). */
export function flowDoc(doc: unknown): StudioDoc | null {
  if (!doc || typeof doc !== "object" || Array.isArray(doc)) return null;
  const d = doc as Record<string, unknown>;
  if (!Array.isArray(d.nodes) || !Array.isArray(d.edges)) return null;
  return migrateDoc({ ...d, v: 1 } as unknown as StudioDoc);
}
