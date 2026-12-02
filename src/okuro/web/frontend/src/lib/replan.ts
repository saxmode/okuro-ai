/**
 * Re-plan primitive — the owner's words for a plan change. Pure helpers over
 * the server-built `ReplanView` (snapshot `replans`); no status derivation.
 */
import type { ReplanView } from "@/types/api";

/** Gate ids the re-plan review poses (server: REPLAN_GATE_PREFIX). */
export const REPLAN_GATE_PREFIX = "gate-replan-";

export function isReplanGate(gateId: string | undefined | null): boolean {
  return !!gateId && gateId.startsWith(REPLAN_GATE_PREFIX);
}

/** The view a re-plan gate asks about, if any. */
export function replanForGate(
  replans: ReplanView[] | undefined,
  gateId: string | undefined | null,
): ReplanView | undefined {
  if (!gateId) return undefined;
  return (replans ?? []).find((r) => r.gate_id === gateId);
}

/** Who raised it, in words: "step 1.1" or "the review after step 3". */
export function replanWho(view: ReplanView): string {
  const m = /^engine:phase-(\d+)$/.exec(view.source);
  if (m) return `the review after step ${m[1]}`;
  // B5 — the offer of a newer version of the drawn workflow.
  const w = /^workflow:v(\d+)$/.exec(view.source);
  if (w) return `your workflow's version ${w[1]}`;
  return view.from_subtask ? `step ${view.from_subtask}` : "a step";
}

/** Does the view carry a plan diff to show (applied or staged)? */
export function hasDiff(view: ReplanView): boolean {
  return view.removed.length + view.added.length > 0
    || view.gates.added.length + view.gates.removed.length + view.gates.kept.length > 0;
}

