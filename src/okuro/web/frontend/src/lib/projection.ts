// Read side of the B6 shared status feed (snapshot.projection). The Pipeline
// renders what the server worded — this file only INDEXES the feed and maps
// its tone onto the colour roles; it never derives a state or a word.

import type { ColorClass } from "@/types/api";
import type {
  Projection,
  ProjectionMotion,
  ProjectionPart,
  ProjectionQuestion,
  ProjectionStep,
  ProjectionTone,
} from "@/types/projection";

/** Feed tone → colour role. "attention" is the feed's word for "waiting on
 *  you", which the colour roles call warning (owner ruling 2026-10-05). */
export function toneRole(tone: ProjectionTone | undefined): ColorClass {
  if (tone === "attention") return "warning";
  if (!tone) return "neutral";
  return tone;
}

/** Motion the server allows right now — already dropped to "none" when no
 *  event arrived for 2 min (MR1, MR9). */
export function isMoving(motion: ProjectionMotion | undefined): boolean {
  return !!motion && motion !== "none";
}

/** okuro is at work on a part ("okuro at work": a download, a test batch).
 *  Its job's progress moves in the job's own file, not through an event, so
 *  the page re-reads the feed while one is (use-tasks LIVE_JOB_POLL_MS). */
export function okuroAtWork(p: Projection | undefined | null): boolean {
  return !!p?.steps?.some((s) => s.parts.some((pt) => pt.state.key === "machine"));
}

export interface ProjectionIndex {
  parts: Map<string, ProjectionPart>;
  steps: Map<number, ProjectionStep>;
  /** Open questions about a part (the node marker). */
  openByPart: Map<string, ProjectionQuestion>;
  /** Open or later questions about a step (the step-divider marker). */
  byStep: Map<number, ProjectionQuestion>;
  /** The question the deck shows first (what okuro needs). */
  current: ProjectionQuestion | null;
}

const EMPTY: ProjectionIndex = {
  parts: new Map(),
  steps: new Map(),
  openByPart: new Map(),
  byStep: new Map(),
  current: null,
};

export function indexProjection(p: Projection | undefined | null): ProjectionIndex {
  if (!p?.steps) return EMPTY;
  const parts = new Map<string, ProjectionPart>();
  const steps = new Map<number, ProjectionStep>();
  for (const s of p.steps) {
    steps.set(s.step_id, s);
    for (const pt of s.parts) parts.set(pt.part_id, pt);
  }
  const openByPart = new Map<string, ProjectionQuestion>();
  const byStep = new Map<number, ProjectionQuestion>();
  for (const q of p.questions ?? []) {
    if (q.status === "open") {
      for (const pid of q.part_ids ?? (q.part_id ? [q.part_id] : [])) openByPart.set(pid, q);
    }
    if (q.step_id != null && (q.status === "open" || q.status === "will_ask")) {
      const prev = byStep.get(q.step_id);
      if (!prev || (prev.status !== "open" && q.status === "open")) byStep.set(q.step_id, q);
    }
  }
  const needId = p.needs?.question_id;
  const current =
    (p.questions ?? []).find((q) => q.id === needId) ??
    (p.questions ?? []).find((q) => q.status === "open") ??
    null;
  return { parts, steps, openByPart, byStep, current };
}

/** The heartbeat line under the status: "No news for 3 min — still
 *  running" while live work went quiet, else "Last update 4 min ago". Both
 *  worded by the feed. */
export function heartbeatText(p: Projection | undefined | null): string {
  const hb = p?.heartbeat;
  if (!hb) return "";
  return (hb.no_news && hb.text) || hb.since_text || "";
}

export interface HeaderFacts {
  word: string;
  role: ColorClass;
  progressText: string;
  barPercent: number;
  /** B5 — "From workflow {name}, version {r}" ("" when the LLM planned it). */
  workflowText: string;
  workflowWhy: string;
  /** The owner's Try permission: "You allowed downloads up to N GB" ("" when
   *  the run has none) and what it covers, both the feed's words. */
  permissionText: string;
  permissionWhy: string;
}

/** The task header from the feed: the owner word and its colour role, the
 *  ONE progress figure (RQ7), and the bar as covered steps — finished plus
 *  skipped by an answer, of the counted ones (replaced never count). Null
 *  without the feed: the page keeps its old header. */
export function headerFacts(p: Projection | undefined | null): HeaderFacts | null {
  if (!p?.state) return null;
  const pr = p.progress;
  return {
    word: p.state.word,
    role: toneRole(p.state.tone),
    progressText: pr?.text ?? "",
    barPercent: pr && pr.total > 0 ? Math.round(((pr.finished + pr.skipped) / pr.total) * 100) : 0,
    workflowText: p.workflow?.text ?? "",
    workflowWhy: p.workflow?.why ?? "",
    permissionText: p.permission?.text ?? "",
    permissionWhy: p.permission?.why ?? "",
  };
}

/** Owner names of the parts, from the feed: the role name ("Prism depth
 *  writer"); when two parts share a role, a short slice of each part's own
 *  title is added so they stay apart. Never a part number or a role id. */
export function partNamesOf(p: Projection | undefined | null): Record<string, string> {
  const parts = (p?.steps ?? []).flatMap((s) => s.parts);
  const count = new Map<string, number>();
  for (const pt of parts) count.set(pt.worker.role.name, (count.get(pt.worker.role.name) ?? 0) + 1);
  const out: Record<string, string> = {};
  for (const pt of parts) {
    const role = pt.worker.role.name;
    const t = (pt.title || "").trim();
    const short = t.length > 26 ? `${t.slice(0, 26).trimEnd()}…` : t;
    out[pt.part_id] = (count.get(role) ?? 0) > 1 && short ? `${role} — ${short}` : role;
  }
  return out;
}

/** The intelligence control in owner words (owner 2026-10-11: say what it
 *  does). CODE-READ: "max" arms the decision questions (run_options
 *  .gates_for), upgrades every part to the strongest model tier and the
 *  quality check to its strongest model; otherwise only questions that need
 *  the owner (and drawn workflow questions) are asked. */
export function intelligenceLabel(intelligence: string | null | undefined): string {
  return intelligence === "max" ? "Asks you · strongest models" : "Asks only when needed";
}

/** The steps the flow does not draw (owner 2026-10-12, fb55aa4a): a plan
 *  change is not a node — neither its plan-change step (kind plan_change)
 *  nor a card for a plan_changes entry — and the flow shows the plan as it
 *  stands, so a step a change replaced is gone. The feed decides both; the
 *  lines run as if those steps were never there. */
export function hiddenSteps(ix: ProjectionIndex): Set<number> {
  const out = new Set<number>();
  for (const s of ix.steps.values()) {
    if (s.kind === "plan_change" || s.state.key === "replaced") out.add(s.step_id);
  }
  return out;
}
