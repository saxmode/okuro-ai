// <!-- AGENT_HEADER
// role: code
// purpose: JOIN A FILM (Film plan A4, /api/make/films/{id}/join): the film's
//   locked clips, in shot order, into ONE clip in Made — a new version each
//   time the cut changes; an older version is never overwritten. GET says
//   whether the cut is complete (and which shots have no locked clip), the
//   newest join job, every joined version and the one that matches the cut
//   now, and why a join cannot start (`says`). POST starts the join: a job
//   handle followed with GET /api/jobs/{id} (hooks/use-job); a refusal is a
//   409 read by its `code`. Every call goes through api(), so a write carries
//   the page's X-Okuro-Scope stamp.
// index: JoinVersion | JoinJob | FilmJoinView | JoinStarted | joinApi | joinKey | joinRefusal |
//   madeHref
// AGENT_HEADER_END -->
import { api, ApiError } from "./api";
import type { JobHandle } from "./jobs-api";

const enc = encodeURIComponent;

export interface JoinVersion {
  asset: string;
  version: number;
  made_at: string | null;
  duration_s: number | null;
  /** how many shots it joined */
  shots: number;
  /** its cut is the film's cut now (and its file is there) */
  matches: boolean;
  url: string;
}

export interface JoinJob {
  id: string;
  state: string;
  reason: string | null;
  not_before: string | null;
}

/** GET /api/make/films/{id}/join */
export interface FilmJoinView {
  complete: boolean;
  /** shot numbers without a locked clip */
  missing: number[];
  key: string | null;
  job: JoinJob | null;
  /** a join of this film is under way */
  joining: boolean;
  /** newest first */
  versions: JoinVersion[];
  /** the version that matches the cut now */
  current: number | null;
  can_join: boolean;
  /** why it cannot join now, in plain words */
  says: string | null;
}

export interface JoinStarted extends JobHandle {
  key: string;
  shots: number;
}

export const joinApi = {
  get: (id: string) => api<FilmJoinView>(`/api/make/films/${enc(id)}/join`),
  start: (id: string) => api<JoinStarted>(`/api/make/films/${enc(id)}/join`, { method: "POST", body: "{}" }),
};

/** Per scope: nothing joined inside an isolation is cached for normal okuro. */
export const joinKey = (scope: string, id: string) => ["studio", "film-join", scope, id] as const;

/** A refused join, read by its code: `busy` names the join under way (follow it). */
export function joinRefusal(e: unknown): { code: string; message: string; jobId: string | null } | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const body = e.details;
  const inner = body && typeof body === "object" ? (body as { detail?: Record<string, unknown> }).detail : undefined;
  if (!inner || typeof inner !== "object" || typeof inner.code !== "string") return null;
  return {
    code: inner.code,
    message: typeof inner.error === "string" ? inner.error : e.message,
    jobId: typeof inner.job_id === "string" ? inner.job_id : null,
  };
}

/** Made with this item's card open. */
export function madeHref(asset: string): string {
  return `/deliver/produce?view=made&item=${enc(asset)}`;
}
