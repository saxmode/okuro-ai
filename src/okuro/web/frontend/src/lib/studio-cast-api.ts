// <!-- AGENT_HEADER
// role: code
// purpose: The Studio cast (Film plan A1, /api/make/cast): the people, places
//   and looks a person keeps for re-use across shots — a name, the "use as"
//   role it plays, its pictures (Made ids, the first is the main view) and its
//   locked facts. Every call goes through api(), so a write carries the page's
//   X-Okuro-Scope stamp and the cast lives in the scope the page runs in. A
//   save names the version it was read at; a stale one is a 409 the caller
//   answers by reading again (castRefusal). Inside an isolation normal okuro's
//   kept things are read through (`from_scope: "normal"`): a save makes the
//   scope's own copy (same id), a remove is refused (read_only_normal).
//   Character I: samePerson asks whether a picture still shows a kept person.
// index: CastEntry | CastPicture | KeepableRole | Proposal | SamePerson | castApi | samePersonWords
//   | castKey | castRefusal (+ current)
// AGENT_HEADER_END -->
import { api, ApiError } from "./api";

const BASE = "/api/make/cast";

export interface CastPicture {
  asset: string;
  view?: string;
}

/** One kept thing: GET /api/make/cast, and every write's answer. */
export interface CastEntry {
  id: string;
  name: string;
  role: string;
  pictures: CastPicture[];
  facts: string[];
  source: { asset: string; handle?: string } | null;
  version: number;
  created_at: string;
  updated_at: string;
  /** inside an isolation: normal okuro's, read through — saving keeps the scope's own copy */
  from_scope?: "normal";
}

/** A role a kept thing may play (the "use as" catalogue's who + look families). */
export interface KeepableRole {
  id: string;
  family: string;
  label: string;
  takes: string[];
  /** a same-person check applies to it (Character I) */
  person?: boolean;
}

/** "Keep as …" for one handle of a picture's stored reading: the role whose
 *  label IS the handle's name, else null (the person picks). */
export interface Proposal {
  handle: string;
  role: string | null;
  facts: string[];
}

/** CHECK SAME PERSON (Character I): okuro's local vision model compared a picture
 *  or clip with a kept person's other views. Open (waiting / checking) until it
 *  answers — ask again (samePersonGet) to follow it; `same` only when done. */
export interface SamePerson {
  id: string | null;
  state: "waiting" | "checking" | "done" | "failed" | "refused" | "skipped" | (string & {});
  same: "yes" | "no" | "unsure" | null;
  /** done: whether any picture of it showed a face to judge — false: unsure for want of one */
  face?: boolean | null;
  reasons: string[];
  says: string | null;
  error: string | null;
  views: string[];
  result: string | null;
}

export interface CastWrite {
  name: string;
  role: string;
  pictures: CastPicture[];
  facts: string[];
}

function one(id: string): string {
  return `${BASE}/${encodeURIComponent(id)}`;
}

export const castApi = {
  list: async (): Promise<CastEntry[]> => {
    const got = await api<unknown>(BASE);
    return Array.isArray(got) ? (got as CastEntry[]) : [];
  },
  roles: async (): Promise<KeepableRole[]> => {
    const got = await api<unknown>(`${BASE}/roles`);
    return Array.isArray(got) ? (got as KeepableRole[]) : [];
  },
  propose: (asset: string) =>
    api<{ reading: "done" | "none"; proposals: Proposal[] }>(`${BASE}/propose?asset=${encodeURIComponent(asset)}`),
  create: (body: CastWrite & { source?: { asset: string; handle?: string } }) =>
    api<CastEntry>(BASE, { method: "POST", body: JSON.stringify(body) }),
  save: (id: string, body: CastWrite & { version: number }) =>
    api<CastEntry>(one(id), { method: "PUT", body: JSON.stringify(body) }),
  remove: (id: string) => api<{ deleted: string }>(one(id), { method: "DELETE" }),
  /** Does `asset` (a view, a result) still show this kept person? Waits a little for the answer. */
  samePerson: (id: string, asset: string) =>
    api<SamePerson>(`${one(id)}/same-person`, { method: "POST", body: JSON.stringify({ asset }) }),
  /** The same check, followed: answers at once (done, or still open). */
  samePersonGet: (id: string, asset: string) =>
    api<SamePerson>(`${one(id)}/same-person?asset=${encodeURIComponent(asset)}`),
};

/** A same-person answer in plain words (null while it is still open). */
export function samePersonWords(v: SamePerson | null | undefined): string | null {
  if (!v || v.state === "waiting" || v.state === "checking") return null;
  const why = v.reasons.length ? `: ${v.reasons.join("; ")}` : "";
  if (v.state === "done") {
    if (v.same === "yes") return "Same person.";
    if (v.same === "no") return `May not be the same person${why}.`;
    if (v.face === false) return "No face clear enough to compare — okuro cannot tell.";
    return `okuro is not sure it is the same person${why}.`;
  }
  if (v.state === "skipped") return v.error ? `Nothing to compare: ${v.error}.` : "Nothing to compare.";
  return `okuro could not check it${v.error ? `: ${v.error}` : ""}.`;
}

/** The query keys, per scope: nothing kept inside an isolation is cached for normal okuro. */
export const castKey = {
  list: (scope: string | null) => ["studio", "cast", scope ?? "-"] as const,
  roles: ["studio", "cast-roles"] as const,
  propose: (scope: string | null, asset: string) => ["studio", "cast-propose", scope ?? "-", asset] as const,
};

/** Why the server refused a write: the entry moved on (``current`` = the
 *  stored entry, to rebase onto) or another scope keeps it; null for anything else. */
export function castRefusal(e: unknown):
  { kind: "stale"; current: CastEntry | null } | { kind: "scope" } | { kind: "readonly" } | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const body = e.details;
  const inner = body && typeof body === "object" ? (body as { detail?: Record<string, unknown> }).detail : undefined;
  if (!inner || typeof inner !== "object") return null;
  if (inner.code === "other_scope") return { kind: "scope" };
  if (inner.code === "read_only_normal") return { kind: "readonly" };
  if (inner.code !== "version_conflict") return null;
  const c = inner.current as Partial<CastEntry> | undefined;
  const current = c && typeof c.id === "string" && typeof c.version === "number" ? (c as CastEntry) : null;
  return { kind: "stale", current };
}
