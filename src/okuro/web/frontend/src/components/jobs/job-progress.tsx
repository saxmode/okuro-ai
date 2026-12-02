import { useEffect, useRef } from "react";
import { Loader2 } from "lucide-react";
import { Progress } from "@/components/ui/progress";
import { StatusBadge } from "@/components/ui/status-badge";
import { useJob } from "@/hooks/use-job";
import { isSettled, waitsUntil, type Job, type JobOutcome } from "@/lib/jobs-api";
import { cn } from "@/lib/utils";
import type { ColorClass } from "@/types/api";

const OUTCOME_TONE: Record<JobOutcome, ColorClass> = {
  ok: "success",
  noop: "neutral",
  skipped: "warning",
  partial: "warning",
  failed: "error",
  timeout: "error",
};

const OUTCOME_LABEL: Record<JobOutcome, string> = {
  ok: "done",
  noop: "nothing to do",
  skipped: "skipped",
  partial: "partly done",
  failed: "failed",
  timeout: "timed out",
};

/** The line under the label while the job has not settled. */
function waitingLine(job: Job): string {
  if (job.status === "requeued") return waitsUntil(job.not_before);
  if (job.status === "queued") return "queued";
  if (job.status === "waiting_gpu") return "waiting for the GPU";
  return "running";
}

/**
 * One durable job: its label, a bar while the count is known (a spinner while
 * it is not), then the outcome, the summary and — on a failure — the error.
 * A requeued job says when it runs ("waits until 06:30"). `onSettled` fires
 * once per job, when it reaches done / failed / cancelled.
 */
export function JobProgress({
  jobId,
  label,
  onSettled,
  intervalMs,
  className,
}: {
  jobId: string;
  /** shown until the first read lands */
  label?: string | null;
  onSettled?: (job: Job) => void;
  intervalMs?: number;
  className?: string;
}) {
  const { data: job, error } = useJob(jobId, { intervalMs });
  const fired = useRef<string | null>(null);
  const settled = isSettled(job);

  useEffect(() => {
    if (job && settled && fired.current !== job.id) {
      fired.current = job.id;
      onSettled?.(job);
    }
  }, [job, settled, onSettled]);

  const p = job?.progress;
  const known = !!p && typeof p.total === "number" && p.total > 0;
  const percent = known ? Math.min(100, Math.round((p!.done / p!.total!) * 100)) : 0;
  const outcome = job?.outcome ?? null;

  return (
    <div
      className={cn("flex flex-col gap-1.5 text-sm", className)}
      data-testid="job-progress"
      data-job-id={jobId}
      aria-live="polite"
    >
      <div className="flex items-center gap-2">
        {!settled && !error && <Loader2 className="size-3 shrink-0 animate-spin text-fg-muted" />}
        <span className="min-w-0 flex-1 truncate" title={job?.label ?? label ?? undefined}>
          {job?.label ?? label ?? "job"}
        </span>
        {outcome ? (
          <StatusBadge tone={OUTCOME_TONE[outcome] ?? "neutral"} label={OUTCOME_LABEL[outcome] ?? outcome} showDot />
        ) : job ? (
          <span className="text-xs text-fg-muted">{waitingLine(job)}</span>
        ) : null}
        {!settled && p && (
          <span className="text-xs tabular-nums text-fg-muted">
            {known ? `${p.done} / ${p.total}` : p.done}
            {p.unit ? ` ${p.unit}` : ""}
          </span>
        )}
      </div>
      {!settled && known && <Progress value={percent} aria-label={`${job?.label ?? "job"} progress`} />}
      {job?.status === "requeued" && job.reason && (
        <p className="text-xs text-fg-muted">{job.reason}</p>
      )}
      {settled && job?.summary && <p className="text-xs text-fg-muted">{job.summary}</p>}
      {settled && job?.error && <p className="text-xs text-error">{job.error}</p>}
      {error && <p className="text-xs text-error">Could not read the job — {error.message}</p>}
    </div>
  );
}
