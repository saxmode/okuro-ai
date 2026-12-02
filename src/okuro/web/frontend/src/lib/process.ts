import type { DecisionGateInfo, GateRecipe } from "@/lib/api";
import type { ArtifactInfo, ColorClass, SnapshotJob, SnapshotPhase, TaskSnapshot } from "@/types/api";
import { asColorClass } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";

/**
 * THE PROCESS VIEW'S ONE DERIVATION (owner decision db6aae01, 2026-10-04).
 *
 * The task page reads as a vertical timeline: every step in run order, and
 * every decision gate INLINE, directly above the step it gates — because
 * that is where the engine stops (a gate on phase N is asked before any
 * part of phase N runs). Answered gates stay at their place in the line,
 * the open one carries its evidence, future ones are greyed.
 *
 * Pure on purpose: the snapshot and the gate list go in, an ordered list
 * of entries comes out, so every state the owner reviews is a unit test.
 */

export type StepState =
  | "done"
  | "running"
  | "waiting"
  | "pending"
  | "failed"
  | "skipped";

export type GateState = "answered" | "open" | "future" | "skipped";

export interface ProcessStep {
  kind: "step";
  key: string;
  phase: SnapshotPhase;
  state: StepState;
  /** "Round 1" for "Round 1 — recipe"; "" when the name has no group. */
  group: string;
  /** The name without its group prefix ("recipe"). */
  title: string;
  /** Deliverables the step's parts wrote. */
  artifacts: ArtifactInfo[];
}

export interface ProcessGate {
  kind: "gate";
  key: string;
  gate: DecisionGateInfo;
  state: GateState;
  /** The step this gate is asked before. */
  beforeStep: number;
}

export type ProcessEntry = ProcessStep | ProcessGate;

export interface ProcessFocus {
  /** What the owner should look at first. */
  kind: "question" | "running" | "finished" | "stopped" | "failed" | "idle";
  /** DOM anchor of the entry that carries it. */
  anchor: string;
  label: string;
  detail: string;
}

export interface ProcessModel {
  entries: ProcessEntry[];
  focus: ProcessFocus;
  counts: { steps: number; done: number; decided: number; toCome: number };
}

const GROUP_SEP = " — ";

export function splitGroup(name: string): { group: string; title: string } {
  const i = name.indexOf(GROUP_SEP);
  if (i <= 0) return { group: "", title: name };
  return { group: name.slice(0, i), title: name.slice(i + GROUP_SEP.length) };
}

export function stepState(phase: SnapshotPhase): StepState {
  const subs = phase.subtasks ?? [];
  if (subs.length > 0 && subs.every((s) => s.status === "skipped")) {
    return "skipped";
  }
  switch (phase.state || phase.status) {
    case "done":
    case "completed":
      return "done";
    case "running":
    case "executing":
      return "running";
    case "blocked_review":
    case "awaiting_decision":
      return "waiting";
    case "failed":
      return "failed";
    default:
      return "pending";
  }
}

export function gateState(gate: DecisionGateInfo): GateState {
  if (gate.status === "resolved") return "answered";
  if (gate.status === "skipped") return "skipped";
  // B3 — a question (or answer) about replaced work is closed, never "future".
  // Its own words ("no longer needed / valid") ride in selected_rationale; the
  // dedicated rendering is UI work (B7).
  if (gate.status === "retired" || gate.status === "void") return "skipped";
  return gate.current ? "open" : "future";
}

/** okuro.jobs states in which a job waits for its turn: the machine is busy
 *  (GPU), the quiet window holds it, or a retry is due later. */
const JOB_TURN_STATES = new Set(["queued", "requeued", "waiting_gpu"]);

type PartLike = { status: string; job?: SnapshotJob | null };

/** A part doing work RIGHT NOW: an agent running, or the job behind a job
 *  step running. The ONE predicate every view animates on — a job step is
 *  not second-class (waiting_job used to read as idle). */
export function partIsLive(part: PartLike): boolean {
  if (part.status === "running") return true;
  return part.status === "waiting_job" && !JOB_TURN_STATES.has(part.job?.state ?? "");
}

/** The status an EDGE into a part carries. "running" (the one value the
 *  connection layer animates) whenever the part is live by `partIsLive` —
 *  so a job step's waiting_job edge moves exactly when its node pulses.
 *  Nodes and edges read ONE predicate; never compare raw status for "live". */
export function edgeStatus(part: PartLike): string {
  return partIsLive(part) ? "running" : part.status;
}

/** The colour ROLE of an edge into a part: in flight (accent) whenever the
 *  part is live by `partIsLive`, else the part's own BE `color_class` — so the
 *  edge always matches the node it enters. */
export function partRole(part: PartLike & { color_class?: string }): ColorClass {
  if (partIsLive(part)) return "accent";
  return part.color_class ? asColorClass(part.color_class) : roleOf(part.status);
}

/** A collapsed step's edge role: in flight when any part is live, else the
 *  step's own BE `color_class`. */
export function phaseRole(phase: {
  status: string;
  color_class?: string;
  subtasks: PartLike[];
}): ColorClass {
  if (phase.subtasks.some(partIsLive)) return "accent";
  return phase.color_class ? asColorClass(phase.color_class) : roleOf(phase.status);
}

/** A collapsed step's anchor: live when any of its parts is. */
export function phaseEdgeStatus(phase: { status: string; subtasks: PartLike[] }): string {
  return phase.subtasks.some(partIsLive) ? "running" : phase.status;
}

/** A job step whose job waits for its turn — waiting on the MACHINE. */
export function partWaitsOnMachine(part: PartLike): boolean {
  return part.status === "waiting_job" && JOB_TURN_STATES.has(part.job?.state ?? "");
}

/** Documents a step shows: the user's. Agent / process rows (a job step's
 *  wrapper, AC evidence) stay in the Documents panel's Internal tab. */
export function isUserDocument(a: ArtifactInfo): boolean {
  return (a.audience ?? "user") === "user";
}

export const stepAnchor = (phaseId: number) => `process-step-${phaseId}`;
export const gateAnchor = (gateId: string) => `process-gate-${gateId}`;

/** "stop", "skip_rounds_until:10" → what choosing it does, in words. */
export function effectLabel(effect: string | undefined): string {
  if (!effect) return "";
  if (effect === "stop") return "ends the run";
  // Re-plan primitive — the plan-change question's two answers.
  if (effect === "replan") return "changes the plan";
  if (effect === "replan_revert") return "keeps the current plan";
  const m = /^skip_rounds_until:(\d+)$/.exec(effect);
  if (m) return `jumps to step ${m[1]}`;
  return "";
}

/** "depth/moge v1–v3" — the Recipe version(s) a gate judges, in words. */
export function recipeLabel(recipe: GateRecipe | null | undefined): string {
  const vs = recipe?.variants ?? [];
  if (vs.length === 0) return "";
  const ids = Array.from(new Set(vs.map((v) => v.recipe_id)));
  if (ids.length > 1) return vs.map((v) => `${v.recipe_id} v${v.version}`).join(", ");
  const nums = vs.map((v) => v.version).sort((a, b) => a - b);
  const first = nums[0]!;
  const last = nums[nums.length - 1]!;
  const run = nums.every((n, i) => n === first + i);
  const versions =
    nums.length === 1 ? `v${first}` : run ? `v${first}–v${last}` : nums.map((n) => `v${n}`).join(", ");
  return `${ids[0]} ${versions}`;
}

/** Who locked a gate, in the owner's words. */
export function answeredBy(gate: DecisionGateInfo): string {
  if (gate.resolved_by === "policy") return "run policy";
  if (gate.resolved_by === "autopilot") return "autopilot";
  if (gate.resolved_via === "skip") return "you (skip)";
  return "you";
}

export function buildProcess(
  snapshot: TaskSnapshot | null | undefined,
  gates: DecisionGateInfo[] | undefined,
  artifacts: ArtifactInfo[] = [],
): ProcessModel {
  const phases = snapshot?.phases ?? [];
  const byPhase = new Map<number, DecisionGateInfo>();
  for (const g of gates ?? []) byPhase.set(g.phase_id, g);

  const entries: ProcessEntry[] = [];
  for (const phase of phases) {
    const gate = byPhase.get(phase.id);
    if (gate) {
      entries.push({
        kind: "gate",
        key: gateAnchor(gate.gate_id),
        gate,
        state: gateState(gate),
        beforeStep: phase.id,
      });
    }
    const ids = new Set((phase.subtasks ?? []).map((s) => s.id));
    const { group, title } = splitGroup(phase.name);
    entries.push({
      kind: "step",
      key: stepAnchor(phase.id),
      phase,
      state: stepState(phase),
      group,
      title,
      artifacts: artifacts.filter(
        (a) => a.subtask_id != null && ids.has(a.subtask_id) && isUserDocument(a),
      ),
    });
  }

  const steps = entries.filter((e): e is ProcessStep => e.kind === "step");
  const gateEntries = entries.filter((e): e is ProcessGate => e.kind === "gate");
  const counts = {
    steps: steps.length,
    done: steps.filter((s) => s.state === "done").length,
    decided: gateEntries.filter((g) => g.state === "answered").length,
    toCome: gateEntries.filter((g) => g.state === "future").length,
  };

  return { entries, focus: focusOf(snapshot, entries), counts };
}

function focusOf(
  snapshot: TaskSnapshot | null | undefined,
  entries: ProcessEntry[],
): ProcessFocus {
  const open = entries.find(
    (e): e is ProcessGate => e.kind === "gate" && e.state === "open",
  );
  if (open) {
    return {
      kind: "question",
      anchor: open.key,
      label: "Waiting on you",
      detail: `before step ${open.beforeStep} · ${open.gate.phase_name}`,
    };
  }
  const steps = entries.filter((e): e is ProcessStep => e.kind === "step");
  const running = steps.find((s) => s.state === "running" || s.state === "waiting");
  if (running) {
    // Who is being waited on: okuro (an agent or a job runs), or the
    // machine (every unfinished part is a job waiting for its turn). Never
    // "you" — an open question is the branch above.
    const open = (running.phase.subtasks ?? []).filter(
      (p) => !["done", "skipped", "superseded"].includes(p.status),
    );
    const machine = open.length > 0 && open.every(partWaitsOnMachine);
    return {
      kind: "running",
      anchor: running.key,
      label: machine ? "Waiting for its turn" : "okuro is working",
      detail: `step ${running.phase.id} · ${running.phase.name}`,
    };
  }
  const lifecycle = snapshot?.lifecycle.state ?? "";
  const failed = steps.find((s) => s.state === "failed");
  if (failed || lifecycle === "failed") {
    const at = failed ?? steps[steps.length - 1];
    return {
      kind: "failed",
      anchor: at?.key ?? "",
      label: snapshot?.lifecycle.label ?? "Failed",
      detail: at ? `step ${at.phase.id} · ${at.phase.name}` : "",
    };
  }
  const last = steps[steps.length - 1];
  if (lifecycle === "done" || lifecycle === "completed") {
    return {
      kind: "finished",
      anchor: "process-outcome",
      label: snapshot?.lifecycle.label ?? "Done",
      detail: `${steps.length} steps`,
    };
  }
  if (lifecycle === "halted" || lifecycle === "cancelled" || lifecycle === "stopped") {
    return {
      kind: "stopped",
      anchor: last?.key ?? "",
      label: snapshot?.lifecycle.label ?? "Stopped",
      detail: "",
    };
  }
  const next = steps.find((s) => s.state === "pending");
  return {
    kind: "idle",
    anchor: next?.key ?? last?.key ?? "",
    label: snapshot?.lifecycle.label ?? "",
    detail: next ? `next: step ${next.phase.id} · ${next.phase.name}` : "",
  };
}
