/**
 * Okuro API response types.
 * Source of truth: okuro/orchestrator/api/models.py + api/main.py
 */

import type { Projection } from "./projection";

// -- Status Enums --

export type TaskStatus =
  | "pending"
  | "planning"
  | "active"
  | "done"
  // Ran to the end of what was reachable, but a subtask failed permanently or
  // was stranded behind one. Distinct from "done" so a hollow run is visible.
  | "completed_partial"
  | "failed"
  | "halted"
  | "blocked"
  | "deliberating"
  | "awaiting_decision"
  | "waiting_user"
  // F3 — a projection, not a persisted status: halt_reason "cancelled".
  // Closed — no action starts it again.
  | "cancelled"
  // B4 — the owner ended the run by an answer (a rejected plan, a stop).
  // Never "done"; Continue may add work to it.
  | "stopped";

export type AwaitingKind =
  | "panel_confirmation"
  | "capability_gap"
  | "discussion_proceed"
  | "decision_gate"
  | "blocked_review";

export interface AwaitingState {
  kind: AwaitingKind;
  message: string;
  endpoint: string;
  method: string;
  payload: Record<string, unknown>;
  since: string;
}

/**
 * Structured plain-language gate copy produced by the backend
 * (okuro.orchestrator.gate_messages.humanize_gate). Lives under
 * `payload.presentation`. `headline`/`explanation`/`action` are always
 * jargon-free; `technical_details` holds raw diagnostics rendered behind a
 * "Show details" disclosure. Optional — older payloads only have `message`.
 */
export interface GatePresentation {
  headline: string;
  explanation: string;
  action: string;
  options?: string[];
  /** ROCK-SOLID v5 P2.1 — which entry in `options` is the safe default. */
  recommended?: string;
  technical_details?: string;
}

export type SubtaskStatus =
  | "pending"
  | "running"
  | "done"
  | "failed"
  | "skipped"
  | "waiting_approval"
  | "approved";

export type RiskLevel = "LOW" | "MED" | "HIGH";
export type Complexity = "fast" | "standard" | "strategic";
export type TaskMode = "auto-execute" | "deliberate";

// -- Core Data --

export interface SubtaskSummary {
  id: string;
  role: string;
  description: string;
  risk: string;
  complexity: string;
  status: SubtaskStatus;
  duration: number;
  error: string;
  artifact?: string;
  artifacts?: string[];
  cli_used?: string;
  model_used?: string;
  planned_model?: string;
  model_override?: string;
  started_at?: string;
  dependencies?: string[];
  retries?: number;
  // Snapshot-supplied — present when consumed from /snapshot endpoint.
  color_class?: ColorClass;
  label?: string;
  blocked_by_gate?: boolean;
  blocking_gate_phase?: number;
  review_in_progress?: boolean;
  // Per-subtask review summary (BE-derived). Lets the tile show
  // "reviewed Nx · PASS" without opening the activity feed. All
  // zero/empty when the subtask saw no review activity.
  review_attempt?: number;
  review_max_attempts?: number;
  review_verdict?: "PASS" | "CONDITIONAL" | "FAIL" | "";
}

export interface PhaseSummary {
  id: number;
  name: string;
  status: string;
  subtasks: SubtaskSummary[];
  // Snapshot-supplied — present when consumed from /snapshot endpoint.
  state?: string;
  color_class?: ColorClass;
  label?: string;
  review_in_progress?: boolean;
}

// -- Canonical snapshot — single source of truth for the FE. -----------
// Step 1+2 of the canonical-state migration. The six color_class ROLES
// are FE-fixed; every status carries its role + label decided by the BE
// so the FE has zero derivation in component code. lib/color-class.ts is
// the only renderer; the kit decides what each role looks like.

export type ColorClass = "neutral" | "accent" | "info" | "warning" | "error" | "success";

export interface SnapshotLifecycle {
  state: string;
  label: string;
  color_class: ColorClass;
  progress_percent: number;
  current_phase: number;
  /** Why this task was halted, in the halter's own words (task.yaml
   *  `halt_reason`). Empty for every non-halted task. Optional so an older
   *  snapshot still typechecks. */
  halt_reason?: string;
}

export interface SnapshotBlocker {
  kind: string;
  label: string;
  color_class: ColorClass;
  summary: string;
  endpoint: string;
  method: string;
  payload: Record<string, unknown>;
  since: string;
  /** BE-derived: this gate has been open >48h and looks forgotten rather
   *  than under consideration (P2.2). Informational — nothing is broken, and
   *  the recurring tasks that cannot afford to wait never park at all.
   *  Optional so an older snapshot still typechecks. */
  stale?: boolean;
}

export interface SnapshotSubtask {
  id: string;
  role: string;
  description: string;
  status: string;
  color_class: ColorClass;
  label: string;
  duration: number;
  error: string;
  started_at: string;
  retries: number;
  model: string;
  risk: string;
  artifacts: string[];
  artifact: string;
  blocked_by_gate: boolean;
  blocking_gate_phase: number;
  /** O5 — served by state_reader.py `_job_view` for a job step; null for an
   *  agent subtask. Absent on older backends. */
  job?: SnapshotJob | null;
}

export interface SnapshotJob {
  id: string;
  kind: string;
  state: string;
  since: string;
  reason: string;
  not_before: string;
  exit_code?: number | null;
  result_path: string;
  waiting: boolean;
  /** How far the job got — served for kinds that record it (test_batch:
   *  runs and variants; pull: bytes, total null when unknown); null =
   *  state + elapsed only. */
  progress?: {
    done: number;
    failed?: number;
    total: number | null;
    unit: string;
    variants_done?: number;
    variants_total?: number;
    label?: string;
  } | null;
}

export interface SnapshotPhase {
  id: number;
  name: string;
  status: string;
  state: string;
  color_class: ColorClass;
  label: string;
  progress: {
    running: number;
    done: number;
    failed: number;
    pending: number;
    total: number;
  };
  subtasks: SnapshotSubtask[];
  decision_gate: {
    id: string;
    status: string;
    prompt: string;
    /**
     * S2 — the artifact this decision is made against, its hash when the
     * gate was posed, and whether resolving would be refused right now.
     * `basis_moved` is computed server-side for PENDING gates only; a
     * resolved gate's basis is history and always reports false.
     */
    subject_artifact_id: string;
    subject_sha256: string;
    subject_title: string;
    basis_moved: boolean;
  } | null;
}

export interface TaskSnapshot {
  task_id: string;
  title: string;
  description: string;
  mode: string;
  intelligence: string;
  project_path: string;
  created_at: string;
  current_phase: number;
  progress_percent: number;
  phases_total: number;
  lifecycle: SnapshotLifecycle;
  blocker: SnapshotBlocker | null;
  // Engine liveness as a first-class fact (Phase 1). "idle" = no engine
  // expected (parked/terminal); "live" = engine actively owns the task;
  // "recovering" = engine gone but within the reconciler respawn window;
  // "wedged" = should be running but isn't (the wedged-looks-alive class).
  engine_state?: "live" | "recovering" | "wedged" | "idle";
  phases: SnapshotPhase[];
  parallel_phases: number[];
  interventions: unknown[];
  warnings: string[];
  continuation_suggestions: unknown[];
  last_updated: string;
  // ORDERING cursor (last_updated epoch-ms). Orders GENERATIONS of persisted
  // state and kills the poll-regresses-a-fresher-push flicker. NOT a content
  // cursor — read-time fields (engine_state, blocker.stale) move without it.
  // Optional for back-compat with snapshots from before the field existed.
  seq?: number;
  // Digest of the whole snapshot (P3.5). Breaks a same-seq tie so a
  // re-derived read-time field still applies. Absent on older backends.
  content_hash?: string;
  /** P4.6 — set only when the engine that owns this task is running an older
   *  commit than the API. Null in the normal case, so nothing renders. */
  engine_staleness?: {
    engine_sha: string;
    api_sha: string;
    color_class: ColorClass;
    label: string;
  } | null;
  /** F3 — a cancelled task is never revived. When it came from an onboarding
   *  request, this names the fresh start: a NEW request from the same data
   *  (POST endpoint). Null for every other task; absent on older backends. */
  start_again?: SnapshotStartAgain | null;
  /** Re-plan primitive — absent on older backends. */
  replans?: ReplanView[];
  replan_reviews?: ReplanReview[];
  /** true = a valid re-plan is applied on its own; false = you approve it. */
  auto_replan?: boolean;
  invariants?: TaskInvariant[];
  /** B6 shared status feed — the words every task surface renders. Absent
   *  on older backends and on an unreadable task's minimal shape. */
  projection?: Projection;
}

export interface SnapshotStartAgain {
  kind: "onboarding_request";
  request_id: string;
  label: string;
  endpoint: string;
  method: "POST";
}

// -- Task shapes --

export interface TaskSummary {
  id: string;
  title: string;
  description: string;
  status: TaskStatus;
  created_at: string;
  current_phase: number;
  phases_total: number;
  subtasks_done: number;
  subtasks_total: number;
  task_type?: string;
  recurring_def_id?: string;
  intelligence?: string;
  /** "" | "per_artifact" | "closeout" — per-task review trigger. */
  review_trigger?: string;
  mode?: TaskMode;
  /** Step 6 — BE-supplied lifecycle metadata. FE list views render
   *  badge color + label without ever switching on raw status strings. */
  color_class?: ColorClass;
  label?: string;
  /** The run's state as the reader names it (`state_reader`): one word for
   *  a person ("Needs you", "Partly done") and its tone. Newer than
   *  color_class/label; the run list groups on it (2026-11-21). */
  state_key?: string;
  state_word?: string;
  state_tone?: "attention" | "success" | "warning" | "error" | "neutral" | "info" | "accent";
}

export interface TaskDetail {
  id: string;
  title?: string;
  description: string;
  status: TaskStatus;
  created_at: string;
  current_phase: number;
  phases: PhaseSummary[];
  progress_percent: number;
  intelligence?: string;
  /** "" | "per_artifact" | "closeout" — per-task review trigger. */
  review_trigger?: string;
  /**
   * Filesystem path to the project this task realizes work in. The
   * preview "See result" feature scans this dir to auto-detect a
   * runnable webapp. Empty string when unknown.
   */
  project_path?: string;
}

export interface ContinuationSuggestion {
  id: string;
  suggestion_text: string;
  category: "followup" | "research" | "build" | "validate" | "business";
  effort: "small" | "medium" | "large";
  source_role?: string;
  timestamp?: string;
  dismissed?: boolean;
}

/**
 * User prompt that shaped this task — the original task description
 * (`kind: "initial"`) plus every Continue/Retry instruction (`kind:
 * "continuation"`). Rendered as inline cards in the pipeline view,
 * anchored to the phase they produced. Persisted server-side the
 * moment the API receives them so they survive planner crashes.
 */
export interface Intervention {
  id: string;
  ts: string;
  /** `replan` = a re-plan SIGNAL from a step or the phase review; the
   *  owner's view of it is `TaskSnapshot.replans` (see ReplanView). */
  kind: "initial" | "continuation" | "replan";
  text: string;
  before_phase_id: number;
  /**
   * Distinguishes free-text user prompts from agent-suggested
   * continuations the user merely clicked-to-accept. The flow chart
   * surfaces only `initial` and `user_typed` so the cards reflect
   * the user's voice, not the orchestrator's suggestion stream.
   */
  source: "initial" | "user_typed" | "suggestion_accepted" | "unknown";
  /** kind "replan" only — the raw signal record. */
  replan?: Record<string, unknown>;
}

/** Re-plan primitive — the owner's view of ONE signal (snapshot `replans`).
 *  Built server-side (replan.signal_view); the FE only renders it. */
export interface ReplanView {
  id: string;
  /** "step:<subtask id>" or "engine:phase-<id>" */
  source: string;
  from_subtask: string;
  phase_id: number | null;
  /** findings = the step finished and questions the rest;
   *  blocked = the step could not do its work here. */
  kind: "findings" | "blocked" | string;
  status: "pending" | "applied" | "declined" | "refused" | "needs_owner" | "failed" | string;
  reason: string;
  /** What the finding changes for the plan, in the signal's own words ("" when
   *  it only repeats the reason; absent on older backends). */
  consequence?: string;
  /** The quoted finding the change rests on ("" when none). */
  finding: string;
  findings: string[];
  instruction: string;
  note: string;
  owner_choice: string;
  gate_id: string;
  gate_phase_id: number | null;
  diff_artifact_id: string;
  new_phases: number[];
  removed: { id: string; description: string }[];
  added: { id: string; phase_id: number | null; description: string }[];
  gates: { kept: string[]; added: string[]; removed: string[] };
  ts: string;
}

/** One phase-boundary review (snapshot `replan_reviews`). */
export interface ReplanReview {
  phase_id: number;
  phase_name: string;
  verdict?: "no" | "replan" | "skipped" | "forced" | string;
  reason?: string;
  finding?: string;
  source_ref?: string;
  note?: string;
  at?: string;
}

/** An owner invariant in force on the task (system default or the task's own). */
export interface TaskInvariant {
  name: string;
  what: string;
  source: "system" | "task" | string;
}

export interface TaskState {
  task_id: string;
  title?: string;
  description: string;
  status: TaskStatus;
  current_phase: number;
  progress_percent: number;
  phases: PhaseSummary[];
  recent_logs: LogEntry[];
  artifacts: ArtifactInfo[];
  created_at: string;
  last_updated: string;
  intelligence?: string;
  /** "" | "per_artifact" | "closeout" — per-task review trigger. */
  review_trigger?: string;
  project_path?: string;
  /** Resolved project slug (projects.id) for project_path; "" if unresolved. */
  project?: string;
  continuation_suggestion?: string;
  continuation_suggestions?: ContinuationSuggestion[];
  interventions?: Intervention[];
  warnings?: string[];
  mode?: TaskMode;
  awaiting?: AwaitingState | null;
  parallel_phases?: number[];
}

// -- Logs & Artifacts --

export interface LogEntry {
  timestamp: string;
  type: string;
  data: Record<string, unknown>;
}

export interface ArtifactInfo {
  name: string;
  path: string;
  size_bytes: number;
  title: string;
  modified_at?: string;
  /**
   * Subtask that produced this artifact, derived from the filename's
   * leading numeric prefix (e.g. "1.1-findings.md" -> "1.1"). Null when
   * the filename has no recognisable prefix.
   */
  subtask_id?: string | null;
  /**
   * Storage layer the artifact lives in:
   *   "brain" — row in the artifacts SQLite table (Stream B reports).
   *             ``id`` is set; fetch via /api/tasks/{id}/artifacts/{id}.
   *   "disk"  — file under tasks/{id}/artifacts/. ``name`` is the filename;
   *             fetch via /api/tasks/{id}/artifacts/{name}.
   * Default "disk" for backward-compat when the API is older than 035.
   */
  source?: "brain" | "disk";
  /** Brain artifact id (UUID) when source === "brain". */
  id?: string | null;
  /** Artifact kind — "report" | "evidence" | "plan" — when source === "brain". */
  kind?: string | null;
  /** MIME type — "text/markdown" for most reports. */
  media_type?: string | null;
  /**
   * Supersede chain (brain artifacts only). A subtask reviewed N times
   * emits N artifacts with the same title; losers land at confidence≈0.1
   * and the active one keeps ~0.8/0.9. ``supersedes`` points an active
   * artifact at the prior-loop id it replaced. The viewer uses these to
   * collapse the list to the active artifact + show a "N versions" badge.
   * null for disk artifacts (no review loop).
   */
  confidence?: number | null;
  supersedes?: string | null;
  /**
   * Who the artifact is for (migration 085ce122a):
   *   "user"    — human deliverable (Stream B); the default panel view.
   *   "process" — QA/reviewer/M-pipeline meta (verdicts, autofix).
   *   "agent"   — agent-to-agent context (compressor decision traces).
   * Absent on older rows / disk artifacts → treated as "user".
   */
  audience?: "user" | "process" | "agent" | null;
  /** Producer identifier (agent/role/user) — brain artifacts only. */
  created_by?: string | null;
  /**
   * Brain artifacts: "partial" — saved in parts, its author is still writing
   * it — or "final". Absent on disk files and on an older API.
   */
  status?: ArtifactStatus | null;
  /** Whether the owner endorsed it (okuro.sense.provenance). */
  authority?: "owner_decision" | "agent_proposal" | "evidence" | "unverified" | null;
  /** His words when endorsed. */
  owner_quote?: string | null;
  /** Whether his words were found in his own messages (migration 291). */
  quote_status?: "unchecked" | "found" | "not_found" | null;
}

/** artifacts.status (migration *_artifact_status.sql). */
export type ArtifactStatus = "partial" | "final";

/**
 * Stream C delivery — an audience-adapted render of an artifact for one
 * recipient on one channel. See migration 036.
 */
export interface DeliveryInfo {
  id: string;
  artifact_id: string;
  person_id?: string | null;
  channel: "markdown" | "marp" | "microsite" | "tts" | "podcast";
  brand_id?: string | null;
  title?: string | null;
  body_path?: string | null;
  media_type?: string | null;
  duration_ms?: number | null;
  cost_usd?: number | null;
  provider?: string | null;
  model?: string | null;
  success: boolean;
  error?: string | null;
  created_by?: string | null;
  created_at?: string | null;
  /** Outline JSON; audience_metadata sits under it. */
  outline?: Record<string, unknown> | null;
}

// -- Activity Feed --

export interface ActivityEvent {
  ts: string;
  type:
    | "tool_use"
    | "thinking"
    | "text"
    | "result"
    | "session_start"
    | "subtask_start"
    | "review_starting"
    | "review_complete"
    // Smart-gate auto-route into deliberation. Global broadcast from
    // main.py broadcast_agent_event("smart_gate_deliberation", ...).
    | "smart_gate_deliberation"
    // Reviewer reset a subtask after a FAIL verdict. Per-task activity row
    // from reviewer/pipeline.py (~L728).
    | "subtask_retry"
    // Retry cap hit — phase flipped to blocked_review. Per-task activity row
    // from engine.py (~L1369). Verdict carried for the FE branch.
    | "verdict"
    // One row per Critic finding, streamed from reviewer/pipeline.py during a
    // review pass (synthetic subtask_id `reviewer:phase{N}:critic`). Carries the
    // finding detail (severity/summary/file/line) so the feed can render WHAT
    // was flagged and WHY — for every verdict, not just blocked_review.
    | "critic_finding"
    | "phase_blocked_by_review_cap"
    // A durable job step's state / progress / log heartbeat, written into
    // the task's .activity.jsonl by okuro.jobs.activity (job_step.py).
    | "job_state"
    // A steady job's progress (a pull's bytes), throttled: at its start,
    // every ~5 % and ~30 s, and at its end (job_step._progress_heartbeat).
    | "job_progress";
  name?: string;
  preview?: string;
  text?: string;
  success?: boolean;
  duration_ms?: number;
  cost_usd?: number;
  // Token accounting from the streaming result envelope. Surfaced
  // by the decomposer activity panel (and any future cost view).
  input_tokens?: number;
  output_tokens?: number;
  cache_read_input_tokens?: number;
  cache_creation_input_tokens?: number;
  tools_count?: number;
  role?: string;
  cmd?: string;
  subtask_id?: string;
  // Reviewer marker fields — present only on review_starting / review_complete
  // rows the engine appends to .activity.jsonl around each M3 gate. They let
  // the FE feed interleave reviewer activity into each subtask's panel
  // without leaning on a separate channel.
  review_kind?: string;
  phase_id?: number;
  // Reviewer terminal verdict. PASS/CONDITIONAL/FAIL are the M3 critic
  // outcomes; NEEDS_USER is emitted when the reviewer escalates a decision
  // to the user (seen on review_complete rows in live data); CAP is the
  // retry-budget-exhausted state surfaced via phase_blocked_by_review_cap.
  verdict?: "PASS" | "CONDITIONAL" | "FAIL" | "NEEDS_USER" | "CAP";
  load_bearing_findings?: number;
  // U3 r2 — the round of a review marker and what it came to for the owner
  // (`message` says it in the feed's words, projection.review_round_text).
  // Absent on rows written before 2026-10-12.
  round?: number;
  max_rounds?: number;
  outcome?: "running" | "passed" | "fixing" | "needs_you" | "accepted" | "not_passed";
  message?: string;
  // smart_gate_deliberation — clarity confidence + the deliberation band
  // [threshold, ceiling) that triggered the auto-route, plus a human reason.
  confidence?: number;
  band?: [number, number];
  reason?: string;
  // subtask_retry — which subtask, attempt counter, and how much prior work
  // was superseded on the reset.
  subtask?: string;
  retries?: number;
  max_retries?: number;
  superseded_artifacts?: number;
  superseded_handovers?: number;
  // phase_blocked_by_review_cap — the subtasks the reviewer capped after the
  // retry budget ran out, and the load-bearing finding count.
  capped_subtasks?: string[];
  critic_findings?: number;
  // critic_finding — one streamed Critic finding. `severity` is "load_bearing"
  // (must-fix) or "cosmetic"; `finding_summary` is the human-readable issue;
  // file/line locate it. Emitted by reviewer/pipeline.py:519.
  severity?: string;
  finding_summary?: string;
  file?: string;
  line?: string | number;
  // result rows from the scorer stage carry the scorer's own verdict and the
  // override reason when the Critic's load-bearing finding forced FAIL.
  scorer_verdict?: string;
  override_reason?: string;
  // job_state — the job behind a job step (kind, okuro.jobs state).
  job_id?: string;
  kind?: string;
  state?: string;
}

// -- Structured review history (GET /api/tasks/{id}/review) --
// The durable verdict record from the task_events store — authoritative,
// unlike the best-effort activity feed. One entry per review pass.

export interface ReviewVerdictFinding {
  file?: string | null;
  line?: string | number | null;
  summary?: string;
}

export interface ReviewVerdictBody {
  phase_id: number;
  verdict: "PASS" | "CONDITIONAL" | "FAIL" | "CAP" | "NEEDS_USER";
  deterministic_failed?: number;
  deterministic_load_bearing?: number;
  critic_finding_count?: number;
  load_bearing_critic_findings?: ReviewVerdictFinding[];
  scorer_rubric?: Record<string, unknown>;
  short_circuited?: boolean;
}

export interface ReviewVerdictEvent {
  id: string;
  seq: number;
  task_id: string;
  subtask_id?: string;
  event_type: string;
  body: ReviewVerdictBody;
  created_at?: string;
}

export interface TaskReviewResponse {
  task_id: string;
  verdicts: ReviewVerdictEvent[];
}

// -- Request bodies --

export interface CreateTaskRequest {
  description: string;
  mode?: TaskMode;
  dry_run?: boolean;
  auto_approve?: boolean;
  preferred_cli?: string;
  intelligence?: string;
  /** "" | "per_artifact" | "closeout" — per-task review trigger. */
  review_trigger?: string;
  required_roles?: string[];
  recurring?: boolean;
  recurring_title?: string;
  recurring_role?: string;
  recurring_schedule?: string;
  /** Set when the task was spawned from a registered todo (Now-page click).
   *  Engine marks the todo done when the task reaches a terminal state. */
  source_todo_id?: string;
  /** Set when the task was spawned from an action-item embedded in a
   *  thought (Now-page Action Items click). Engine marks the parent
   *  thought resolved when the task reaches a terminal state. */
  source_thought_id?: string;
  /** Force past the clarity intake gate. Set when the user chooses to proceed
   *  despite an intake_required response (main.py intake_gate, ~L2384). */
  skip_intake?: boolean;
  /** ROCK-SOLID v5 P5.4 — Stream C recipient (a person_id). When set, each
   *  Stream B artifact a subtask produces is delivered to that person as the
   *  subtask finalizes. Unset means no delivery, which is the default. */
  /** P6.7 — fast-track review profile. An all-LOW-risk step whose
   *  deterministic checks pass clean skips the critic + scorer LLM stages. */
  fast_track?: boolean;
  audience?: string;
  /** markdown | marp | microsite | tts | podcast. Defaults to markdown when
   *  a recipient is set; meaningless without one. */
  delivery_channel?: string;
  /** Brand override for the delivery theme. Meaningless without a recipient. */
  delivery_brand_id?: string;
  /** F2 autopilot — auto-answer EVERY human gate (incl. high-risk approvals +
   *  capability-gap) from the profile instead of parking. Omit to inherit the
   *  global orchestrator.autopilot default. The confidence/abstain fallback is
   *  the only safeguard, so enabling means a fully-unattended run. */
  autopilot?: boolean;
}

export interface ContinueTaskRequest {
  description: string;
  dry_run?: boolean;
  auto_approve?: boolean;
  preferred_cli?: string;
  intelligence?: string;
  /** "" | "per_artifact" | "closeout" — per-task review trigger. */
  review_trigger?: string;
}

export interface CreateTaskResponse {
  status: string;
  /** Absent when status === "intake_required" — the gate blocked before a
   *  task was spawned, so there is nothing to navigate to. */
  task_id?: string;
  pid?: number;
  description?: string;
  dry_run?: boolean;
  /** Present only when status === "intake_required". The clarity gate
   *  (main.py intake_gate) returns these instead of spawning a task when
   *  confidence < CONFIDENCE_THRESHOLD. */
  confidence?: number;
  missing?: string[];
  questions?: string[];
  hint?: string;
}

// -- System --

export interface SystemStatus {
  status: string;
  okuro_root: string;
  tasks_count: number;
  active_tasks: number;
  tools_count: number;
  uptime_seconds: number;
}

// -- Roles --

export interface RoleInfo {
  id: string;
  domain: string;
  description: string;
  tier: string;
  model: string;
  maturity: string;
  sessions: number;
  learnings: number;
  // Maintenance fields (added with migration 011 — role self-maintenance loop).
  maintenance_schedule?: string | null;
  last_maintained?: string | null;
  stale?: boolean;
  knowledge_count?: number;
  // Five-segment fit, compact shape (scores + counts, no defect strings).
  // The defects live on GET /api/roles/{id}/fit — see RoleFitDetail.
  fit?: RoleFitSummary | { error: string };
}

/** The five fit segments, in render order. */
export type FitSegment =
  | "structure"
  | "tiers"
  | "size"
  | "knowledge"
  | "hygiene";

/**
 * `null` means the segment had NOTHING to measure — a role with no lean and no
 * micro has no sizing to judge. It is never a pass, renders as N/A, and is
 * left out of every mean.
 */
export type FitScores = Record<FitSegment, number | null>;

/** What puts a knowledge row in the numerator. Today the store can only
 *  answer "the row claims a source_url", hence the honest bucket name. */
export type SourcedDefinition = "url_claimed" | "fetch_verified";

export interface KnowledgeBuckets {
  total: number;
  /** Sourced under the active definition. Under url_claimed this is a CLAIM. */
  claimed: number;
  filler: number;
  /** Not filler, not sourced — the grey band. Never counted as sourced. */
  unverified: number;
  /** Confidence 0: superseded or soft-deleted. Counted, named, never scored. */
  suppressed: number;
  /** The ratio's denominator: active, non-filler rows. */
  scored_rows: number;
  sourced_label: string;
}

export interface RoleFitSummary {
  rubric_version: string;
  sourced_definition: SourcedDefinition;
  scores: FitScores;
  overall: number | null;
  worst: FitSegment | null;
  worst_score: number | null;
  defect_counts: Record<FitSegment, number>;
  knowledge: KnowledgeBuckets;
  /** FULL body length. Reported, never scored — FULL is on-demand only (Q6). */
  references_chars: number;
}

export interface RoleFitDetail {
  role_id: string;
  domain: string;
  rubric_version: string;
  sourced_definition: SourcedDefinition;
  computed_at: string;
  scores: FitScores;
  overall: number | null;
  worst: FitSegment | null;
  worst_score: number | null;
  budgets: Record<string, number>;
  segments: {
    structure: {
      score: number | null;
      per_grade: Record<string, number>;
      missing: Record<string, string[]>;
      advisory: Record<string, string[]>;
      defects: string[];
      notes: string[];
      ok: boolean;
    };
    tiers: {
      score: number;
      present: string[];
      empty: string[];
      defects: string[];
    };
    size: {
      score: number | null;
      per_grade: Record<string, number>;
      chars: Record<string, number>;
      budgets: Record<string, number>;
      references_chars: number;
      full_scored: false;
      defects: string[];
      notes: string[];
    };
    knowledge: KnowledgeBuckets & {
      score: number;
      sourced_definition: SourcedDefinition;
      ratio: number;
      recency_factor: number;
      newest_claimed_at: string | null;
      defects: string[];
    };
    hygiene: {
      score: number;
      /** Reported, NOT scored: roles.tier never reaches model routing. */
      tier_ok: boolean;
      tier_scored: false;
      schedule_ok: boolean;
      legacy_ok: boolean;
      legacy_hits: { grade: string; string: string; count: number }[];
      legacy_hit_total: number;
      legacy_factor: number;
      defects: string[];
      advisory: string[];
    };
  };
}

export interface FleetFitMonth {
  month: string;
  total: number;
  claimed: number;
  filler: number;
  unverified: number;
  suppressed: number;
  /** claimed + unverified — the ratio's denominator, filler excluded. */
  scored_rows: number;
  /** scored_rows + filler: everything the sweep wrote and did not suppress. */
  active_rows: number;
  /** Of the findings written, the share that cited a source. */
  ratio: number;
  /** Of what the sweep wrote, the share that was a finding at all. This is
   *  the one that collapses: 0.97 in April 2026 against 0.22 in July. */
  findings_ratio: number;
  sourced_label: string;
}

export interface FleetFit {
  roles: number;
  rubric_version: string;
  sourced_definition: SourcedDefinition;
  sourced_label: string;
  overall_mean: number | null;
  segments: Record<
    FitSegment,
    {
      mean: number | null;
      min: number | null;
      max: number | null;
      perfect: number;
      zero: number;
      /** How many roles this segment could actually measure. */
      scored: number;
      not_applicable: number;
    }
  >;
  worst_segment_counts: Partial<Record<FitSegment, number>>;
  worst_roles: {
    role_id: string;
    worst: FitSegment | null;
    worst_score: number | null;
    overall: number | null;
    scores: FitScores;
  }[];
  knowledge_by_month: FleetFitMonth[];
  roles_scored: {
    role_id: string;
    domain: string;
    scores: FitScores;
    overall: number | null;
    worst: FitSegment | null;
    worst_score: number | null;
  }[];
}

/**
 * THE STRUCTURE SOURCE REGISTRY.
 *
 * `alarms` is the list amendment A4 names, and each entry is a distinct
 * diagnosis rather than one red light: a 404, a 200 that no longer carries the
 * anchor sentence, a redirect off the registered host, a body that lost half
 * its length, a hash that has not moved past its staleness window.
 *
 * `never_polled` is deliberately its own field and NOT `alarms.length === 0`.
 * A registry nothing has ever fetched would otherwise render nine healthy
 * green rows, which is the exact misreading the field exists to prevent.
 */
export type KnownStructureSourceAlarm =
  | "http_status"
  | "anchor_missing"
  | "cross_host_redirect"
  | "length_collapse"
  | "stale_unchanged"
  | "no_stored_body"
  | "poll_failed"
  | "poll_timeout";

/**
 * The backend owns this vocabulary and adds to it — three of the eight above
 * arrived in one review round. A closed union would make the next addition a
 * compile error here and, worse, an unlabelled blank cell for anyone running
 * an older build against a newer API. So the wire type is widened: the known
 * names get a label and an explanation, and anything else renders as itself.
 */
export type StructureSourceAlarm = KnownStructureSourceAlarm | (string & {});

export interface StructureSource {
  id: string;
  name: string;
  url: string;
  vendor: string | null;
  kind: "spec" | "docs" | "paper" | "changelog";
  check_method: "etag" | "last_modified" | "content_hash";
  anchor_text: string | null;
  stale_after_months: number | null;
  last_status: number | null;
  last_checked_at: string | null;
  enabled: boolean;
  last_run_id: string | null;
  last_observed_at: string | null;
  last_changed: boolean;
  alarms: StructureSourceAlarm[];
  never_polled: boolean;
}

export interface StructureSourceList {
  sources: StructureSource[];
  count: number;
  enabled: number;
  alarmed: string[];
  never_polled: string[];
}

export interface RoleKnowledgeStats {
  role_id: string;
  total_entries: number;
  by_type: Record<string, number>;
  last_updated: string | null;
  maturity: string | null;
  sessions: number;
  learnings: number;
}

export interface RoleMaintenanceMandate {
  role: string;
  domain: string;
  stale: boolean;
  stale_since: string | null;
  schedule: string;
  research_mandate: {
    searches: string[];
    sources_to_check: string[];
    current_knowledge_summary: string;
  };
  instructions: string;
}

export interface RoleMaintenanceBlock {
  stale: boolean;
  stats: RoleKnowledgeStats;
  mandate: RoleMaintenanceMandate | null;
}

export interface RoleDetail extends RoleInfo {
  tools: string[] | null;
  prompt: string | null;
  lean_prompt: string | null;
  micro_prompt: string | null;
  knowledge: string | null;
  last_used: string | null;
  created_at: string | null;
  maintenance?: RoleMaintenanceBlock;
}

export interface RoleKnowledgeEntry {
  id: string;
  role_id: string;
  type: string;
  content: string;
  source_url: string | null;
  session_id: string | null;
  confidence: number | null;
  created_at: string | null;
  last_accessed: string | null;
  supersedes: string | null;
}

export interface RoleMaintenanceSummary {
  role_id: string;
  domain: string;
  stale: boolean;
  schedule: string;
  last_maintained: string | null;
  next_due: string | null;
  mandate_summary: string;
  knowledge_count: number;
}

export interface MaintenanceJob {
  job_id: string;
  role_id?: string;            // single-role jobs
  role_ids?: string[];         // bulk jobs (also populated for single)
  role_count?: number;         // bulk jobs
  status: "running" | "done" | "failed";
  started_at: string;
  finished_at: string | null;
  error: string | null;
  task_id?: string | null;     // spawned orchestrator task_id
  learned?: number;            // rows written during the task window
  orchestrator_phase?: string; // e.g. planning | active
  mandate?: unknown;           // legacy preview shape (not returned by run endpoint anymore)
}

// Shape returned by POST /api/roles/maintenance/run-all-stale
export interface MaintenanceBulkResponse {
  job_id: string;
  role_count: number;
  role_ids: string[];
  task_id: string | null;
  started_at: string;
}

// -- Tools (MCP catalog) --

export interface ToolInfo {
  name: string;
  namespace: string;
  description: string;
  input_schema: Record<string, unknown>;
  roles: string[];
}

export interface ToolCatalog {
  tools: ToolInfo[];
  namespaces: Record<string, string>;
  tool_roles: Record<string, string[]>;
  count: number;
}

// -- Flows (role-team templates) --

export interface RolePlacement {
  role_id: string;
  x: number;
  y: number;
}

export interface OrchestratorPlacement {
  x: number;
  y: number;
}

export interface FlowSummary {
  id: string;
  name: string;
  description: string;
  role_count: number;
  role_ids: string[];
  has_orchestrator?: boolean;
  created_at: string;
  updated_at: string;
}

export interface FlowDetail {
  id: string;
  name: string;
  description: string;
  orchestrator: OrchestratorPlacement;
  roles: RolePlacement[];
  created_at: string;
  updated_at: string;
}

// -- Recurring --

// What a scheduled thing DOES when it fires. Shared across both panels so a
// daemon job and a recurring def are directly comparable.
export type TaskKind = "script" | "llm" | "mixed" | "orchestrator";

// Model tier, in okuro.bridge's vocabulary. The orchestrator's config spells
// the top tier `strategic`; the API normalizes it to `quality` so one word
// means opus in both panels. "" = makes no direct model call.
export type TaskTier = "fast" | "standard" | "quality" | "";

export interface RecurringDef {
  id: string;
  title: string;
  role: string;
  roles: string[];
  schedule: string;
  status: string;
  last_run_at: string;
  next_run_at: string;
  next_run_seconds: number | null;
  run_count: number;
  adaptive: boolean;
  description_template: string;
  kind: TaskKind;
  tier: TaskTier;
}

export interface OutcomeEntry {
  run_id: string;
  outcome: "useful" | "empty" | "failed" | "unknown";
  summary: string;
  completed_at: string;
}

// -- Deliberation --

export type DeliberationStrategy = "parallel" | "sequential" | "debate";

export interface PanelRole {
  role_id: string;
  domain: string;
  description: string;
  why: string;
  similarity?: number;
  /** "matched" when similarity >= threshold; "fallback" otherwise.
   *  When EVERY panel item is "fallback" the engine has written a
   *  capability_gap.json — render the gap card instead of confirming. */
  match_type?: "matched" | "fallback";
}

export interface CapabilityGapPhase0Step {
  id: string;
  role: string;
  description: string;
  risk: string;
  complexity: string;
  artifact_name: string;
  dependencies: string[];
}

export interface CapabilityGap {
  task_id: string;
  kind: "missing_role" | "missing_tool" | "missing_data" | "missing_migration";
  summary: string;
  creator_roles: string[];
  slot_descriptions: string[];
  payload: {
    closest?: Array<{ id: string; domain?: string; similarity: number }>;
    task_description?: string;
  };
  phase0: CapabilityGapPhase0Step[];
  /** "pending_approval" → "accepted" → "phase0_complete" */
  status: "pending_approval" | "accepted" | "phase0_complete";
  created_at: string;
}

export interface PositionSummary {
  node_id: string;
  role: string;
  status: string;
  source: string;
  round: number;
  artifact: string;
  claim: string;
  reasoning?: string;
  risks?: string;
  recommendation?: string;
}

export interface DiscussionState {
  node_id: string;
  status: string;
  round: number;
  positions: PositionSummary[];
  assignments: AssignmentEntry[];
  user_statement: string;
  inherits: string;
}

export interface AssignmentEntry {
  role: string;
  action: "assign" | "acknowledge" | "dismiss";
  leads: string;
  reasoning: string;
}

export interface AuthorityEntry extends AssignmentEntry {
  round: number;
}

export interface GraphNode {
  id: string;
  type: "position" | "discussion" | "execution";
  role: string;
  status: string;
  round: number;
}

export interface GraphEdge {
  from: string;
  to: string;
}

// -- Onboarding --

export interface OnboardingStep {
  key: string;
  label: string;
  done: boolean;
  detail?: string | null;
  locked: boolean;
  skippable: boolean;
  enhanced_by: string[];
  requires_explicit_skip_consent?: boolean;
}

export interface OnboardingState {
  steps: OnboardingStep[];
  completed: boolean;
  completed_at?: string | null;
  current_step?: string | null;
  services_install?: Record<string, string> | null;
  services_install_error?: string | null;
  install_report_path?: string | null;
  install_report_error?: string | null;
}

export interface DetectionResult {
  os: Record<string, unknown>;
  shell: string;
  timezone: string;
  python: Record<string, unknown>;
  gpus: Array<Record<string, unknown>>;
  providers: Record<
    string,
    { installed: boolean; path?: string | null; logged_in?: boolean | null }
  >;
  tools: Record<string, boolean>;
}

/** One MCP consumer's merged install / auth / registration state.
 * Backend: GET /api/onboarding/consumers (ConsumerStatus). */
export interface ConsumerStatus {
  id: string;
  tool_id: string;
  name: string;
  kind: string;
  provider_id: string;
  installed: boolean | null;
  logged_in: boolean | null;
  /** Raw cli_probe state — lets the UI show "ineligible" distinct from "unknown". */
  auth_state: string | null;
  mcp_registered: boolean;
  transport: string | null;
  preferred_transport: string | null;
  transports: string[];
  stale: boolean;
  legacy_found: string[];
  config_exists: boolean;
  config_path: string | null;
  supported: boolean;
  /** Detected but not registered, or registered stale — the "register me" case. */
  actionable: boolean;
}

/** okuro entry found in a file canon does NOT write (shadow / disabled). */
export interface UnmanagedRegistration {
  path: string;
  scope: string;
  server: string;
  transport: string | null;
  note: string;
}

export interface ConsumersResponse {
  consumers: ConsumerStatus[];
  unmanaged: UnmanagedRegistration[];
  transport_expected: string;
  notes: string[];
}

export interface InferenceCli {
  tool_id: string;
  name: string;
  description: string;
  provider_id: string;
  recommended: boolean;
  docs_url?: string | null;
  binary: string;
  installed: boolean;
  path?: string | null;
  authenticated: boolean | null;
  /** On PATH but cannot start (e.g. a stale npm install) — offer Reinstall. */
  broken?: boolean;
  broken_detail?: string | null;
  /** Installed but switched off by okuro (agy until turned on, Google's terms). */
  off?: boolean;
  off_detail?: string | null;
  install_preview: { linux?: string | null; darwin?: string | null };
  authenticate: {
    command?: string;
    instructions?: string;
    non_interactive_alt?: string;
  };
}

export interface CliActionResult {
  status:
    | "spawned"
    | "no_terminal"
    | "unsupported_os"
    | "unknown_tool"
    | "no_auth_command"
    | "no_command_for_os"
    | "missing_prereq";
  terminal?: string;
  command?: string;
  error?: string;
  /** When status="missing_prereq", the missing tool (e.g. "brew", "npm"). */
  prereq?: string;
  /** When status="missing_prereq", a human-readable install hint. */
  message?: string;
  install_command_hint?: string;
  alt_command_hint?: string;
}

export interface CliState {
  tool_id: string;
  installed: boolean;
  path?: string | null;
  authenticated: boolean | null;
  broken?: boolean;
  broken_detail?: string | null;
  off?: boolean;
  off_detail?: string | null;
  error?: string;
}

export interface DesignOption {
  id: string;
  name: string;
  description: string;
  source: string;
}

export interface QuestionnaireItem {
  id: number;
  question: string;
  option_a: string;
  option_b: string;
}

// -- UI Helpers --
//
// C10 \u2014 `STATUS_CONFIG` (TaskStatus \u2192 label + color) was deleted as part
// of the FE consumer-routing migration. The closed 5-token
// `ColorClass` enum supplied on snapshot.lifecycle / TaskSummary /
// phase / subtask is now the only FE-side switch. Adding a BE state no
// longer touches FE code. See docs/audit-2026-05-27/07-c10-fe-design.md.

export const SUBTASK_STATUS_CONFIG: Record<SubtaskStatus, { icon: string }> = {
  pending: { icon: "\u00B7" },
  running: { icon: "\u25B6" },
  done: { icon: "\u2713" },
  failed: { icon: "\u2717" },
  skipped: { icon: "\u2014" },
  waiting_approval: { icon: "\u26A1" },
  approved: { icon: "\u25B6" },
};

// -- Stack registry --

export type StackLifecycle = "trial" | "approved" | "deprecated" | "banned";
export type StackCardinality = "single" | "multi";
export type StackProfileStatus = "active" | "draft" | "archived";
export type StackProposalKind =
  | "new"
  | "promote"
  | "deprecate"
  | "ban"
  | "reinstate";
export type StackProposalOutcome = "pending" | "accepted" | "rejected";

export interface StackLayer {
  id: string;
  name: string;
  description: string;
  category: string;
  cardinality: StackCardinality;
  sort_order: number;
}

export interface StackEntryAlternative {
  id: string;
  name: string | null;
  reason_rejected: string | null;
}

export interface StackEntry {
  id: string;
  layer: string;
  name: string;
  version: string | null;
  status: StackLifecycle;
  rationale: string;
  use_when: string[];
  avoid_when: string[];
  docs_url: string | null;
  owner: string | null;
  replaces: string | null;
  last_reviewed: string | null;
  depends_on: string[];
  alternatives_considered: StackEntryAlternative[];
  created_at: string;
  updated_at: string;
}

export type StackProfileScope =
  | "frontend"
  | "backend"
  | "fullstack"
  | "agent"
  | "other";

export interface StackProfileSummary {
  name: string;
  label: string;
  description: string;
  scope: StackProfileScope;
  status: StackProfileStatus;
  entry_count: number;
  created_at: string;
  updated_at: string;
}

export interface StackProfileEntry {
  id: string;
  layer: string;
  name: string;
  version: string | null;
  status: StackLifecycle;
  role: "primary" | "secondary";
}

export interface StackResolvedEntry {
  id: string;
  name: string;
  version: string | null;
  status: StackLifecycle;
  layer: string;
  layer_name: string;
  role: "primary" | "secondary" | "transitive";
}

export interface StackResolvedProfile {
  name: string;
  label: string;
  description: string;
  status: StackProfileStatus;
  by_category: Record<string, StackResolvedEntry[]>;
  transitive: StackResolvedEntry[];
  projects: string[];
}

export interface StackValidation {
  ok: boolean;
  errors: string[];
  warnings: string[];
  stats: Record<string, number>;
}

export interface StackProposal {
  id: string;
  entry_id: string;
  kind: StackProposalKind;
  proposed_by: string | null;
  rationale: string;
  payload: Record<string, unknown>;
  outcome: StackProposalOutcome;
  decided_by: string | null;
  decided_at: string | null;
  created_at: string;
}

export const STACK_STATUS_CONFIG: Record<
  StackLifecycle,
  { label: string; tone: string }
> = {
  trial:      { label: "TRIAL",      tone: "text-warning" },
  approved:   { label: "APPROVED",   tone: "text-success" },
  deprecated: { label: "DEPRECATED", tone: "text-tertiary" },
  banned:     { label: "BANNED",     tone: "text-error" },
};


// ── Brands + slot kinds ───────────────────────────────────────────────────

export type SlotKindRegistry =
  | "design_profile"
  | "stack_profile"
  | "principle_set";

export interface SlotKind {
  kind: string;
  registry: SlotKindRegistry;
  required: boolean;
  cardinality: "single" | "multi";
  scope_filter: StackProfileScope | null;
  sort_order: number;
  description: string;
  created_at: string;
}

export type BrandStatus = "active" | "draft" | "archived";

/** A single slot assignment — for `single` cardinality slots this is a scalar
 *  ref_id; for `multi` slots it's an array. */
export type BrandSlotAssignment = string | string[];

export interface Brand {
  id: string;
  name: string;
  description: string;
  status: BrandStatus;
  /** Default corner for the sticky logo module on a deck (tl/tr/bl/br). */
  logo_corner?: "tl" | "tr" | "bl" | "br";
  slots: Record<string, BrandSlotAssignment>;
  projects: string[];
  slot_count?: number;
  project_count?: number;
  created_at: string;
  updated_at: string;
}

export interface BrandSummary {
  id: string;
  name: string;
  description: string;
  status: BrandStatus;
  slot_count: number;
  project_count: number;
  created_at: string;
  updated_at: string;
}

/** A resolved slot — either the expanded data, or a {missing: true} marker
 *  if the ref couldn't be resolved. */
export interface ResolvedSlotItem<TData = unknown> {
  ref_id: string;
  data?: TData;
  missing?: boolean;
}

export interface BrandResolved {
  id: string;
  name: string;
  description: string;
  status: BrandStatus;
  /** Keyed by slot_kind. Single-cardinality → ResolvedSlotItem; multi → array. */
  slots: Record<
    string,
    ResolvedSlotItem | ResolvedSlotItem[] | { raw: unknown; unknown_kind: true }
  >;
  projects: string[];
}


// ── Principle sets ────────────────────────────────────────────────────────

export interface Principle {
  id: string;
  title: string;
  description: string;
  source: string;
  priority: number;
  active: boolean;
  examples: string[];
}

export interface PrincipleSetSummary {
  id: string;
  name: string;
  description: string;
  status: BrandStatus;
  member_count: number;
  created_at: string;
  updated_at: string;
}

export interface PrincipleSet {
  id: string;
  name: string;
  description: string;
  status: BrandStatus;
  principles: Principle[];
  created_at: string;
  updated_at: string;
}

// -- Preview (see-result button) --

export type PreviewLifecycle =
  | "idle"
  | "building"
  | "starting"
  | "ready"
  | "failed"
  | "stopped";

export interface PreviewState {
  state: PreviewLifecycle;
  slug: string;
  unit: string | null;
  port: number | null;
  url: string | null;
  started_at: string | null;
  recipe_present: boolean;
  last_error: string | null;
}

// -- Flow feedback (F3) — post-flow rating + forward note --

export type OutcomeClass =
  | "success"
  | "partial"
  | "failed"
  | "off_track"
  | "needs_rework";

export interface FlowFeedbackSubmit {
  usability: number; // 1..5
  outcome_class: OutcomeClass;
  comment?: string | null;
}

export interface FlowFeedback {
  task_id: string;
  usability: number;
  outcome_class: OutcomeClass;
  comment: string | null;
  resolved_at: string | null;
  created_at: string | null;
  updated_at: string | null;
}

// -- Reviews ----------------------------------------------------------------

export type ReviewSeverity = "blocker" | "annoyance" | "idea" | "praise";

export type ReviewTargetType =
  | "task" | "subtask" | "note" | "person" | "project" | "thought"
  | "artifact" | "role" | "deck" | "kg" | "unresolved";

export interface ReviewSubmit {
  /** DECLARED identity of what was reviewed — never the URL. */
  surface_id: string;
  comment?: string | null;
  rating?: number | null;
  severity?: ReviewSeverity;
  target_type?: ReviewTargetType;
  target_id?: string | null;
  /** Context / evidence. Recorded, never used as identity. */
  route?: string | null;
  route_params?: Record<string, string> | null;
  viewport?: string | null;
  app_version?: string | null;
  /** Option D overlay evidence — a hint, not identity. */
  dom_hint?: string | null;
  screenshot_ref?: string | null;
  project?: string | null;
  /** Overrides the severity->todo gate in either direction. */
  make_todo?: boolean | null;
}

export interface Review extends ReviewSubmit {
  id: string;
  severity: ReviewSeverity;
  target_type: ReviewTargetType;
  todo_id: string | null;
  created_at: string;
}

export interface ReviewSurfaceEntry {
  surface_id: string;
  label?: string | null;
  route?: string | null;
}

export interface ReviewSurface extends ReviewSurfaceEntry {
  orphaned_at: string | null;
  review_count: number;
  last_review_at: string | null;
  avg_rating: number | null;
  blockers: number;
}
