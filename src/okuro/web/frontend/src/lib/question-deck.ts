import type { DecisionGateInfo } from "@/lib/api";
import type { SnapshotBlocker, SnapshotSubtask, TaskSnapshot } from "@/types/api";
import type { ProjectionQuestion } from "@/types/projection";
import { currentGate } from "@/lib/gates";
import { gateAnchor, stepAnchor } from "@/lib/process";

/**
 * THE QUESTION DECK'S ONE COLLECTOR (owner decision 90083d8f, 2026-10-04).
 *
 * Everything the task page can put to the owner, as ONE ordered list — the
 * deck shows it one card at a time. Before this, each source rendered its
 * own surface (floating blocker card, approval banner, a gate panel that
 * once listed every gate) and they stacked on top of each other.
 *
 * Sources, and why each is a separate question:
 *   gate      the gate the run is waiting on (`/gates` current — F1: a
 *             future gate is not answerable, so it is only counted)
 *   approval  every part parked in `waiting_approval` (parallel parts can
 *             each wait; `/approve` takes a subtask id)
 *   blocked   every step parked in `blocked_review` (each has its own
 *             `/phases/{id}/override-blocked-review`)
 *   blocker   the engine's one `awaiting` record when no source above
 *             already carries it (capability gap, panel confirmation,
 *             timeout cap, discussion, a stranded run)
 *   owner     every OPEN question a part's AI put to the owner (feed
 *             `owner_question`, owner decision A) — after the ones the run
 *             waits on: it never stalls the run, and stays after it ended
 *
 * Pure: snapshot + gates in, questions out — every deck state is a test.
 */

export type QuestionKind =
  | "decision_gate"
  | "subtask_approval"
  | "blocked_review"
  | "capability_gap"
  | "panel_confirmation"
  | "timeout_cap"
  | "discussion_proceed"
  | "owner_question"
  | "other";

export type QuestionSource =
  | { type: "gate"; gate: DecisionGateInfo }
  | { type: "approval"; subtask: SnapshotSubtask }
  | { type: "blocker"; blocker: SnapshotBlocker }
  | { type: "owner"; question: ProjectionQuestion };

export interface Question {
  key: string;
  kind: QuestionKind;
  /** "decision gate", "approval", … — the indicator's last word. */
  kindLabel: string;
  /** The step it belongs to; null for a run-level question. */
  step: number | null;
  since: string;
  source: QuestionSource;
  /** Where "Show in process" lands. */
  processAnchor: string;
}

export interface Deck {
  questions: Question[];
  /** Pending gates the run has not reached — not answerable yet (F1). */
  later: number;
}

export const KIND_LABEL: Record<QuestionKind, string> = {
  decision_gate: "decision gate",
  subtask_approval: "approval",
  blocked_review: "blocked review",
  capability_gap: "missing roles",
  panel_confirmation: "panel",
  timeout_cap: "time limit",
  discussion_proceed: "discussion",
  owner_question: "asked by the AI",
  other: "question",
};

/** Within one step: the run-level blocker first, then gate, review, approvals. */
const KIND_ORDER: Record<QuestionKind, number> = {
  capability_gap: 0,
  panel_confirmation: 0,
  discussion_proceed: 0,
  timeout_cap: 1,
  other: 1,
  decision_gate: 2,
  blocked_review: 3,
  subtask_approval: 4,
  owner_question: 5,
};

function kindOf(raw: string): QuestionKind {
  return raw in KIND_LABEL ? (raw as QuestionKind) : "other";
}

function blockerStep(b: SnapshotBlocker): number | null {
  const p = b.payload?.phase_id;
  const n = typeof p === "number" ? p : typeof p === "string" ? Number(p) : NaN;
  return Number.isFinite(n) && n > 0 ? n : null;
}

/** A per-step override card for a blocked step the awaiting record does not
 *  carry. Same shape BlockerCard renders, aimed at the step's own endpoint. */
export function blockedStepBlocker(
  taskId: string,
  phase: TaskSnapshot["phases"][number],
): SnapshotBlocker {
  const capped = (phase.subtasks ?? [])
    .filter((s) => s.status === "done" && (s.retries ?? 0) > 0)
    .map((s) => s.id);
  return {
    kind: "blocked_review",
    label: "Review blocked",
    color_class: "warning",
    summary: `Step ${phase.id} (${phase.name}): the reviewer stopped this step after its last retry. Retry the flagged work, or override and continue.`,
    endpoint: `/api/tasks/${taskId}/phases/${phase.id}/override-blocked-review`,
    method: "POST",
    payload: { phase_id: phase.id, capped_subtasks: capped },
    since: "",
  };
}

export function collectQuestions(
  taskId: string,
  snapshot: TaskSnapshot | null | undefined,
  gates: DecisionGateInfo[] | undefined,
): Deck {
  const out: Question[] = [];
  const phases = snapshot?.phases ?? [];
  const blocker = snapshot?.blocker ?? null;

  // 1 — the gate the run waits on; the rest only counted.
  const gate = currentGate(gates);
  const later = (gates ?? []).filter(
    (g) => g.status === "pending" && g.gate_id !== gate?.gate_id,
  ).length;
  if (gate) {
    out.push({
      // Go-live per Recipe: one card per Recipe — the gate stays open while
      // the next Recipe is asked, and an answered card must not hide it.
      key: gate.recipe_question
        ? `gate:${gate.gate_id}:${gate.recipe_question.id}`
        : `gate:${gate.gate_id}`,
      kind: "decision_gate",
      kindLabel: KIND_LABEL.decision_gate,
      step: gate.phase_id,
      since: blocker?.kind === "decision_gate" ? blocker.since : "",
      source: { type: "gate", gate },
      processAnchor: gateAnchor(gate.gate_id),
    });
  }

  // 2 — every part waiting on an approval.
  const approvals = phases.flatMap((p) =>
    (p.subtasks ?? [])
      .filter((s) => s.status === "waiting_approval")
      .map((s) => ({ p, s })),
  );
  for (const { p, s } of approvals) {
    out.push({
      key: `approval:${s.id}`,
      kind: "subtask_approval",
      kindLabel: KIND_LABEL.subtask_approval,
      step: p.id,
      since: s.started_at ?? "",
      source: { type: "approval", subtask: s },
      processAnchor: stepAnchor(p.id),
    });
  }

  // 3 — every step parked in blocked_review. The awaiting record (when it
  // is about one of them) is the richer card, so it takes that step's slot.
  const awaitingBlockedStep =
    blocker?.kind === "blocked_review" ? blockerStep(blocker) : null;
  for (const p of phases) {
    if (p.state !== "blocked_review") continue;
    const b =
      awaitingBlockedStep === p.id && blocker ? blocker : blockedStepBlocker(taskId, p);
    out.push({
      key: `blocked:${p.id}`,
      kind: "blocked_review",
      kindLabel:
        b.payload?.verdict === "NEEDS_USER" || b.payload?.cause === "decision"
          ? "your call (reviewer)"
          : KIND_LABEL.blocked_review,
      step: p.id,
      since: b.since,
      source: { type: "blocker", blocker: b },
      processAnchor: stepAnchor(p.id),
    });
  }

  // 4 — the awaiting record itself, unless a source above already carries it.
  if (blocker) {
    const kind = kindOf(blocker.kind);
    const carried =
      (kind === "decision_gate" && gate) ||
      (kind === "subtask_approval" && approvals.length > 0) ||
      (kind === "blocked_review" &&
        awaitingBlockedStep !== null &&
        phases.some((p) => p.id === awaitingBlockedStep && p.state === "blocked_review"));
    if (!carried) {
      const step = blockerStep(blocker);
      out.push({
        key: `blocker:${blocker.kind}:${step ?? 0}`,
        kind,
        kindLabel: KIND_LABEL[kind],
        step,
        since: blocker.since,
        source: { type: "blocker", blocker },
        processAnchor: step ? stepAnchor(step) : "",
      });
    }
  }

  // 5 — questions a part's AI put to you (owner-only, never stall the run).
  const asked: Question[] = [];
  for (const fq of snapshot?.projection?.questions ?? []) {
    if (fq.kind !== "owner_question" || fq.status !== "open") continue;
    asked.push({
      key: `owner:${fq.id}`,
      kind: "owner_question",
      kindLabel: KIND_LABEL.owner_question,
      step: fq.step_id ?? null,
      since: fq.since ?? "",
      source: { type: "owner", question: fq },
      processAnchor: fq.step_id ? stepAnchor(fq.step_id) : "",
    });
  }

  out.sort(
    (a, b) =>
      (a.step ?? 0) - (b.step ?? 0) ||
      KIND_ORDER[a.kind] - KIND_ORDER[b.kind] ||
      a.key.localeCompare(b.key),
  );
  // What the run waits on first; the AI's questions to you after them.
  return { questions: [...out, ...asked], later };
}

/**
 * Where the deck stands after the list changed. The card on screen keeps
 * its place while it is still open; once it is answered (gone from the
 * list) the deck shows the question that now holds its position — the
 * NEXT open one — or the last when it was the last.
 */
export function nextIndex(
  prevKeys: string[],
  prevIndex: number,
  nextKeys: string[],
): number {
  if (nextKeys.length === 0) return 0;
  const current = prevKeys[prevIndex];
  const still = current ? nextKeys.indexOf(current) : -1;
  if (still >= 0) return still;
  // The answered card is gone: the first later question still open.
  for (let i = prevIndex + 1; i < prevKeys.length; i++) {
    const j = nextKeys.indexOf(prevKeys[i]!);
    if (j >= 0) return j;
  }
  return Math.min(prevIndex, nextKeys.length - 1);
}

/** A plan card's "Your answer is asked below." — the deck opens at that
 *  question (a feed question id / gate id). The card is never a second
 *  answer surface; it only points at the deck. */
export const SHOW_QUESTION_EVENT = "okuro:show-question";

export function showQuestion(id: string): void {
  window.dispatchEvent(new CustomEvent(SHOW_QUESTION_EVENT, { detail: { id } }));
}
