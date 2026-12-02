// <!-- AGENT_HEADER
// role: code
// purpose: A film's SHOT PLAN (Film plan A2, /api/make/films): a film = the
//   cast it uses + ordered shots (who · where · start picture · one change in
//   words · camera move · seconds). The server compiles each shot onto the
//   Studio runner — a Keyframe step, then a Clip step from the keyframe's
//   chosen take — and answers per shot what it still needs (`blocked`), the
//   badge of every role per step (exact · by words · not possible), the
//   seconds snapped to what the clip step makes, each step's takes, and the
//   cut (the locked clips in order). Every call goes through api(), so a
//   write carries the page's X-Okuro-Scope stamp. A save names the version
//   it was read at; a stale one is a 409 the page answers by asking, never
//   by adopting (filmRefusal). Inside an isolation normal okuro's films are
//   read through, read-only.
// index: Film | Shot | ShotStart | FilmPlan | ShotPlan | RoleBadge | FilmView | FilmSummary |
//   filmsApi | filmsKey | filmRefusal | HOW_WORDS | stepTakes | RoleRef / refsWords (CHAR-R)
// AGENT_HEADER_END -->
import { api, ApiError } from "./api";
import type { NodeView, Take } from "./studio-runs-api";
import type { FlowRun } from "./studio-runs-api";

const BASE = "/api/make/films";
const enc = encodeURIComponent;
const post = (body: unknown = {}): RequestInit => ({ method: "POST", body: JSON.stringify(body) });

export type StepId = "key" | "clip";
export const STEPS: readonly StepId[] = ["key", "clip"];
/** What each step is called on the page. */
export const STEP_NAME: Readonly<Record<StepId, string>> = { key: "Keyframe", clip: "Clip" };

export type ShotStart =
  | { from: "cast"; cast: string; picture?: string }
  | { from: "previous" }
  | { from: "made"; asset: string };

/** A clip's camera move (camera v1). */
export interface ShotCamera {
  v: 1;
  move: { name: string; amount?: number; speed?: string };
  set: string[];
}

export interface Shot {
  id: string;
  who: string[];
  where: string | null;
  start: ShotStart | null;
  change: string;
  camera: ShotCamera | null;
  seconds: number | null;
}

export interface Film {
  id: string;
  name: string;
  cast: string[];
  shots: Shot[];
  flow_id: string | null;
  version: number;
  created_at: string;
  updated_at: string;
  from_scope?: "normal";
  read_only?: boolean;
}

export interface FilmSummary {
  id: string;
  name: string;
  shots: number;
  version: number;
  updated_at: string;
  from_scope?: "normal";
  read_only?: boolean;
}

export type How = "exact" | "by_words" | "none" | (string & {});

/** CHAR-R: one of the step's pictures that shows a kept thing — its port and
 *  its number among the step's pictures (the start picture is 1). */
export interface RoleRef {
  port: string;
  asset: string;
  n: number;
  start?: boolean;
}

export interface RoleBadge {
  how: How;
  says: string;
  port?: string;
  /** the step's pictures that show it (a reference port each; the start picture first) */
  refs?: RoleRef[];
}

/** "picture 2" / "pictures 2, 4" — which of a step's pictures show a kept thing. */
export function refsWords(refs: readonly RoleRef[] | undefined): string {
  const ns = [...new Set((refs ?? []).map((r) => r.n))].sort((a, b) => a - b);
  if (!ns.length) return "";
  return ns.length === 1 ? `picture ${ns[0]}` : `pictures ${ns.join(", ")}`;
}

export interface ShotRole {
  role: string | null;
  label: string;
  cast?: string;
  name?: string | null;
  steps: Partial<Record<StepId, RoleBadge | null>>;
  says?: string;
}

export interface PlanStep {
  step: StepId;
  module: string;
  name: string | null;
  runnable: boolean;
  says: string | null;
  picture_port: string;
  text_port: string;
}

export interface ShotPlan {
  id: string;
  n: number;
  nodes: Record<string, string>;
  start: { from: string | null; asset: string | null; says: string | null };
  roles: ShotRole[];
  words: Record<StepId, string>;
  seconds: { asked: number | null; snapped: number | null; knob: string | null };
  camera: ShotCamera | null;
  /** why the shot cannot run yet, in plain words; null = it can */
  blocked: string | null;
}

export interface FilmPlan {
  steps: Record<StepId, PlanStep | null>;
  length: { knob: string; range: number[]; offers: number[] } | null;
  /** the clip step takes a camera move */
  camera: boolean;
  shots: ShotPlan[];
}

export interface FilmCut {
  complete: boolean;
  shots: { shot: string; n: number; take: string | null; asset: string | null; seconds: number | null }[];
}

/** GET /api/make/films/{id}: the film, its plan, each step's takes, the cut. */
export interface FilmView extends Film {
  plan: FilmPlan;
  takes: Record<string, Partial<Record<StepId, NodeView>>>;
  cut: FilmCut;
}

export interface FilmWrite {
  name: string;
  cast: string[];
  shots: Shot[];
}

export interface RunAnswer {
  run: FlowRun;
  skipped: { shot: string; n: number; says: string }[];
  flow_id: string;
}

/** A badge's `how` in the page's words. */
export const HOW_WORDS: Readonly<Record<string, string>> = {
  exact: "exact", by_words: "by words", none: "not possible",
};

function one(id: string): string {
  return `${BASE}/${enc(id)}`;
}

export const filmsApi = {
  list: async (): Promise<FilmSummary[]> => {
    const got = await api<unknown>(BASE);
    return Array.isArray(got) ? (got as FilmSummary[]) : [];
  },
  get: (id: string) => api<FilmView>(one(id)),
  create: (body: Partial<FilmWrite>) => api<Film>(BASE, post(body)),
  save: (id: string, body: FilmWrite & { version: number }) =>
    api<Film>(one(id), { method: "PUT", body: JSON.stringify(body) }),
  remove: (id: string) => api<{ deleted: string }>(one(id), { method: "DELETE" }),
  copy: (id: string) => api<Film>(`${one(id)}/copy`, post()),
  run: (id: string, shots: string[] | "all") => api<RunAnswer>(`${one(id)}/run`, post({ shots })),
  take: (id: string, shot: string, step: StepId, take: string, action: "choose" | "lock" | "unlock") =>
    api<FilmView>(`${one(id)}/shots/${enc(shot)}/${step}/takes/${enc(take)}/${action}`, post()),
  newTake: (id: string, shot: string, step: StepId) =>
    api<{ run: FlowRun; flow_id: string }>(`${one(id)}/shots/${enc(shot)}/${step}/takes`, post()),
};

/** The query keys, per scope: nothing made inside an isolation is cached for normal okuro. */
export const filmsKey = {
  list: (scope: string) => ["studio", "films", scope] as const,
  one: (scope: string, id: string) => ["studio", "film", scope, id] as const,
};

/** Why the server refused a write or a run, read by its `code`: the film
 *  moved on (`current` = the stored film), another scope or normal okuro
 *  keeps it, nothing could run (`skipped` says why per shot), a run is going. */
export function filmRefusal(e: unknown):
  | { kind: "stale"; current: Film | null }
  | { kind: "scope" }
  | { kind: "readonly" }
  | { kind: "nothing"; skipped: RunAnswer["skipped"]; message: string }
  | { kind: "busy"; message: string }
  | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const body = e.details;
  const inner = body && typeof body === "object" ? (body as { detail?: Record<string, unknown> }).detail : undefined;
  if (!inner || typeof inner !== "object") return null;
  const message = typeof inner.error === "string" ? inner.error : "";
  if (inner.code === "other_scope") return { kind: "scope" };
  if (inner.code === "read_only_normal") return { kind: "readonly" };
  if (inner.code === "busy") return { kind: "busy", message };
  if (inner.code === "nothing_to_run") {
    return { kind: "nothing", message, skipped: Array.isArray(inner.skipped) ? (inner.skipped as RunAnswer["skipped"]) : [] };
  }
  if (inner.code !== "version_conflict") return null;
  const c = inner.current as Partial<Film> | undefined;
  const current = c && typeof c.id === "string" && typeof c.version === "number" ? (c as Film) : null;
  return { kind: "stale", current };
}

/** A step's takes that made something, newest first. */
export function stepTakes(view: NodeView | undefined): Take[] {
  return (view?.takes ?? []).filter((t) => t.state === "done" && t.asset_ids.length > 0);
}

/** A new, empty shot (the server keeps the id given). */
export function newShot(start: ShotStart | null = null): Shot {
  const id = (globalThis.crypto?.randomUUID?.() ?? `${Date.now()}${Math.random()}`).replace(/[^A-Za-z0-9]/g, "").slice(0, 12);
  return { id, who: [], where: null, start, change: "", camera: null, seconds: null };
}
