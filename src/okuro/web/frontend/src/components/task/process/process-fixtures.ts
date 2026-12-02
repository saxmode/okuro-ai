import type { DecisionGateInfo } from "@/lib/api";
import type { SnapshotPhase, SnapshotSubtask, TaskSnapshot } from "@/types/api";

/** Test fixtures — the MoGe onboarding shape (task-20261004-115307). */
export function gate(over: Partial<DecisionGateInfo>): DecisionGateInfo {
  return {
    gate_id: "g",
    phase_id: 1,
    phase_name: "p",
    status: "pending",
    prompt: "Question?",
    options: [],
    selected_option_id: "",
    selected_rationale: "",
    resolved_at: "",
    subject_artifact_id: "",
    subject_sha256: "",
    subject_title: "",
    basis_moved: false,
    ...over,
  };
}

function part(id: number, name: string, subStatus: string): SnapshotSubtask {
  return {
        id: `${id}.1`,
        role: "job",
        description: `part of ${name}`,
        status: subStatus,
        color_class: "neutral",
        label: subStatus,
        duration: 0,
        error: "",
        started_at: "",
        retries: 0,
        model: "",
        risk: "",
        artifacts: [],
        artifact: "",
        blocked_by_gate: false,
        blocking_gate_phase: 0,
        job: null,
      };
}

export function phase(id: number, name: string, state: string, subStatus = "pending"): SnapshotPhase {
  return {
    id,
    name,
    status: state,
    state,
    color_class: "neutral",
    label: state,
    progress: { running: 0, done: 0, failed: 0, pending: 1, total: 1 },
    subtasks: [part(id, name, subStatus)],
    decision_gate: null,
  };
}

export function snapshot(phases: SnapshotPhase[], lifecycle = "waiting_user"): TaskSnapshot {
  return {
    task_id: "task-1",
    title: "",
    description: "Onboard MoGe",
    mode: "auto-execute",
    intelligence: "",
    project_path: "",
    created_at: "2026-10-04T09:53:07",
    current_phase: 2,
    progress_percent: 8,
    phases_total: phases.length,
    lifecycle: { state: lifecycle, label: lifecycle, color_class: "warning", progress_percent: 8, current_phase: 2 },
    blocker: null,
    phases,
    parallel_phases: [],
    interventions: [],
    warnings: [],
    continuation_suggestions: [],
    last_updated: "",
  };
}

export const consent = gate({
  gate_id: "gate-consent",
  phase_id: 2,
  phase_name: "Pull",
  prompt: "Download and install MoGe?",
  current: true,
  skip_effect: "stop",
  skip_option_id: "stop",
  subject_artifact_id: "4b639402",
  subject_title: "Onboarding research — Comfy-Org/MoGe",
  subject_summary: "MIT, no gate, one 2.50 GB file, no node packs.",
  options: [
    { id: "go", label: "go — download and test it", description: "Pull the files.", pros: "Real test in Made.", cons: "Uses disk.", risk: "MED", recommended: false, effect: "" },
    { id: "stop", label: "stop — download nothing", description: "End the run here.", pros: "", cons: "", risk: "LOW", recommended: false, effect: "stop" },
  ],
});

export const round1 = gate({
  gate_id: "gate-round-1",
  phase_id: 6,
  phase_name: "Round 2 — recipe",
  prompt: "Round 1 of 3: keep this Recipe, fix it, or stop?",
  current: false,
  options: [
    { id: "keep-1", label: "keep variant 1", description: "", pros: "", cons: "", risk: "", recommended: false, effect: "skip_rounds_until:10" },
    { id: "stop", label: "stop", description: "", pros: "", cons: "", risk: "", recommended: false, effect: "stop" },
  ],
});

export const mogePhases = (): SnapshotPhase[] => [
  phase(1, "Research", "done", "done"),
  phase(2, "Pull", "pending"),
  phase(5, "Round 1 — test", "pending"),
  phase(6, "Round 2 — recipe", "pending"),
];
