import type { DecisionGateInfo } from "@/lib/api";

/**
 * The one gate an owner may answer now. F1 (2026-10-04): the panel used to
 * list EVERY pending gate, each with a Skip, and run 1 of MoGe onboarding
 * skipped the consent gate from a list of future questions. The backend
 * marks the gate the run is waiting on (`current`) and refuses the others;
 * a backend that predates the field gets the first pending gate, which is
 * the engine's own pick.
 */
export function currentGate(
  gates: DecisionGateInfo[] | undefined,
): DecisionGateInfo | undefined {
  const pending = (gates ?? []).filter((g) => g.status === "pending");
  if (pending.some((g) => g.current !== undefined)) {
    return pending.find((g) => g.current);
  }
  return pending[0];
}

/** What the Skip button says, so it never reads as a harmless "later". */
export function skipLabel(gate: DecisionGateInfo): string {
  return gate.skip_effect === "stop"
    ? "Skip = stop the run"
    : "Skip = run without deciding";
}
