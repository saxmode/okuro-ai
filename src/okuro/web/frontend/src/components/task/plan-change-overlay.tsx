import type { DecisionGateInfo } from "@/lib/api";
import { gateState } from "@/lib/process";
import type { ReplanView } from "@/types/api";
import type { Projection, ProjectionPlanChange, ProjectionQuestion, ProjectionStep } from "@/types/projection";
import { Dialog, DialogContent, DialogDescription, DialogTitle } from "@/components/ui/dialog";
import { OpenGate } from "@/components/task/process/process-gate";
import { PlanChangeBody } from "./plan-change-card";

/** The feed's PROPOSED plan change a question asks about (a re-plan, or the
 *  offer of a workflow version with a fix); none once it is answered. */
export function proposedChangeFor(
  projection: Projection | null | undefined,
  questionId: string | undefined | null,
): ProjectionPlanChange | undefined {
  if (!questionId) return undefined;
  return (projection?.plan_changes ?? []).find(
    (c) => c.question_id === questionId && c.state?.key === "proposed",
  );
}

// "Opens on its own, once per question per page session" (fb55aa4a): the
// browser's page session. Storage can be refused (private mode); the
// fallback then lasts as long as the page.
const shownHere = new Set<string>();
const shownKey = (taskId: string, questionId: string) => `okuro:plan-change-shown:${taskId}:${questionId}`;

export function planChangeShown(taskId: string, questionId: string): boolean {
  const k = shownKey(taskId, questionId);
  try {
    return window.sessionStorage.getItem(k) != null;
  } catch {
    return shownHere.has(k);
  }
}

export function markPlanChangeShown(taskId: string, questionId: string): void {
  const k = shownKey(taskId, questionId);
  try {
    window.sessionStorage.setItem(k, "1");
  } catch {
    shownHere.add(k);
  }
}

/**
 * THE PLAN-CHANGE OVERLAY (owner 2026-10-12, fb55aa4a): a proposed plan
 * change shown as the old plan beside the new one (Q1 = A; the phone stacks
 * old above new), with the question's own answers (no Skip, D3 = B). A
 * dialog: focus stays inside, Esc and the close button leave it. The answer
 * goes through the same gate resolve as the deck card.
 */
export function PlanChangeOverlay({
  open,
  onOpenChange,
  taskId,
  entry,
  gate,
  feed,
  replan,
  steps,
  stacked,
  onAnswered,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  taskId: string;
  entry: ProjectionPlanChange;
  gate: DecisionGateInfo;
  feed?: ProjectionQuestion;
  replan?: ReplanView;
  steps: Map<number, ProjectionStep>;
  stacked: boolean;
  onAnswered: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className="sm:max-w-5xl"
        data-testid="plan-change-overlay"
        // Focus the dialog itself: the first focusable inside is a plan
        // step, and a ring on it reads as "this step is chosen".
        onOpenAutoFocus={(e) => {
          e.preventDefault();
          (e.target as HTMLElement | null)?.focus?.();
        }}
      >
        <DialogTitle className="sr-only">Plan change: the old plan and the new plan</DialogTitle>
        <DialogDescription className="sr-only">{feed?.subject || gate.prompt}</DialogDescription>
        <div className="min-w-0 pr-6">
          <PlanChangeBody entry={entry} steps={steps} stacked={stacked} />
        </div>
        <OpenGate
          entry={{
            kind: "gate",
            key: `overlay-gate-${gate.gate_id}`,
            gate,
            state: gateState(gate),
            beforeStep: gate.phase_id,
          }}
          taskId={taskId}
          onResolved={onAnswered}
          replan={replan}
          feed={feed}
        />
      </DialogContent>
    </Dialog>
  );
}
