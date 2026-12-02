import type { ReplanView } from "@/types/api";

/** Test fixture — the Orbit shape: research found the base model missing. */
export function replanView(over: Partial<ReplanView> = {}): ReplanView {
  return {
    id: "int-1",
    source: "step:1.1",
    from_subtask: "1.1",
    phase_id: 1,
    kind: "findings",
    status: "applied",
    reason: "the LoRA only runs on a base model that is not installed",
    finding: "base model ~40 GB, not on this machine",
    findings: ["base model ~40 GB, not on this machine"],
    instruction: "pull the base too and embed in Film",
    note: "",
    owner_choice: "",
    gate_id: "",
    gate_phase_id: null,
    diff_artifact_id: "art-1",
    new_phases: [4],
    removed: [
      { id: "2.1", description: "pull the LoRA" },
      { id: "3.1", description: "make a new Module" },
    ],
    added: [{ id: "4.1", phase_id: 4, description: "pull the base and the LoRA" }],
    gates: { kept: ["gate-live"], added: ["gate-consent-base"], removed: ["gate-round-1"] },
    ts: "2026-10-05T10:00:00",
    ...over,
  };
}
