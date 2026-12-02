/**
 * Durable jobs — the client for GET /api/jobs/{id} (src/okuro/web/app.py,
 * shape from okuro.jobs.view.job_view) and the ONE helper every long knowledge
 * call site uses to tell a job handle from a synchronous answer.
 *
 * The long routes (POST /api/files, /api/files/folder, /api/files/{id}/claims,
 * /api/files/{id}/version, /api/corpora/{id}/sync, /api/library/discover/run,
 * /candidates/{id}/ingest and /attach) answer 202 with a job handle instead of
 * their body above a size threshold. The 202 body is the only one that carries
 * `job_id`, so the handle is told apart by that field — `api()` does not hand
 * the status code back.
 */
import { api, ApiError } from "@/lib/api";

/** runner state — okuro.jobs.store.STATES */
export type JobStatus =
  | "queued" | "running" | "waiting_gpu" | "requeued" | "done" | "failed" | "cancelled";

/** null while the job runs; `timeout` is accepted for forward compatibility */
export type JobOutcome = "ok" | "noop" | "skipped" | "partial" | "failed" | "timeout";

export interface JobProgressInfo {
  done: number;
  /** null = the count is not known yet (spinner, no bar) */
  total: number | null;
  unit: string;
  label: string;
}

/** GET /api/jobs/{id} */
export interface Job {
  id: string;
  kind: string;
  label: string;
  status: JobStatus | string;
  outcome: JobOutcome | null;
  progress: JobProgressInfo | null;
  /** the kind's result JSON, once settled */
  result?: Record<string, unknown>;
  summary?: string;
  /** present when the outcome is failed or skipped */
  error?: string | null;
  reason?: string | null;
  /** ISO time a requeued job waits for (the 03:30–06:30 quiet window ends 06:30) */
  not_before?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
}

/** The 202 body: `{job_id, kind, label, status, reason, not_before, why?, poll?}`.
 *  The corpus sync answer carries the same fields beside its own `id`. */
export interface JobHandle {
  job_id: string;
  kind?: string | null;
  label?: string | null;
  status?: string | null;
  reason?: string | null;
  not_before?: string | null;
  why?: string;
  poll?: string;
}

export const SETTLED_STATUSES: readonly string[] = ["done", "failed", "cancelled"];

export const jobsApi = {
  get: (id: string) => api<Job>(`/api/jobs/${encodeURIComponent(id)}`),
};

export function isJobHandle(v: unknown): v is JobHandle {
  return (
    !!v && typeof v === "object" &&
    typeof (v as { job_id?: unknown }).job_id === "string" &&
    (v as { job_id: string }).job_id !== ""
  );
}

/** Either the job a route started, or its synchronous body. */
export type Started<T> = { job: JobHandle; body?: undefined } | { job?: undefined; body: T };

/** THE one place a mutation response is split: a 202 job handle, or the body. */
export function splitJob<T>(res: T | JobHandle): Started<T> {
  return isJobHandle(res) ? { job: res } : { body: res as T };
}

/** A 409 "already running" that names the running job (corpus sync) — its id,
 *  so the caller follows that job instead of reporting an error. */
export function conflictJobId(e: unknown): string | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const detail = (e.details as { detail?: unknown } | undefined)?.detail;
  const id = detail && typeof detail === "object" ? (detail as { job_id?: unknown }).job_id : null;
  return typeof id === "string" && id ? id : null;
}

export function isSettled(job: Pick<Job, "status" | "outcome"> | null | undefined): boolean {
  return !!job && (SETTLED_STATUSES.includes(job.status) || job.outcome != null);
}

/** "waits until 06:30" — the local clock time of `not_before`, or the quiet
 *  window's end when the row carries none. */
export function waitsUntil(notBefore: string | null | undefined): string {
  if (notBefore) {
    const d = new Date(notBefore);
    if (!Number.isNaN(d.getTime())) {
      return `waits until ${d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false })}`;
    }
  }
  return "waits until 06:30";
}

/** The file a settled ingest / claims / fetch job names in its result. */
export function jobFile<F = { id: string }>(job: Pick<Job, "result"> | null | undefined): F | null {
  const f = job?.result?.file;
  return f && typeof f === "object" && typeof (f as { id?: unknown }).id === "string" ? (f as F) : null;
}

/** Outcomes that did the work (a `noop` is "already there" — still fine). */
export function succeeded(job: Pick<Job, "outcome">): boolean {
  return job.outcome === "ok" || job.outcome === "noop" || job.outcome === "partial";
}
