// B6 shared status feed — snapshot.projection (orchestrator/api/projection.py).
// The ONE source every task surface renders: state words, "{Role} · {Model}",
// documents per part, questions with the issue + options with consequences,
// what okuro needs, heartbeat. Owner-level strings sit at the top level of
// each object; operator data (raw ids, codes) under `operator`, folded.

export type ProjectionTone =
  | "neutral"
  | "accent"
  | "info"
  | "attention"
  | "warning"
  | "success"
  | "error";

export type ProjectionMotion =
  | "none"
  | "pulse_status"
  | "pulse_focus"
  | "progress"
  | "elapsed"
  | "spinner";

export interface ProjectionState {
  key: string;
  id: string;
  word: string;
  tone: ProjectionTone;
  motion: ProjectionMotion;
}

export interface ProjectionDocument {
  id: string;
  title: string;
  kind: "document" | "picture" | "video" | "sound" | "3d" | "pdf";
  level: "owner" | "operator";
  audience: string;
  version: number;
  url: string;
  thumbnail_url: string | null;
  created_at: string;
}

export interface ProjectionWorker {
  kind: "ai" | "machine";
  text: string;
  role: { name: string };
  model: { id: string | null; display: string; source: string };
}

export interface ProjectionReview {
  attempt: number;
  max: number;
  text: string;
}

export interface ProjectionPart {
  part_id: string;
  state: ProjectionState;
  why: string;
  worker: ProjectionWorker;
  title: string;
  /** How far the part's job got (MR5): a known total is a bar; total null
   *  (bytes, size unknown) shows only its text — bytes so far and the time. */
  progress: { done: number; total: number | null; unit: string; text: string } | null;
  review?: ProjectionReview | null;
  activity: string;
  last_event_at: string;
  documents: ProjectionDocument[];
  document_count: number;
}

export interface ProjectionStep {
  step_id: number;
  /** B4 — "plan_change": the phase that carries a plan-change question; a
   * plan change, not a step of work (no parts, not counted in progress). */
  kind?: "step" | "plan_change";
  name: string;
  label: string;
  state: ProjectionState;
  why: string;
  question_id: string | null;
  parts: ProjectionPart[];
}

export interface ProjectionOption {
  option_id: string;
  label: string;
  consequence: string;
  detail: string;
  recommended: boolean;
  /** O9 = A — this answer carries a number the owner enters: what it is. */
  amount?: { kind: "gb"; text: string } | null;
  /** Go-live per Recipe — "improve it" needs the owner's note. */
  needs_note?: boolean;
}

export interface ProjectionAnswer {
  option_id: string;
  label: string;
  /** owner_question — the owner's own words, quoted. */
  detail?: string;
  who: string;
  who_word: string;
  at: string;
  surface_word: string;
  based_on: { title: string } | null;
  /** Go-live per Recipe — the owner's note with the answer. */
  note?: string;
}

export interface ProjectionQuestion {
  id: string;
  /** owner_question — a question a part's AI put to the owner (owner
   *  decision A, 2026-10-12): only the owner answers it, it never stalls
   *  the run, and it stays open after the run ends. */
  kind: "decision" | "quality_check" | "approval" | "owner_question";
  step_id: number | null;
  part_ids?: string[];
  part_id?: string | null;
  status:
    | "open"
    | "will_ask"
    | "answered"
    | "skipped"
    | "no_longer_needed"
    | "no_longer_valid"
    | "closed_with_task";
  state: ProjectionState;
  subject: string;
  why_now: string;
  issue?: string;
  /** blocked step: the card's heading and the label of its issue line —
   *  "Quality check" / "The check says" only when a review failed
   *  (check_failed; gate_messages.blocked_step_words). */
  headline?: string;
  issue_word?: string;
  check_failed?: boolean;
  reason: string;
  options: ProjectionOption[];
  recommendation: { option_id: string; label: string; reason: string } | null;
  reversible: boolean;
  since: string;
  stalls_work: boolean;
  who_may_answer: { key: string; text: string };
  based_on: { title: string } | null;
  answer: ProjectionAnswer | null;
  /** owner_question — the owner may answer in their own words. */
  free_answer?: boolean;
  free_answer_label?: string;
  /** owner_question — what an answer does next, in okuro's words. */
  effect?: string;
  /** Go-live per Recipe — the ONE Recipe this question is about. */
  recipe?: {
    id: string;
    recipe_id: string;
    version: number;
    name: string;
    n: number;
    of: number;
    test_sheets: { artifact_id: string; part_id: string; label: string }[];
    /** Every judged result of the version: the owner's words and the words
     *  the model got, labelled by the feed (owner decision C, 2026-10-15). */
    results?: {
      asset_id: string | null;
      url: string | null;
      quality: string;
      seed: number | null;
      /** what the run was asked for ("9 seconds · 3 hops"); null = the Recipe's own default */
      format_label?: string | null;
      translated: boolean;
      words: { label: string; text: string }[];
    }[];
    /** One comparison per test input of okuro's test — its files (a mask is
     *  part of the input) and words beside every result (owner, 2026-10-25). */
    comparisons?: RecipeComparison[];
    /** The owner's rating + comment per comparison so far, by its key. */
    qualify?: Record<string, { rating: string; comment: string }>;
    /** The ratings okuro knows, in order (keys 1, 2, 3 …). */
    ratings?: string[];
    /** A Try made inside an isolation (isolated-try-deck-2): the projection is
     *  broadcast and never carries its results — the deck is fetched per
     *  request (gatesApi.deck). The isolation's name. */
    isolated?: string;
  };
  /** Go-live per Recipe — the note field: which answers need it. */
  note?: { text: string; required_for: string[] };
}

export interface RecipeComparison {
  key: string;
  n: number;
  words: string;
  /** `kind` = the file's media kind (image, video, audio, 3d …); "" or absent = a picture. */
  inputs: { port: string; asset_id: string; url: string; kind?: string }[];
  results: { asset_id: string; url: string; kind?: string; quality: string; seed: number | null;
    /** what the run was asked for ("9 seconds · 3 hops"); null = the Recipe's own default */
    format_label?: string | null;
    model_words: string }[];
}

export interface Projection {
  version: number;
  state: ProjectionState;
  why: string;
  needs: { kind: string; text: string; question_id: string | null };
  progress?: {
    finished: number;
    skipped: number;
    replaced: number;
    total: number;
    position: number;
    text: string;
  };
  focus?: { sentence: string; step_id: number | null; part_id: string | null };
  heartbeat?: {
    last_change_at: string;
    age_s: number | null;
    no_news: boolean;
    text: string;
    since_text?: string;
  };
  steps?: ProjectionStep[];
  /** B4 — every recorded plan change (task.revisions), oldest first; B5 —
   *  then the ones put to you and not answered yet (state "proposed"). */
  plan_changes?: ProjectionPlanChange[];
  /** B5 — the drawn workflow this run comes from and its pinned version. */
  workflow?: ProjectionWorkflow | null;
  /** The owner's advance download permission given on Try (null: none). */
  permission?: ProjectionPermission | null;
  questions?: ProjectionQuestion[];
  documents?: ProjectionDocument[];
  /** B8 (X01) — the state this projection shows; an answer sends it back
   *  (lib/answer-token.ts) and a stale one is refused. Never shown. */
  answer_token?: string;
}

export interface ProjectionPlanChange {
  /** null on a proposed change (not made yet). */
  rev: number | null;
  at: string;
  /** B5 — Applied / Proposed. */
  state?: ProjectionState;
  /** B5 — what happened, in owner words ("Your follow-up was added"). */
  headline?: string;
  why?: string;
  who_word: string;
  text: string;
  detail: string;
  /** B5 — the owner's follow-ups this change kept (quoted). */
  kept_follow_ups?: { id: string; detail: string }[];
  replaced_step_ids: number[];
  added_step_ids: number[];
  /** B5 — the question a proposed change waits on. */
  question_id?: string | null;
  /** Plan cards (Q1 = A) — "Plan 1 → Plan 2" ("Plan 1 stays" when not
   *  made; "" when no plan changed, e.g. a follow-up that failed). */
  plans?: string;
  /** The step the card sits on (a plan-change step) or just before; null =
   *  after the last step. */
  at_step_id?: number | null;
  /** Operator level, never shown: the re-plan signals this card covers. */
  operator?: { kind?: string; signals?: string[]; gate_id?: string };
  /** Q1 = A — the two plans side by side: "Plan N" / "Plan N+1" ("" when
   *  the card has no plans to compare) and their steps. */
  from_plan?: string;
  to_plan?: string;
  old_steps?: PlanStepRow[];
  new_steps?: PlanStepRow[];
}

/** One step of a plan column. ``kind``: kept (both plans), replaced (old
 *  plan only), added (new plan only). A proposal's new step has no id. */
export interface PlanStepRow {
  step_id: number | null;
  label: string;
  name: string;
  kind: "kept" | "replaced" | "added";
}

/** "You allowed downloads up to N GB" and what it covers (owner words). */
export interface ProjectionPermission {
  text: string;
  why: string;
}

/** B5 — "From workflow {name}, version {r}" and why edits do not reach the
 *  run unasked. */
export interface ProjectionWorkflow {
  id: string;
  name: string;
  rev: number | null;
  text: string;
  why: string;
}
