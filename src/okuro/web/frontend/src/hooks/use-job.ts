import { useQuery } from "@tanstack/react-query";
import { ApiError } from "@/lib/api";
import { isSettled, jobsApi, type Job } from "@/lib/jobs-api";

/** How often a running job is read — GET /api/jobs/{id}. */
export const JOB_POLL_MS = 2000;

/**
 * One durable job, read every 2 s until it settles (done / failed / cancelled),
 * then left alone. Every call site that follows the same id shares one query,
 * so a job shown in two places is polled once. A 404 (no such job) stops too.
 */
export function useJob(jobId: string | null | undefined, opts: { intervalMs?: number } = {}) {
  const interval = opts.intervalMs ?? JOB_POLL_MS;
  return useQuery<Job, Error>({
    queryKey: ["jobs", jobId],
    queryFn: () => jobsApi.get(jobId!),
    enabled: !!jobId,
    retry: (n, e) => !(e instanceof ApiError && e.status === 404) && n < 2,
    refetchInterval: (q) => {
      const e = q.state.error;
      if (e instanceof ApiError && e.status === 404) return false;
      return isSettled(q.state.data) ? false : interval;
    },
  });
}
