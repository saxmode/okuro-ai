/**
 * PEOPLE-NG CAPTURE API client — the owner-level capture routes under
 * /api/people-ng/owner: the survey about a person, the activity log
 * (note · met · follow-up), the proposal review queue and the new names
 * okuro saw in its own memory.
 *
 * THE TYPES MIRROR THE FROZEN SHAPES (PEOPLE-NG PROFESSIONAL frozen shapes v1
 * §4, §5.4–5.6) field for field, nullable where the shapes write `|null`. They
 * are the only copy on this side: a component that needs a shape imports it
 * from here, never retypes it.
 *
 * Every route here is OWNER level: without an owner session the server answers
 * 403 `owner_session_required`, so no capture write is ever labelled as the
 * owner's without the owner's proof (N3).
 */

import { ApiError, api } from "./api";
import { json, queryString, type Scope } from "./people-ng-api";
import { errorDetail, type Origin } from "./people-ng-owner-api";
import type { AddressForm, Format, LanguageEntry, Length, ProfileSource } from "./profile-v2-api";

const OWNER = "/api/people-ng/owner";
const enc = encodeURIComponent;

// Shared shapes (Scope, Origin, the owner session's codes) come from
// people-ng-api.ts and people-ng-owner-api.ts, never from here.

// ── Survey about a person (§5.4) ────────────────────────────────────────────

/**
 * What the owner asserts with an answer. No `stated` ("They told me"): the
 * survey records the owner's impression or observation only (R3-D10); the
 * server refuses `stated` with 400 `stated_not_allowed`.
 */
export type SurveySource = "your_view" | "observed";
export const SURVEY_SOURCES: readonly SurveySource[] = ["your_view", "observed"];

export type SurveyStatus = "open" | "answered" | "revoked";
export type ItemState = "pending" | "answered" | "not_sure" | "outranked" | "confirmed";

/**
 * One session engine, two modes (interview plan c5cd5218): `survey` asks every
 * item; `interview` asks only the empty keys and re-checks the owner's own
 * answers older than 3 months. One open session per person across both modes:
 * a resume reads the mode from the session, never from the button pressed.
 */
export type SurveyMode = "survey" | "interview";

export type SurveySession = {
  session_id: string;
  person_id: string;
  mode: SurveyMode;
  display_name: string;
  scope: Scope;
  /** render_held_out(scope, "about") — peer.scope RENDER_HOLD_OUT; false for every scope since 2026-11-21. */
  held_out: boolean;
  status: SurveyStatus;
  lang: string;
  source_default: SurveySource;
  items_total: number;
  answered: number;
  item_states: Record<string, ItemState>;
  created_at: string;
  finished_at: string | null;
};

/** One card of a slider item — the self-form's pole (selfform._slider_step). */
export type SurveyPole = {
  value: number;
  label: string;
  sample: string;
  /** visuals: bars drawn as a small chart. */
  chart?: { label: string; value: number }[];
};

/** A slider step, unchanged from the self-form (`selfform._slider_step`). */
export type SliderStep = {
  id: string;
  kind: "slider";
  tier: "core" | "optional";
  group: string;
  question: string;
  hint: string;
  poles: { low: SurveyPole; high: SurveyPole };
  /** Which pole's card is on the left (randomised per session, against primacy). */
  side: "low_left" | "high_left";
  name?: string;
};

/** A practical step, unchanged from the self-form (`selfform._practical_step`). */
export type PracticalStep = {
  id: string;
  kind: "language" | "address_form" | "length" | "formats" | (string & {});
  title: string;
  hint: string;
  options: { value: string; label: string }[];
  name?: string;
  /** language */
  max?: number;
  lang_pattern?: string;
  choices?: string[];
  /** address_form: per primary language, the words for each form ("de" → {formal: "Sie", informal: "du"}). */
  address_words?: Record<string, Record<string, string>>;
  /** formats: the answers asked per container (`preferred · fine · never`). */
  answers?: string[];
};

export function isSliderStep(step: SliderStep | PracticalStep): step is SliderStep {
  return step.kind === "slider";
}

/**
 * An interview item that RE-CHECKS a value (plan §2): the value as it was when
 * the interview started, who set it (`origin` + `source`, the page's badge map)
 * and when — `confirmed_at` is the last "Still true", `set_at` the last write.
 */
export type Recheck = {
  value: unknown;
  source: string;
  origin: Origin;
  set_at: string | null;
  confirmed_at: string | null;
};

export type SurveyItem = {
  key: string;
  kind: "slider" | "practical";
  /** The episode stem, a full sentence with the person's name filled in by the server. */
  stem: string;
  step: SliderStep | PracticalStep;
  source_default: SurveySource;
  /** Interview only: the value to re-check ("Still true · Changed · Not sure"); null for a gap or a survey item. */
  recheck?: Recheck | null;
};

/** A slider answer: a card and how much, "either", or "not sure" (no value written). */
export const SLIDER_ANSWERS = ["low.clearly", "low.a_bit", "either", "high.a_bit", "high.clearly", "not_sure"] as const;
export type SliderAnswer = (typeof SLIDER_ANSWERS)[number];
export const NOT_SURE = "not_sure" as const;
/**
 * A practical answer: the key's typed value (profile v2 §3), or "not_sure".
 * Formats carry `preferred` and `never` only — the survey, like the self-form,
 * does not ask which formats are the only ones allowed.
 */
export type PracticalAnswer =
  | Length
  | LanguageEntry[]
  | Record<string, AddressForm>
  | { preferred: Format[]; never: Format[] }
  | typeof NOT_SURE;
export type SurveyAnswer = SliderAnswer | PracticalAnswer;

export type Outranked = {
  /**
   * Why the stored value stayed (W2b): `owner_value_exists` = a value the owner
   * set, replaced only when the answer is sent again with `replace: true`.
   */
  code?: CaptureConflictCode;
  existing_origin: Origin;
  existing_source: string;
  existing_value: unknown;
  existing_at: string | null;
  /** The answer as the store would have written it. */
  answer_value?: unknown;
};

/** `confirmed`: "Still true", or (interview) an answer equal to the owner's stored value. */
export type AnswerOutcome = "written" | "unchanged" | "not_sure" | "outranked" | "confirmed";

export type AnswerResult = {
  key: string;
  outcome: AnswerOutcome;
  /** A stronger stored value kept its place (a 200, shown inline — R3-D8). */
  outranked: Outranked | null;
  next: SurveyItem | null;
  answered: number;
  items_total: number;
};

export type NextResult = { item: SurveyItem | null; answered: number; items_total: number };

export type FinishResult = {
  session: SurveySession;
  written: number;
  /** "Still true" answers (interview); 0 for a survey. */
  confirmed: number;
  not_sure: number;
  outranked: number;
  todo_closed: boolean;
};

export type SurveyCreate = { mode?: SurveyMode; lang?: string; source_default: SurveySource; include_optional?: boolean };

/**
 * The interview's 409s: `nothing_to_ask` on create (no row was written — the
 * action says so instead of opening an empty dialog), `value_changed` on a
 * confirm whose value is no longer the one shown (`current` = what is there now).
 */
export const NOTHING_TO_ASK = "nothing_to_ask" as const;
export const VALUE_CHANGED = "value_changed" as const;

// ── Activity (§5.5) ─────────────────────────────────────────────────────────

export type ActivityKind = "note" | "met" | "followup" | "pin";
/** What the composer writes; a `pin` comes from the memory links (U-P2a). */
export type ComposerKind = Exclude<ActivityKind, "pin">;
export const COMPOSER_KINDS: readonly ComposerKind[] = ["note", "met", "followup"];

export type TodoState = { id: string; status: "open" | "doing" | "done" };

export type Activity = {
  id: string;
  person_id: string;
  kind: ActivityKind;
  at: string;
  text: string | null;
  due_at: string | null;
  done_at: string | null;
  /**
   * A follow-up's todo (title "Follow up with <name>", no text); null
   * otherwise. NOT one per follow-up: open follow-ups of one person share one
   * todo, which closes only when none of them is open — so a row's own state
   * is `done_at`, never the todo's.
   */
  todo: TodoState | null;
  /** pin: the memory row it was quoted from (`mem:|art:|note:<id>`). */
  ref: string | null;
  writer: string;
  created_at: string;
};

/** `at`: when it happened (default now). `due_at`: follow-ups only (400 `due_at_only_followup`). */
export type ActivityInput = { kind: ComposerKind; text: string; at?: string; due_at?: string };

export type ActivityPage = { items: Activity[]; next_before: string | null; max_chars: number };

export type ActivityQuery = { kinds?: ActivityKind[]; before?: string | null; limit?: number };

// ── Proposals (§5.6) ────────────────────────────────────────────────────────

export type ProposalStatus = "pending" | "rejected";

/** What a ledger fact holds now (profession, function, seniority …). */
export type CurrentFact = {
  value: unknown;
  source_class: string;
  origin: Origin;
  /** The owner took this value from someone else (B1 store.accepted_fact, review M1). Server-decided only. */
  accepted: boolean;
  at: string | null;
  /** A backfilled fact: "from before sources were tracked" — the server's words, shown beside "your record". */
  source_note?: string | null;
};

/**
 * What a v2 key holds now, read through the OWNER's reader (a held-out value
 * included). A v2 value carries its own `source`; `source_class` is null.
 */
export type CurrentV2 = {
  value: unknown;
  source_class: null;
  source: ProfileSource;
  origin: Origin;
  at: string | null;
  accepted: false;
  held_out: boolean;
};

export function isCurrentV2(c: CurrentFact | CurrentV2): c is CurrentV2 {
  return c.source_class === null;
}

/** Who put a proposal in the queue: an agent, the owner's import, or a PA3.2-queued owner row. */
export type ProposedBy = "agent" | "import" | "owner";

/** The import a proposal came from — never its text. */
export type ProposalImport = {
  id: string;
  kind: ImportKind;
  filename: string | null;
  source_type: ImportSourceType;
  collected_from: CollectedFrom;
  created_at: string;
};

/**
 * ONE CLUSTER of identical proposals (same field, same value): `ids` are all
 * its rows, `count` how many. Apply and reject act on the whole cluster.
 */
export type Proposal = {
  id: string;
  ids: string[];
  count: number;
  person: { id: string; display_name: string };
  field_path: string;
  /** The server's words for the field. */
  field_label: string;
  value: unknown;
  /** What the record holds now — a disagreement is shown, never hidden (R3-D8). A v2 trait's is CurrentV2. */
  current: CurrentFact | CurrentV2 | null;
  source_type: string;
  source_ref: string | null;
  confidence: number;
  tier: string;
  writer: string | null;
  created_at: string;
  proposed_by: ProposedBy;
  import: ProposalImport | null;
  /** An import item's quote (≤280 characters); null for an agent's row. */
  evidence: string | null;
  lens_key: string | null;
  /** The v2 key of an import trait (field `profile_v2.<key>`); null for a fact. */
  profile_key: string | null;
};

export type ProposalList = { proposals: Proposal[]; total: number };
export type ProposalApplied = {
  applied: {
    source_id: string;
    applied_id: string;
    fields_changed: string[];
    /** `unchanged`: the same value was stored already — nothing was written, its origin stays. */
    outcome?: "written" | "unchanged";
    key?: string;
    lens?: string;
  };
  superseded_ids: string[];
};
export type ProposalRejected = { rejected_ids: string[] };

// ── Capture conflicts (owner decision ed15516e) ─────────────────────────────

/**
 * Why a capture tool (an import, the survey about a person) did not write —
 * ONE rule on the server for both (store.capture_refusal):
 *   owner_value_exists  a value the owner set, WHATEVER ITS RANK (an owner
 *                       value at `observed` included — review 5e3d9bdc m1,
 *                       lead correction of the §3.5 contract): the owner's
 *                       explicit `replace: true` lifts it and wins
 *   person_authored     what the person wrote themselves: never lifted
 *   stronger_source     a stronger value nobody here set (an agent's, the
 *                       survey's): `replace` does not lift it
 */
export type CaptureConflictCode = "owner_value_exists" | "person_authored" | "stronger_source";
export const CAPTURE_CONFLICT_CODES: readonly CaptureConflictCode[] = [
  "owner_value_exists",
  "person_authored",
  "stronger_source",
];

/** One entry of a 409's `conflicts` (store.capture_conflict; the values only for the first two codes). */
export type CaptureConflictEntry = {
  key: string;
  lens: string | null;
  reason: string;
  existing_source: string | null;
  existing_writer: string | null;
  existing_origin?: Origin | null;
  existing_value?: unknown;
  new_value?: unknown;
};

export type CaptureConflict = { code: CaptureConflictCode; message: string; entry: CaptureConflictEntry | null };

/** A 409 that is a capture conflict, read from its code (never its wording); null for anything else. */
export function captureConflictOf(e: unknown): CaptureConflict | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null;
  const d = errorDetail(e);
  const code = d.code as CaptureConflictCode;
  if (!CAPTURE_CONFLICT_CODES.includes(code)) return null;
  const list = Array.isArray(d.conflicts) ? (d.conflicts as CaptureConflictEntry[]) : [];
  return { code, message: typeof d.message === "string" ? d.message : "", entry: list[0] ?? null };
}

// ── Import of notes or a file (PEOPLE-PORT W2b, build report a6e18737 §3.1–3.2) ─

/** The owner's ATTESTATION of where the material came from — stored, never checked. */
export type CollectedFrom = "person" | "owner";
export const COLLECTED_FROM: readonly CollectedFrom[] = ["person", "owner"];
export type ImportKind = "file" | "notes";
export type ImportSourceType = "eml" | "pdf" | "notes";
/** The file types the server reads (v1 parity); anything else is 415. */
export const IMPORT_FILE_TYPES = [".eml", ".pdf", ".txt", ".md"] as const;

/** What a check sends: pasted notes, or one file. `lens` = "all" or a hat id. */
export type ImportInput =
  | { kind: "notes"; text: string; collected_from: CollectedFrom; lens?: string }
  | { kind: "file"; file: File; collected_from: CollectedFrom; lens?: string };

export type ImportFact = {
  id: string;
  field_path: string;
  field_label: string;
  value: string;
  /** The verbatim quote that backs it (≤280 characters, e-mail and phone scrubbed). */
  evidence: string;
  current: CurrentFact | null;
};

export type ImportTrait = {
  id: string;
  key: string;
  lens: string;
  kind: "slider" | "practical";
  /** The value as the store would keep it. */
  value: unknown;
  evidence: string;
  current: CurrentV2 | null;
};

/** Why an item was not proposed — the quote and value gates (extract.parse_v2; backend r4 §3.1). */
export type ImportRefusalReason =
  | "not_importable"
  | "invalid_value"
  | "no_quote"
  | "short_quote"
  | "sensitive_quote"
  | "sensitive_value"
  | "reused_quote";
export type ImportRefusal = { field: string; reason: ImportRefusalReason };

/** A dry run: what the local model read. Nothing is written; the draft lives 15 minutes in the server's memory. */
export type ImportDraft = {
  draft_id: string;
  expires_at: string;
  person_id: string;
  kind: ImportKind;
  filename: string | null;
  sha256: string;
  source_type: ImportSourceType;
  collected_from: CollectedFrom;
  lens: string;
  extractor: { provider: string; model: string };
  /** Text over 12,000 characters was cut. */
  truncated: boolean;
  chars_read: number;
  facts: ImportFact[];
  traits: ImportTrait[];
  refused: ImportRefusal[];
  /** The server's sentence: what `collected_from` is (a statement, not a check). */
  attestation: string;
};

/** `undone`: accepted, then taken back by the import's Undo — never shown as accepted. */
export type ImportItemState = "pending" | "accepted" | "rejected" | "withdrawn" | "undone";

export type Import = {
  id: string;
  person_id: string;
  kind: ImportKind;
  /** null for pasted notes, and for a WITHDRAWN import (minimised: no name, hash or quotes). */
  filename: string | null;
  sha256: string | null;
  source_type: ImportSourceType;
  collected_from: CollectedFrom;
  lens: string;
  extractor: { provider: string; model: string };
  writer: string;
  created_at: string;
  /**
   * `withdrawn`: its pending items were taken back; the row stays only while
   * something it brought is still undoable (backend r4 §3.3–3.4).
   */
  status: "active" | "withdrawn";
  withdrawn_at: string | null;
  items: {
    item: string;
    kind: "fact" | "trait";
    field: string;
    lens: string | null;
    source_id: string;
    quote: string | null;
    undone_at?: string | null;
    state: ImportItemState;
  }[];
  counts: Record<ImportItemState, number>;
  /** Live accepted effects the Undo would take back (v2 values + applied facts). */
  undoable: number;
};

/**
 * What DELETE /owner/imports/{id} DID, by the server — its `outcome` (backend
 * r8 §3.4; delta review 0c20f33d m-d1). Not the Import VIEW's `status`
 * (active | withdrawn): two names for two things. The UI words it from this,
 * never from a local assumption:
 *   withdrawn             a plain DELETE on an active import: its pending
 *                         items went; accepted stay, the row stays minimised
 *                         (no file name, hash or quotes) with its Undo
 *   deleted_nothing_left  the same withdraw, with nothing accepted left: the
 *                         row is gone
 *   purged                `?purge=1`: the record is gone (pending items
 *                         withdrawn in the same step); what was accepted
 *                         stays, and can no longer be undone
 * A plain DELETE on a withdrawn import is 409 `already_withdrawn`.
 */
export type ImportDropOutcome = "withdrawn" | "deleted_nothing_left" | "purged";

export type ImportWithdrawn = {
  id: string;
  person_id: string;
  outcome: ImportDropOutcome;
  deleted: boolean;
  proposals_withdrawn: number;
  undoable: number;
  kept: { accepted: number; rejected: number };
};

/** 201: the import row and one pending proposal per item; an item rejected before is skipped. */
export type ImportProposed = {
  import: Import;
  proposals: { item: string; source_id: string; field_path: string; lens_key: string | null }[];
  skipped: { item: string; reason: "rejected_before" }[];
};

// ── Errors (§4) ─────────────────────────────────────────────────────────────

/**
 * The capture routes' codes, from the one registry (§4); read with
 * `ownerErrorCode` and `errorDetail` (people-ng-owner-api.ts).
 * `owner_session_required` is `isOwnerSessionRequired` there.
 */
export type CaptureErrorCode =
  | "session_open"
  | "session_closed"
  | "stated_not_allowed"
  | "invalid_answer"
  | "notice_paused"
  | "empty_text"
  | "text_too_long"
  | "due_at_only_followup"
  | "invalid_kind"
  | "ref_only_pin"
  | "invalid_ref"
  | "not_followup"
  | "not_pending"
  // imports (W2b)
  | "web_ref_refused"
  | "local_model_unavailable"
  | "draft_expired"
  | "nothing_to_propose"
  /** 409 on a plain DELETE (Withdraw) of an import someone already withdrew — never turned into a purge. */
  | "already_withdrawn"
  /** 409 on the dry run: one running check per person; the detail carries `started_at`. */
  | "check_in_progress"
  /** The local gateway is busy with another task (any caller) — not down. */
  | "local_model_busy"
  /**
   * 400 on DELETE /owner/imports/{id}: a body that is not exactly `{"purge": true}`.
   * This client never sends one (Withdraw: no body; Delete record: `?purge=1`, no body).
   */
  | "invalid_body"
  /** 410 on Remove / Undo (DELETE /api/people/{id}/sources) of a purged import's `imp:` group: its undo ended. */
  | "import_purged";

// ── New names in okuro memory (plan 42004a51 §9; peer/name_candidates.py) ───
//
// OWNER LEVEL ONLY. A candidate is a name okuro's LOCAL model found in its own
// memory, in a project the owner ticked: the name, how often and when it was
// seen, and links to the memories — never a quote. Forgotten on `forget_on`.

/** A memory that named the candidate: its project and date, read live. */
export type NameEvidence = { ref: string; project: string; date: string | null; url: string };

export type NameCandidate = {
  id: string;
  name: string;
  /** active memories in projects okuro may read — recounted at every read */
  memories: number;
  sessions: number;
  first_seen: string | null;
  last_seen: string | null;
  /** the day okuro forgets the name (30 days after it was first kept, never later) */
  forget_on: string | null;
  /** one-word people this full name may be ("Could be …") */
  could_be: string[];
  /** memories that named it but whose project okuro may no longer read: a count only */
  held: number;
  evidence: NameEvidence[];
};

export type NameCandidates = {
  candidates: NameCandidate[];
  scan: { last_run_at: string | null; outcome: string | null; counts: Record<string, number> };
  projects: { confirmed_at: string | null; read: number };
};

/** Add: `work` (a professional contact: the survey todo follows) or private, as friend or family. */
export type NameAddRelation = "work" | "friend" | "family";
export const NAME_ADD_RELATIONS: readonly NameAddRelation[] = ["work", "friend", "family"];
/** Both keep only a fingerprint of the name (an HMAC), never the name. */
export type NameDismissReason = "not_person" | "never_ask";

export type NameProject = {
  slug: string;
  name: string;
  /** active memories, a count only */
  memories: number;
  /** ticked: okuro reads it for names */
  read: boolean;
  /** pre-ticked on the one-time list (personal, the people projects; never a project named after a company) */
  suggested: boolean;
};

export type NameProjects = {
  /** null until the owner ticked the list once — until then nothing is read */
  confirmed_at: string | null;
  projects: NameProject[];
  /** memories with no project: never read */
  no_project_memories: number;
};

// ── Client ──────────────────────────────────────────────────────────────────

export const captureApi = {
  // survey about a person
  surveyCreate: (personId: string, body: SurveyCreate) =>
    api<SurveySession>(`${OWNER}/persons/${enc(personId)}/survey-about`, json("POST", { lang: "en", include_optional: false, ...body })),
  surveyOpen: (personId: string) =>
    api<{ sessions: SurveySession[] }>(`${OWNER}/persons/${enc(personId)}/survey-about?status=open`),
  surveyGet: (sid: string) => api<SurveySession>(`${OWNER}/survey-about/${enc(sid)}`),
  surveyNext: (sid: string) => api<NextResult>(`${OWNER}/survey-about/${enc(sid)}/next`),
  /**
   * `source: null` = the session's default. `replace` is the owner's explicit
   * "Replace yours?" after an `owner_value_exists` outranked answer — sent only then.
   */
  surveyAnswer: (sid: string, key: string, answer: SurveyAnswer, source: SurveySource | null, replace = false) =>
    api<AnswerResult>(
      `${OWNER}/survey-about/${enc(sid)}/answer`,
      json("POST", replace ? { key, answer, source, replace: true } : { key, answer, source }),
    ),
  /**
   * The interview's start step (polish 2026-11-23): how its answers are saved,
   * set on the session before the first answer (409 `session_started` after it).
   */
  surveySetSource: (sid: string, source_default: SurveySource) =>
    api<SurveySession>(`${OWNER}/survey-about/${enc(sid)}/source`, json("POST", { source_default })),
  /** Interview "Still true": keeps the value, moves its confirmed_at (409 `value_changed`). */
  surveyConfirm: (sid: string, key: string) =>
    api<AnswerResult>(`${OWNER}/survey-about/${enc(sid)}/confirm`, json("POST", { key })),
  surveyFinish: (sid: string) => api<FinishResult>(`${OWNER}/survey-about/${enc(sid)}/finish`, json("POST")),
  surveyCancel: (sid: string) =>
    api<{ session_id: string; status: "revoked" }>(`${OWNER}/survey-about/${enc(sid)}/cancel`, json("POST")),

  // activity
  activityAdd: (personId: string, body: ActivityInput) =>
    api<Activity>(`${OWNER}/persons/${enc(personId)}/activity`, json("POST", body)),
  activityList: (personId: string, q: ActivityQuery = {}) =>
    api<ActivityPage>(
      `${OWNER}/persons/${enc(personId)}/activity${queryString({
        kinds: q.kinds?.length ? q.kinds.join(",") : undefined,
        before: q.before ?? undefined,
        limit: q.limit != null ? String(q.limit) : undefined,
      })}`,
    ),
  activityDone: (aid: string) => api<Activity>(`${OWNER}/activity/${enc(aid)}/done`, json("POST")),
  activityDelete: (aid: string) => api<{ ok: true }>(`${OWNER}/activity/${enc(aid)}`, json("DELETE")),

  // proposals
  proposals: (personId: string, status: ProposalStatus = "pending") =>
    api<ProposalList>(`${OWNER}/proposals${queryString({ person_id: personId, status })}`),
  /** `replace`: the owner's explicit "Replace yours?" after a 409 owner_value_exists — sent only then. */
  proposalApply: (sourceId: string, replace = false) =>
    api<ProposalApplied>(`${OWNER}/proposals/${enc(sourceId)}/apply`, json("POST", replace ? { replace: true } : undefined)),
  proposalReject: (sourceId: string, reason?: string) =>
    api<ProposalRejected>(`${OWNER}/proposals/${enc(sourceId)}/reject`, json("POST", reason ? { reason } : {})),

  // import of notes or a file (W2b)
  /**
   * The check: the local model reads the material; nothing is written (notes
   * as JSON, a file as multipart). `signal` lets the owner stop waiting — a
   * cold model can take minutes; the server is never asked twice.
   */
  importCheck: (personId: string, input: ImportInput, signal?: AbortSignal) => {
    const url = `${OWNER}/persons/${enc(personId)}/imports?dry_run=1`;
    const lens = input.lens && input.lens !== "all" ? input.lens : undefined;
    if (input.kind === "notes") {
      return api<ImportDraft>(url, {
        ...json("POST", { kind: "notes", text: input.text, collected_from: input.collected_from, ...(lens ? { lens } : {}) }),
        ...(signal ? { signal } : {}),
      });
    }
    const form = new FormData();
    form.append("kind", "file");
    form.append("collected_from", input.collected_from);
    if (lens) form.append("lens", lens);
    form.append("file", input.file, input.file.name);
    return api<ImportDraft>(url, { method: "POST", body: form, ...(signal ? { signal } : {}) });
  },
  /** The person's imports, newest first: metadata, items and their state — never the text. */
  imports: (personId: string) => api<{ imports: Import[] }>(`${OWNER}/persons/${enc(personId)}/imports`),
  /** WITHDRAW an active import (a plain DELETE): its pending items leave To confirm; accepted values and rejections stay. */
  importWithdraw: (importId: string) => api<ImportWithdrawn>(`${OWNER}/imports/${enc(importId)}`, json("DELETE")),
  /** PURGE a withdrawn import's record — the explicit intent `?purge=1`; accepted values stay. */
  importPurge: (importId: string) =>
    api<ImportWithdrawn>(`${OWNER}/imports/${enc(importId)}${queryString({ purge: "1" })}`, json("DELETE")),
  /** Send the items the owner ticked to To confirm (201). */
  importPropose: (personId: string, draftId: string, itemIds: string[]) =>
    api<ImportProposed>(
      `${OWNER}/persons/${enc(personId)}/imports`,
      json("POST", { draft_id: draftId, item_ids: itemIds }),
    ),

  // new names in okuro memory
  names: () => api<NameCandidates>(`${OWNER}/name-candidates`),
  nameAdd: (candidateId: string, relation: NameAddRelation) =>
    api<{ person_id: string; added: true }>(`${OWNER}/name-candidates/${enc(candidateId)}/add`, json("POST", { relation })),
  nameDismiss: (candidateId: string, reason: NameDismissReason) =>
    api<{ dismissed: true; reason: NameDismissReason }>(
      `${OWNER}/name-candidates/${enc(candidateId)}/dismiss`,
      json("POST", { reason }),
    ),
  namesForgetAll: () => api<{ forgotten: number }>(`${OWNER}/name-candidates`, json("DELETE")),
  nameProjects: () => api<NameProjects>(`${OWNER}/name-scan/projects`),
  /** The owner's ticks: the ONLY projects okuro reads for names. */
  nameProjectsPut: (read: string[]) => api<NameProjects>(`${OWNER}/name-scan/projects`, json("PUT", { read })),
};
