import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { ChevronDown, ChevronUp, ExternalLink, FileText } from "lucide-react";
import { taskApi, type ReviewAidView } from "@/lib/api";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { ReviewAid } from "./review-aid";

/**
 * A document read IN PLACE. The process view never opens a modal: the owner
 * ruled that an overlay hides the process it is about (db6aae01). The full
 * text unfolds under the line that names it, in a bounded box, so the step
 * and the question stay on screen around it.
 */
export function InlineReader({
  taskId,
  artifactId,
  label,
  defaultOpen = false,
}: {
  taskId: string;
  artifactId: string;
  label: string;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  const body = useQuery({
    queryKey: ["processArtifact", taskId, artifactId],
    queryFn: () => taskApi.getArtifact(taskId, artifactId),
    enabled: open,
    staleTime: 60_000,
  });
  return (
    <div>
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="inline-flex items-start gap-1.5 text-left text-xs text-accent hover:underline"
      >
        <FileText className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
        {label}
        {open ? <ChevronUp className="mt-0.5 h-3.5 w-3.5 shrink-0" /> : <ChevronDown className="mt-0.5 h-3.5 w-3.5 shrink-0" />}
      </button>
      {open && (
        <div
          className="mt-2 max-h-96 overflow-y-auto rounded border border-border-subtle bg-surface-subtle p-3"
          data-testid="inline-reader"
        >
          {body.isLoading && <p className="text-xs text-tertiary">Loading…</p>}
          {body.isError && (
            <p className="text-xs text-error">Could not load this document.</p>
          )}
          {body.data && <MarkdownContent>{body.data}</MarkdownContent>}
        </div>
      )}
    </div>
  );
}

/**
 * WHAT THE DECISION RESTS ON, said before the options. Title, the summary,
 * whether the text changed since the question was asked, and the full text
 * one click away — inline.
 */
export function GateEvidence({
  taskId,
  artifactId,
  title,
  summary,
  basisMoved,
  recipe,
  reviewAid,
}: {
  taskId: string;
  artifactId: string;
  title: string;
  summary?: string;
  basisMoved: boolean;
  /** "depth/comfy-org-moge v2" — a review gate judges a Recipe version. */
  recipe?: string;
  /** A review gate's automatic review aid — shown in place of the summary. */
  reviewAid?: ReviewAidView | null;
}) {
  return (
    <div className="mt-3 rounded border border-border bg-surface p-3" data-testid="gate-evidence">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <span className="text-3xs case-label tracking-wider text-tertiary">Evidence</span>
        <span className="text-xs font-medium text-fg">{title || "untitled document"}</span>
        <span
          className={`text-3xs case-label tracking-wider ${basisMoved ? "text-warning" : "text-success"}`}
        >
          {basisMoved ? "changed since asked" : "unchanged since asked"}
        </span>
      </div>
      {reviewAid ? (
        <ReviewAid aid={reviewAid} />
      ) : (
        summary && <p className="mt-1.5 text-xs leading-relaxed text-fg-muted">{summary}</p>
      )}
      <div className="mt-2 space-y-1.5">
        {recipe && (
          <Link
            to="/deliver/produce?view=made"
            className="inline-flex items-center gap-1.5 text-xs text-accent hover:underline"
          >
            <ExternalLink className="h-3.5 w-3.5" aria-hidden />
            See {recipe} in Made
          </Link>
        )}
        <InlineReader taskId={taskId} artifactId={artifactId} label="Read the full report" />
      </div>
    </div>
  );
}
