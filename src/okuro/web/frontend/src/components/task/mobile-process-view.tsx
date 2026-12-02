import { useState } from "react";
import { TONE_DOT, asColorClass } from "@/lib/color-class";
import { ChevronDown, ChevronRight, ArrowLeft } from "lucide-react";
import type {
  TaskSnapshot,
  PhaseSummary,
  SubtaskSummary,
  ActivityEvent,
  ArtifactInfo,
} from "@/types/api";
import { Segmented } from "@/components/ui/segmented";
import { Sheet, SheetContent, SheetTitle } from "@/components/ui/sheet";
import { AgentPanel } from "./agent-panel";
import { ActivityFeed } from "./activity-feed";
import { ArtifactsViewer } from "./artifacts-viewer";
import { useTaskReview } from "@/hooks/use-review";
import { cn } from "@/lib/utils";
import { hiddenSteps, indexProjection, partNamesOf, toneRole } from "@/lib/projection";
import { PipelineStatusLine } from "./pipeline-status-line";
import { PartProgress } from "./part-progress";

/**
 * MobileProcessView — phone information architecture for the task pipeline.
 *
 * Replaces the desktop two-column split (which forces a cramped %-width
 * column + 3 nested scroll areas onto a phone). Hybrid pattern:
 *   - Phases render as accordion sections (2-level: phase → subtasks).
 *   - Tapping a subtask drills into a full-screen detail sheet with
 *     segmented sub-tabs (Transcript / Activity / Files) — one focus per
 *     screen, a single scroll, a back button.
 * Desktop never mounts this; it stays behind the task-detail mobile branch.
 */

// color_class role → dot fill, via the one renderer.
const dot = (cc?: string) => TONE_DOT[asColorClass(cc)];

// Phases that should start expanded — the ones that need attention now.
const OPEN_BY_DEFAULT = new Set(["running", "executing", "blocked_review"]);

type DetailTab = "transcript" | "activity" | "files";

interface MobileProcessViewProps {
  snapshot: TaskSnapshot | null | undefined;
  activity: ActivityEvent[];
  taskId: string;
  artifacts: ArtifactInfo[];
}

export function MobileProcessView({
  snapshot,
  activity,
  taskId,
  artifacts,
}: MobileProcessViewProps) {
  const phases: PhaseSummary[] = (snapshot?.phases as PhaseSummary[] | undefined) ?? [];
  // B6 feed — the phone Pipeline speaks the same words as the desktop one
  // (MR10 / V08); without it, the old labels below stay as they were.
  const feed = indexProjection(snapshot?.projection);
  // The plan as it stands, as on the desktop flow (owner 2026-10-12,
  // fb55aa4a): no plan-change node, replaced steps gone.
  const hidden = hiddenSteps(feed);
  const { data: reviewData } = useTaskReview(taskId);

  const [open, setOpen] = useState<Set<number>>(
    () =>
      new Set(
        phases
          .filter((p) => {
            const k = feed.steps.get(p.id)?.state.key;
            return k ? ["working", "machine", "machine_queued", "needs_you", "failed"].includes(k) : OPEN_BY_DEFAULT.has(p.state ?? "");
          })
          .map((p) => p.id),
      ),
  );
  const [detail, setDetail] = useState<SubtaskSummary | null>(null);
  const [tab, setTab] = useState<DetailTab>("transcript");

  function togglePhase(id: number) {
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function openDetail(sub: SubtaskSummary) {
    setDetail(sub);
    setTab("transcript");
  }

  if (phases.length === 0) {
    return (
      <p className="p-6 text-center text-sm text-tertiary">
        No steps yet — the orchestrator is still planning.
      </p>
    );
  }

  return (
    <div className="space-y-2 p-3">
      <PipelineStatusLine projection={snapshot?.projection} compact />
      {phases.filter((p) => !hidden.has(p.id)).map((phase) => {
        const isOpen = open.has(phase.id);
        const subs = phase.subtasks ?? [];
        const done = subs.filter((s) => s.status === "done").length;
        const fstep = feed.steps.get(phase.id);
        const stepTitle = fstep ? `${fstep.label}: ${fstep.name}` : phase.name;
        return (
          <div key={phase.id} className="space-y-2">
            <section
              className="overflow-hidden rounded-lg border border-border bg-surface"
            >
              <button
                type="button"
                onClick={() => togglePhase(phase.id)}
                aria-expanded={isOpen}
                // A closed step is named by its parts' ids (pipeline-view.tsx).
                data-okuro-ids={!isOpen ? subs.map((s) => s.id).join(" ") || undefined : undefined}
                // Named like the desktop step divider (pipeline-view.tsx): what
                // the button does and which step — a screen reader hears it,
                // and okuro reads the steps by it (shell/chat/parts.ts).
                aria-label={`${isOpen ? "Collapse" : "Expand"} ${stepTitle}`}
                aria-describedby={`phone-step-state-${phase.id}`}
                className="flex w-full items-center gap-3 px-3 py-3 text-left transition-colors hover:bg-surface-elevated"
              >
                <span className={cn("h-2.5 w-2.5 shrink-0 rounded-full", fstep ? TONE_DOT[toneRole(fstep.state.tone)] : dot(phase.color_class))} />
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium text-fg">
                    {stepTitle}
                  </div>
                  <div id={`phone-step-state-${phase.id}`} className="truncate text-2xs case-label tracking-wider text-tertiary" data-testid={`phone-step-${phase.id}`}>
                    {fstep
                      ? `${fstep.state.word}${subs.length > 1 ? ` · ${fstep.parts.filter((pt) => pt.state.key === "done").length} of ${subs.length} done` : ""}`
                      : `${phase.label ?? phase.status} · ${done}/${subs.length}`}
                  </div>
                </div>
                {isOpen ? (
                  <ChevronDown className="h-4 w-4 shrink-0 text-tertiary" />
                ) : (
                  <ChevronRight className="h-4 w-4 shrink-0 text-tertiary" />
                )}
              </button>

              {isOpen && (
                <ul className="border-t border-border">
                  {subs.length === 0 ? (
                    <li className="px-3 py-3 text-2xs text-tertiary">No parts.</li>
                  ) : (
                    subs.map((s) => {
                      const v = feed.parts.get(s.id);
                      const asked = feed.openByPart.get(s.id);
                      return (
                      <li key={s.id} className="border-b border-border last:border-b-0" data-okuro-ids={s.id}>
                        <button
                          type="button"
                          onClick={() => openDetail(s)}
                          data-part-state={v?.state.key}
                          data-testid={`phone-part-${s.id}`}
                          className="flex w-full items-center gap-3 px-3 py-2.5 text-left transition-colors hover:bg-surface-elevated"
                        >
                          <span className={cn("h-2 w-2 shrink-0 rounded-full", v ? TONE_DOT[toneRole(v.state.tone)] : dot(s.color_class))} />
                          <div className="min-w-0 flex-1">
                            {v ? (
                              <>
                                <div className="flex min-w-0 items-baseline gap-2">
                                  <span className="max-w-[65%] shrink-0 truncate text-xs font-medium text-fg">{v.worker.role.name}</span>
                                  <span className="min-w-0 truncate text-2xs text-tertiary">
                                    {v.worker.kind === "ai" ? v.worker.model.display : v.worker.text}
                                  </span>
                                </div>
                                <div className="truncate text-2xs text-tertiary">
                                  {v.state.word}
                                  {v.review ? ` · ${v.review.text}` : ""}
                                  {v.why ? ` · ${v.why}` : ""}
                                </div>
                                {v.progress && (
                                  <PartProgress progress={v.progress} testId="part-progress" className="mt-1" />
                                )}
                                {asked && (
                                  <div className="mt-0.5 text-2xs font-bold text-warning">Question for you</div>
                                )}
                              </>
                            ) : (
                              <>
                                <div className="flex items-baseline gap-2">
                                  <span className="text-2xs font-mono text-tertiary">{s.id}</span>
                                  <span className="truncate text-xs font-medium text-fg">{s.role}</span>
                                </div>
                                <div className="truncate text-2xs text-tertiary">{s.label}</div>
                              </>
                            )}
                          </div>
                          <ChevronRight className="h-4 w-4 shrink-0 text-tertiary" />
                        </button>
                      </li>
                      );
                    })
                  )}
                </ul>
              )}
            </section>
          </div>
        );
      })}

      {/* Drill-in detail — full-screen, segmented sub-tabs, back button. */}
      <Sheet open={!!detail} onOpenChange={(o) => !o && setDetail(null)}>
        <SheetContent side="right" className="w-full max-w-full p-0" showCloseButton={false}>
          <SheetTitle className="sr-only">
            {detail ? (feed.parts.get(detail.id)?.worker.role.name ?? `${detail.id} ${detail.role}`) : "Part detail"}
          </SheetTitle>
          <div className="flex items-center gap-2 border-b border-border px-3 py-2.5">
            <button
              type="button"
              onClick={() => setDetail(null)}
              aria-label="Back to process"
              className="flex h-8 w-8 items-center justify-center rounded text-tertiary transition-colors hover:bg-surface-elevated hover:text-fg"
            >
              <ArrowLeft className="h-4 w-4" />
            </button>
            <div className="min-w-0 flex-1">
              {detail && feed.parts.get(detail.id) ? (
                <div className="flex items-baseline gap-2">
                  <span className="truncate text-sm font-medium text-fg">
                    {feed.parts.get(detail.id)!.worker.role.name}
                  </span>
                  <span className="shrink-0 text-2xs text-tertiary">{feed.parts.get(detail.id)!.state.word}</span>
                </div>
              ) : (
                <div className="flex items-baseline gap-2">
                  <span className="text-2xs font-mono text-tertiary">{detail?.id}</span>
                  <span className="truncate text-sm font-medium text-fg">{detail?.role}</span>
                </div>
              )}
            </div>
          </div>
          <div className="px-3 py-2">
            <Segmented<DetailTab>
              ariaLabel="Part detail view"
              value={tab}
              onChange={setTab}
              options={[
                { label: "Transcript", value: "transcript" },
                { label: "Activity", value: "activity" },
                { label: "Files", value: "files" },
              ]}
            />
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto">
            {detail && tab === "transcript" && <AgentPanel subtask={detail} />}
            {detail && tab === "activity" && (
              <ActivityFeed
                events={activity}
                selectedSubtaskId={detail.id}
                reviewVerdicts={reviewData?.verdicts}
                partNames={partNamesOf(snapshot?.projection)}
              />
            )}
            {detail && tab === "files" && (
              <ArtifactsViewer
                taskId={taskId}
                artifacts={artifacts}
                selectedSubtaskId={detail.id}
                onClearSubtaskFilter={() => {}}
              />
            )}
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}
