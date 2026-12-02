import type { ProjectionPart } from "@/types/projection";

/**
 * How far a part's job got, from the feed (MR5): a known total is a
 * determinate bar plus "n of N GB" / "n of N runs"; an unknown total shows
 * only the text (bytes so far and the time). The desktop node and the phone
 * part row render the same figure through this one component.
 */
export function PartProgress({
  progress,
  testId,
  className,
}: {
  progress: NonNullable<ProjectionPart["progress"]>;
  testId: string;
  className?: string;
}) {
  const total = progress.total ?? 0;
  const pct = total > 0 ? Math.min(100, Math.round((progress.done / total) * 100)) : 0;
  return (
    <div className={className} data-testid={testId}>
      {total > 0 && (
        <div className="h-1 overflow-hidden rounded bg-border">
          <div className="h-1 rounded bg-info" style={{ width: `${pct}%` }} />
        </div>
      )}
      <div className="mt-0.5 text-3xs text-fg-muted">{progress.text}</div>
    </div>
  );
}
