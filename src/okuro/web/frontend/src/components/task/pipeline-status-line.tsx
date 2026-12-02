import { cn } from "@/lib/utils";
import { renderTone } from "@/lib/color-class";
import { heartbeatText, isMoving, toneRole } from "@/lib/projection";
import type { Projection } from "@/types/projection";

/**
 * The top line of the Pipeline (table 34fa088f, element "top line"): the
 * three things every screen states in under 5 s — status word · one-line why
 * · what okuro needs ("Nothing needed from you" included) — plus the one
 * progress figure and how fresh the run is; on the phone (`compact`) also
 * the drawn workflow's version and the owner's Try permission. Every word is
 * the feed's.
 */
export function PipelineStatusLine({
  projection,
  compact = false,
}: {
  projection?: Projection | null;
  /** Phone: the list's own gutter, not the desktop node-flow padding. */
  compact?: boolean;
}) {
  if (!projection?.state) return null;
  const tone = renderTone(toneRole(projection.state.tone));
  const beat = heartbeatText(projection);
  const moving = isMoving(projection.state.motion);
  return (
    <div
      // Pinned to the top of the Pipeline's scroll area: the page scrolls to
      // the active step, and the three facts must stay in view. Two lines at
      // most, so a narrow column keeps its room for the nodes.
      className={cn(
        "sticky top-0 z-20 space-y-0.5 border-b border-border bg-surface py-1.5 text-xs",
        compact ? "px-1" : "px-10",
      )}
      data-testid="pipeline-status-line"
      data-state={projection.state.key}
    >
      <div className="flex min-w-0 items-baseline gap-2">
        <span className={cn("inline-flex shrink-0 items-center gap-1.5 font-bold case-label tracking-wider", tone.text)}>
          <span
            className={cn("inline-block h-1.5 w-1.5 rounded-full bg-current", moving && "motion-safe:animate-pulse")}
            aria-hidden
          />
          {projection.state.word}
        </span>
        <span className="min-w-0 truncate text-fg" data-testid="pipeline-needs" title={projection.needs?.text}>
          {projection.needs?.text}
        </span>
      </div>
      <div className="flex min-w-0 items-baseline gap-3 text-2xs text-tertiary">
        {projection.why && (
          <span className="min-w-0 truncate" title={projection.why}>
            {projection.why}
          </span>
        )}
        <span className="ml-auto flex shrink-0 items-baseline gap-3">
          {projection.progress?.text && <span>{projection.progress.text}</span>}
          {beat && <span data-testid="pipeline-heartbeat">{beat}</span>}
        </span>
      </div>
      {/* O1 = B (owner, 2026-10-12) — on the phone the owner's Try
          permission is stated here: the one-line header meta clips it. The
          desktop keeps it in the header. The feed's words only. */}
      {/* O-A = A (owner, 2026-10-12) — the same rule for the drawn workflow
          and the version this run is pinned to. */}
      {compact && projection.workflow?.text && (
        <div
          className="min-w-0 truncate text-2xs text-tertiary"
          data-testid="pipeline-workflow"
          title={projection.workflow.why}
        >
          {projection.workflow.text}
        </div>
      )}
      {compact && projection.permission?.text && (
        <div
          className="min-w-0 truncate text-2xs text-tertiary"
          data-testid="pipeline-permission"
          title={projection.permission.why}
        >
          {projection.permission.text}
        </div>
      )}
    </div>
  );
}
