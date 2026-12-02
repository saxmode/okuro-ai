/**
 * PROFILE v2 API client — the configurator and COMPOSE routes under
 * /api/people-ng (build contract cc075887 §4), and the self-service form's
 * download / import routes (self-service form contract r2 §2).
 *
 * THE TYPES MIRROR THE FROZEN CONTRACT field for field, nullable where the
 * contract writes `|null`. They are the only copy on this side: a component
 * that needs a shape imports it from here, never retypes it.
 *
 * Separate from people-ng-api.ts so the v2 profile can land, or be cut, without
 * touching the PEOPLE-NG contract's own client. The query keys still start with
 * `PEOPLE_NG_KEY`, so the leaf's one invalidation refreshes these too.
 */

import { ApiError, api, getToken } from "./api";
import { json, queryString } from "./people-ng-api";
import type { OwnerProfile } from "./people-ng-owner-api";

const BASE = "/api/people-ng";
const enc = encodeURIComponent;

// ── Vocabulary (§2, §3) ─────────────────────────────────────────────────────

/** Where a value came from. `v1_*` are migrated, never written by this UI. */
export type ProfileSource = "stated" | "your_view" | "observed" | "v1_survey" | "v1_manual";
/** The three sources an edit may be written as (§4.3). */
export type EditSource = "stated" | "your_view" | "observed";
export const EDIT_SOURCES: readonly EditSource[] = ["your_view", "stated", "observed"];

export type SliderGroupKey = "structure" | "style" | "tone";
export type SliderValue = 1 | 2 | 3 | 4 | 5;
/** The values that carry an instruction; 3 and unset carry none. */
export type InstructionValue = "1" | "2" | "4" | "5";

/**
 * The registry's practical keys, in its order (peer/profile_v2/registry.py
 * PRACTICAL_KEYS). A copy for typing only — test_profile_v2_api.py
 * `test_meta_practical_keys_match_the_frontend_copy` fails when the two drift.
 */
export const PRACTICAL_KEYS = ["length", "language", "address_form", "formats", "access_needs", "presentation"] as const;
export type PracticalKey = (typeof PRACTICAL_KEYS)[number];

/** Contract §3 enums — the fallback when /profile/meta omits a key's options. */
export const LENGTHS = ["lt1", "1to3", "3to10", "gt10"] as const;
export type Length = (typeof LENGTHS)[number];
export const COMFORTS = ["effortless", "fine", "effort"] as const;
export type Comfort = (typeof COMFORTS)[number];
export const ADDRESS_FORMS = ["formal", "informal"] as const;
export type AddressForm = (typeof ADDRESS_FORMS)[number];
export const FORMATS = ["page", "long_doc", "deck", "audio", "video", "chat", "call"] as const;
export type Format = (typeof FORMATS)[number];
export const ACCESS_NEEDS = [
  "audio_version",
  "larger_text",
  "screen_reader",
  "easy_language",
  "captions",
  "no_calls",
] as const;
export type AccessNeed = (typeof ACCESS_NEEDS)[number];
/** Presentation (registry PRESENTATION_MODALITIES / DECISION_KINDS — same contract test). */
export const PRESENTATION_MODALITIES = ["visual", "text", "audio"] as const;
export type PresentationModality = (typeof PRESENTATION_MODALITIES)[number];
export const DECISION_KINDS = ["layout", "look", "wording", "sound", "motion"] as const;
export type DecisionKind = (typeof DECISION_KINDS)[number];

export type LanguageEntry = { lang: string; comfort: Comfort };
/**
 * Three DISJOINT lists (X2a O2, 6e2717a98): `preferred` is ranked (first =
 * best), `required` = only these containers, `never` = not these. A PUT
 * replaces the whole value, so every write must carry all three.
 */
export type FormatList = "required" | "preferred" | "never";
export type FormatsValue = { preferred: Format[]; never: Format[]; required: Format[] };
export type AccessNeedsValue = { needs: AccessNeed[]; consent: boolean };
/**
 * How information is SHOWN (presentation axis): the sense it reaches and the
 * decisions the reader takes by seeing a sample of each option. At least one
 * of the two; one schema for the owner and every person (store.validate_presentation).
 */
export type PresentationValue = { modality?: PresentationModality; decide_by_seeing?: DecisionKind[] };

/** The typed JSON each practical key holds (§3). */
export type PracticalValues = {
  length: Length;
  language: LanguageEntry[];
  address_form: Record<string, AddressForm>;
  formats: FormatsValue;
  access_needs: AccessNeedsValue;
  presentation: PresentationValue;
};

// ── Shapes (§4, frozen) ─────────────────────────────────────────────────────

export type SliderMeta = {
  key: string;
  group: SliderGroupKey | string;
  label: string;
  left: string;
  right: string;
  instructions: Partial<Record<InstructionValue, string>>;
  check: string;
  active: boolean;
  active_reason: string | null;
};

/** One closed option of a practical key; the label is the registry's. */
export type PracticalOption = { value: string; label: string; max_words?: number | null };

/**
 * A practical key's meta. `options` is the contract's; the rest is what the
 * registry adds (X2a, feat/profile-v2-core): a language tag pattern, the list
 * cap, the consent rule and a prose `shape`.
 */
export type PracticalMeta = {
  options: PracticalOption[] | string[];
  shape?: string;
  lang_pattern?: string;
  max_items?: number;
  requires_consent?: boolean;
  /** presentation: the decision kinds, `[{value, label}]` in registry order. */
  decision_kinds?: PracticalOption[];
  /** presentation: options a person's value takes only from source "stated" (owner decision 47791378). */
  self_stated_only?: string[];
};

export type ProfileMeta = {
  groups: { key: string; label: string; sliders: SliderMeta[] }[];
  practical: Partial<Record<PracticalKey, PracticalMeta>>;
};

export type ProfileValue<V = unknown> = {
  value: V;
  source: ProfileSource;
  confidence: number;
  updated_at: string;
  /** The owner's last "Still true" (interview, migration 274); null until one. Optional: older fixtures omit it. */
  confirmed_at?: string | null;
  writer: string | null;
};

export type SliderState = {
  value: number | null;
  source: ProfileSource | null;
  confidence: number | null;
  updated_at: string | null;
  /** The owner's last "Still true" (interview, migration 274); null until one. */
  confirmed_at?: string | null;
  writer: string | null;
  suggestion: number | null;
  suggestion_source: string | null;
};

export type KnowledgeRow = {
  area: string;
  depth: number | string | null;
  jargon: number | string | null;
  mode: string | null;
  source: string | null;
};

/**
 * Every slider set to a value other than 3, in the server's order. `rank` is
 * 1..6 for an instruction that is SENT and null for one that is not (held
 * back or over the cap — `dropped` says which).
 */
export type EffectiveOp = {
  key: string;
  value: unknown;
  instruction: string;
  active: boolean;
  rank: number | null;
};

/** `reason` is a stable code (not_measured · inactive · cap); `detail` is the server's words. */
export type DroppedOp = { key: string; reason: string; detail?: string };

export type Effective = {
  ops: EffectiveOp[];
  dropped: DroppedOp[];
  floor: string[];
  /** Access, language, address form and length as fixed lines — never counted in the cap. */
  fixed?: { key: string; instruction: string }[];
  /** The main-text word budget from `length`. */
  max_words?: number | null;
  /** Presentation lines — for surfaces that draw (decks, agents); never sent to the text translator. */
  presentation?: { key: string; instruction: string }[];
};

/**
 * On a HAT lens a practical key may hold "none" = nothing for this hat: it
 * overrides the all-hats value instead of inheriting it (X2a m12). On the
 * 'all' lens "none" is refused (null clears there).
 */
export const NONE_FOR_HAT = "none" as const;
export type PracticalStored<K extends PracticalKey> = PracticalValues[K] | typeof NONE_FOR_HAT;

export type Profile = {
  person_id: string;
  lens: string;
  sliders: Record<string, SliderState>;
  practical: { [K in PracticalKey]?: ProfileValue<PracticalStored<K>> | null };
  knowledge: KnowledgeRow[];
  effective: Effective;
};

export type ProfileWrite = {
  lens: string;
  source: EditSource;
  /**
   * Source ranking (X2a): a write from a lower-ranked source (your view,
   * observed) over a higher-ranked stored value (stated, v1 survey) answers
   * 409 unless the owner confirmed the replacement — then it is resent with
   * `override: true`.
   */
  override?: boolean;
  sliders?: Record<string, number | null>;
  practical?: { [K in PracticalKey]?: PracticalStored<K> | null };
};

/** Where an allowlist pole stands (X2a m9): `stale` = measured on an older prompt — re-measure. */
export type PoleStanding = "measured" | "not_measured" | "stale" | "inactive";
export type PoleState = {
  active: boolean;
  effect_ratio: number | null;
  measured_at: string | null;
  state?: PoleStanding;
};
export type Allowlist = { sliders: Record<string, { low?: PoleState; high?: PoleState }> };

export type ClaimTier = "must" | "may_demote";
/** `source` and `atoms` are X2b's additions; a confirmed claim is sent back whole. */
export type Claim = { id: string; text: string; tier: ClaimTier; kind: string; source?: string; atoms?: unknown[] };
/** `partial`: the model step failed and only the rule-based claims are listed. */
export type Ledger = {
  source_hash: string;
  claims: Claim[];
  confirmed?: boolean;
  partial?: boolean;
  error?: string | null;
  lang?: string;
};

export type ComposeMode = "specific" | "general";
export type Recipient = { person_id: string; channel_id?: string };

export type ComposeRequest = {
  text: string;
  mode: ComposeMode;
  recipients: Recipient[];
  /**
   * The owner-confirmed ledger. `source_hash` is sent back exactly as
   * /compose/ledger returned it (X2b m7): missing → 400, another text's → 400.
   */
  ledger?: { source_hash: string; claims: Claim[] };
  context?: string;
};

/**
 * One check on a render. `person_id` is NOT in the frozen contract; it is the
 * open point put to X2b for General mode's per-member matrix. Absent = the
 * check covers every recipient of the result.
 */
export type ComposeCheck = {
  id: string;
  metric: string;
  value: unknown;
  target: unknown;
  /** null = not measurable on this render. */
  pass: boolean | null;
  /** The op key or "ledger" the check belongs to (X2b). */
  key?: string;
  /** A hard check failing blocks the result. */
  hard?: boolean;
  person_id?: string | null;
};

/** A spec conflict the compiler resolved, in its words. */
export type SpecConflict = { rule: string; resolution: string };

export type ComposeResult = {
  /** Recipients whose specs hashed alike share ONE render. */
  person_ids: string[];
  channel_id: string | null;
  /** null when the render was refused (e.g. profile wording reached the text). */
  text: string | null;
  /** null when no spec was compiled (a refused recipient). */
  spec_hash: string | null;
  ops: { key: string; instruction: string }[];
  dropped: unknown[];
  checks: ComposeCheck[];
  repaired: boolean;
  /**
   * Codes (X2b checks.py / compose.py): blocked · over_budget · numbers_dropped
   * · … · check_failed:<id> · refused · member_unmet:<person_id>.
   */
  flags: string[];
  missing_must: string[];
  missing_may_demote?: string[];
  conflicts?: SpecConflict[];
  /** false = the render failed or was refused; `error` says why. */
  success?: boolean;
  error?: string | null;
  /** translation_log rows, one per person (kind compose_draft — never sent). */
  log_ids?: string[];
  /** General only: how each slider was merged, and which are laid out as both blocks. */
  merge?: { rules: Record<string, string>; layout: string[] };
  /** General only: each member's own checks against the one text. */
  member_checks?: Record<string, ComposeCheck[]>;
};

/** Version × claim: per ledger claim, whether each result kept it (null = no text). */
export type ClaimPresence = { claim_id: string; tier: ClaimTier; present: (boolean | null)[] };

export type ComposeResponse = {
  mode: ComposeMode;
  escalated: boolean;
  escalation_reason: string | null;
  ledger: { claims: Claim[]; source_hash?: string; partial?: boolean; confirmed?: boolean };
  results: ComposeResult[];
  /** Rows in ledger order; `present` in results order. */
  matrix?: ClaimPresence[];
};

// ── Self-service form (build contract r2 §2) ────────────────────────────────

/**
 * One catalogue as a picker needs it. `reviewed: null` = the server did not
 * say (no languages route): the picker then treats it as unreviewed. `label`
 * is optional — the picker names a bare code itself.
 */
export type SelfformLanguage = { code: string; label?: string; reviewed: boolean | null; note: string };

/**
 * The server's own limits (review m6), read from the languages route — never
 * copied into the UI: the import's byte cap and how long an issued form can
 * be imported.
 */
export type SelfformLimits = { max_bytes: number; expires_days: number };

/** GET /selfform/languages: the picker's list and the limits. */
export type SelfformInfo = { languages: SelfformLanguage[] } & Partial<SelfformLimits>;

/**
 * One privacy notice's state (GET /notices, peer.notices.notice_state). While
 * a notice is not approved, an instrument carrying it is not issued to a real
 * person (409 `notice_paused`); a test person (scope synthetic) is exempt. An
 * approved notice still refuses a language whose text is not the approved one
 * (409 `notice_language`). `selfform` is the per-person form, `selfform_blank`
 * the blank one.
 */
export type NoticeState = {
  key: "selfform" | "selfform_blank" | "survey_v1" | "record" | string;
  version: string | null;
  status: "draft_lawyer" | "approved" | string;
  states_abroad: string[];
  guarantee: string | null;
  sendable_to_real_persons: boolean;
  /** Why it is paused, in the server's words; null when sendable. */
  reason: string | null;
};

/** A downloaded form: the HTML and the file name the server gave it. */
export type SelfformFile = { blob: Blob; filename: string };

/** What `owner_sender` may lack (peer.sender.SENDER_GAPS): `name` = no full name. */
export type SenderGap = "name" | "email" | "hat" | "role" | "company";

/**
 * GET /selfform/sender (owner level, peer.sender.owner_sender): what the
 * download dialog pre-fills, from the owner's own data — `sender` is his full
 * name ({sender}, in every sentence), `responsible` "<name>, <role>, <company>"
 * of the hat that speaks to the person (the notice's "Responsible:" line,
 * once), `email` that hat's email; `missing` names what okuro does not know yet.
 */
export type SelfformSender = {
  sender: string;
  responsible: string;
  email: string | null;
  name: string | null;
  role: string | null;
  company: string | null;
  hat: { id: string; label: string; context: string } | null;
  via: string;
  missing: SenderGap[];
};

/**
 * How the import found the person (r2 B1, M6):
 *   form                a per-person form: the row issued at download names them
 *   new                 a blank form: nobody matches, a person is created
 *   email_unverified    a blank form matched a stored email the respondent TYPED —
 *                       the apply needs the owner's explicit confirm
 *   possible_duplicate  a blank form: a new person, same name as someone stored
 */
export type SelfformMatch = "form" | "new" | "email_unverified" | "possible_duplicate";

/** A blank form's email: the one typed into the form and the one stored on the matched person. */
export type SelfformEmail = { payload: string | null; stored: string | null; verified: boolean; mismatch: boolean };

export type SelfformValueRef = { value: unknown; source: ProfileSource; writer: string | null };

/**
 * What a written value does today (r2 M1, from the allowlist at import time):
 * `kept_no_effect_yet` = the slider's pole is not active, so it is kept and
 * changes nothing yet.
 */
export type SelfformEffect = "active" | "kept_no_effect_yet" | "no_instruction" | "routing" | "fixed_line" | "cleared";

/** One key the apply writes: stored → new. `new: null` = a stated clear (access-needs withdrawal). */
export type SelfformChange = {
  key: string;
  kind: "slider" | "practical";
  old: SelfformValueRef | null;
  new: unknown;
  /** `unchanged` = the same value is already stored as stated. */
  change: "set" | "unchanged" | "clear";
  effect: SelfformEffect | string;
  /** The weaker source this value replaces (your view, observed), or null. */
  replaces: ProfileSource | null;
};

/** A key `encode_value` refused (r2 M7), with the server's reason in words. */
/**
 * A key the import refused (r2 M7, review m8): a stable `code` (unknown_key ·
 * invalid_value · not_asked · existing_person · consent_missing ·
 * consent_mismatch · cross_rule · invalid_email) and the server's plain
 * `message`. `reason` is the older server's raw wording.
 */
export type SelfformRefusal = { key: string; code?: string; message?: string; reason?: string };

/** r2 M3: ≥ 10 of 14 "Either is fine" (`either`), or filled in under 90 s (`fast`). */
export type SelfformLowInfo = {
  flag: boolean;
  reasons: string[];
  either: number;
  answered: number;
  of: number;
  seconds: number | null;
};

/** Access needs in the file (r2 M5, M6): given, taken, or a withdrawal of earlier ones. */
export type SelfformAccessView = {
  given: boolean;
  accepted: boolean;
  withdraw: boolean;
  withdraw_lenses: string[];
  /** History rows a withdrawal redacts. */
  history_rows: number;
};

/** The import's plan: the dry-run shows it, the apply writes exactly it. */
export type SelfformView = {
  mode: "per_person" | "blank";
  row_id: string | null;
  response_id: string;
  lang: string;
  match: SelfformMatch;
  /** The person written to — for `new`, the id the apply creates. */
  person_id: string;
  display_name: string;
  created: boolean;
  /** `possible_duplicate`: the stored person with the same name. */
  possible_duplicate_of: string | null;
  email: SelfformEmail | null;
  /** The apply must carry `confirm_email_match` (an unverified email match). */
  needs_confirm: boolean;
  /**
   * The plan's digest (review M2): who, what and what it replaces. The apply
   * sends it back as `?plan=`; without it 400 `plan_required`, and 409
   * `plan_changed` when what the server would write is no longer the plan
   * the owner reviewed.
   */
  plan: string;
  changes: SelfformChange[];
  refused: SelfformRefusal[];
  kept_no_effect_yet: string[];
  low_information: SelfformLowInfo | null;
  access: SelfformAccessView | null;
  /**
   * Things the apply writes but the owner should look at (review m2), e.g.
   * `stored_formats_conflict`: new access needs contradict formats stored
   * earlier. `message` is the server's sentence.
   */
  warnings?: { code: string; message: string }[];
};

export type SelfformDryRun = SelfformView & { dry_run: true };

/** `outcomes`: per key, what the store did — written · unchanged · cleared. */
export type SelfformApplied = SelfformView & {
  dry_run: false;
  outcomes: Record<string, string>;
  redacted_history: number;
};

/** `filename="a.html"` / `filename*=UTF-8''a.html` → a bare, safe file name; null otherwise. */
export function dispositionFilename(header: string | null | undefined): string | null {
  if (!header) return null;
  const star = /filename\*\s*=\s*(?:UTF-8|utf-8)''([^;]+)/.exec(header);
  const plain = /filename\s*=\s*"?([^";]+)"?/.exec(header);
  let name = star?.[1] ?? plain?.[1];
  if (!name) return null;
  try {
    name = decodeURIComponent(name.trim());
  } catch {
    return null;
  }
  // A name only — no path, nothing a download attribute would mangle.
  return /^[\w.-]+$/.test(name) ? name : null;
}

/** The sentence of an error body: `detail` as a string, or its `message`. */
function detailMessage(body: unknown): string | null {
  const inner = (body as { detail?: unknown } | null)?.detail;
  if (typeof inner === "string") return inner;
  if (inner && typeof inner === "object" && typeof (inner as { message?: unknown }).message === "string") {
    return (inner as { message: string }).message;
  }
  return null;
}

/**
 * POST a route that answers a FILE (r2 m1: a download issues a row, so it is
 * a POST). The bearer travels in the header — never `?token=`, which the
 * middleware accepts and which then sits in history and logs.
 */
async function postFile(endpoint: string, fallbackName: string, body?: unknown): Promise<SelfformFile> {
  const send = async (token: string) =>
    fetch(endpoint, {
      method: "POST",
      headers: { Authorization: `Bearer ${token}`, ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  let res = await send(await getToken());
  if (res.status === 401) res = await send(await getToken(true));
  if (!res.ok) {
    let body: unknown;
    try {
      body = await res.json();
    } catch {
      body = undefined;
    }
    throw new ApiError(detailMessage(body) ?? res.statusText, res.status, body);
  }
  return { blob: await res.blob(), filename: dispositionFilename(res.headers.get("Content-Disposition")) ?? fallbackName };
}

/** `allow_unreviewed` only when the owner said so; `sender` only when typed (blank = the owner's name). */
const downloadQuery = (lang: string, allowUnreviewed: boolean, sender?: string) =>
  queryString({ lang, allow_unreviewed: allowUnreviewed ? "true" : undefined, sender: sender?.trim() || undefined });

/** `person_id`: imported from that person's Profile — a file for anyone else is refused (409). */
/**
 * `person_id`: at the check, the person the dialog was opened for (a file for
 * anyone else is refused); at the apply, the person the reviewed plan writes
 * to. `plan`: the reviewed plan's digest (review M2).
 */
export type SelfformImportOptions = { personId?: string; confirmEmailMatch?: boolean; plan?: string };
const importQuery = (dryRun: boolean, o: SelfformImportOptions) =>
  queryString({
    dry_run: dryRun ? "1" : undefined,
    confirm_email_match: o.confirmEmailMatch ? "1" : undefined,
    person_id: o.personId,
    plan: o.plan,
  });

/** A download's body: the contact and the Responsible line travel here, never in the URL. */
const issueBody = (contact: string, responsible: string) =>
  responsible.trim() ? { contact: contact.trim(), responsible: responsible.trim() } : { contact: contact.trim() };

// ── Client ──────────────────────────────────────────────────────────────────


export const profileV2Api = {
  meta: () => api<ProfileMeta>(`${BASE}/profile/meta`),
  allowlist: () => api<Allowlist>(`${BASE}/profile/allowlist`),
  /**
   * OWNER LEVEL (frozen shapes v1 §5.3): a person's values with source,
   * writer, origin and held_out are never served to agents, so the read is the
   * owner route and needs an owner session (403 `owner_session_required`
   * otherwise). The write below carries the same session cookie.
   */
  get: (personId: string, lens = "all") =>
    api<OwnerProfile>(`${BASE}/owner/persons/${enc(personId)}/profile?lens=${enc(lens)}`),
  put: (personId: string, body: ProfileWrite) =>
    api<Profile>(`${BASE}/persons/${enc(personId)}/profile`, json("PUT", body)),
  ledger: (text: string) => api<Ledger>(`${BASE}/compose/ledger`, json("POST", { text })),
  compose: (body: ComposeRequest) => api<ComposeResponse>(`${BASE}/compose`, json("POST", body)),

  // self-service form (r2 §2)
  /** Every privacy notice and whether it may be sent (open: no person data). */
  notices: () => api<{ notices: NoticeState[] }>(`${BASE}/notices`),
  selfformLanguages: () => api<SelfformInfo>(`${BASE}/selfform/languages`),
  /** OWNER LEVEL: the dialog's defaults — the sender line and the contact email (null = a blank form). */
  selfformSender: (personId: string | null) =>
    api<SelfformSender>(`${BASE}/selfform/sender${personId ? `?person_id=${enc(personId)}` : ""}`),
  /**
   * A per-person form: issues the row the file carries (by id, never by token).
   * `contact` is the email the form's notice names: it travels in the body,
   * never the URL (a URL sits in logs and history), and is kept only in the file.
   */
  selfformDownload: (
    personId: string,
    lang: string,
    allowUnreviewed: boolean,
    sender: string | undefined,
    contact: string,
    responsible = "",
  ) =>
    postFile(
      `${BASE}/persons/${enc(personId)}/selfform.html${downloadQuery(lang, allowUnreviewed, sender)}`,
      `okuro-profile-${lang}.html`,
      issueBody(contact, responsible),
    ),
  /** A blank form: no row at download (r2 B1) — one file may go to many people. */
  selfformBlank: (lang: string, allowUnreviewed: boolean, sender: string | undefined, contact: string, responsible = "") =>
    postFile(
      `${BASE}/selfform/blank.html${downloadQuery(lang, allowUnreviewed, sender)}`,
      `okuro-profile-blank-${lang}.html`,
      issueBody(contact, responsible),
    ),
  /** The returned file, as-is; nothing is written. */
  selfformDryRun: (payload: unknown, o: SelfformImportOptions = {}) =>
    api<SelfformDryRun>(`${BASE}/selfform/import${importQuery(true, o)}`, json("POST", payload)),
  /** `confirmEmailMatch`: the owner confirmed an unverified email match (r2 M6). */
  selfformApply: (payload: unknown, o: SelfformImportOptions = {}) =>
    api<SelfformApplied>(`${BASE}/selfform/import${importQuery(false, o)}`, json("POST", payload)),
};

/**
 * A server without the v2 routes answers 404 (not mounted) or 501. On the meta
 * or compose routes that is "not available yet", not an error — PEOPLE-NG keeps
 * working without them.
 */
export function routeMissing(err: unknown): boolean {
  return err instanceof ApiError && (err.status === 404 || err.status === 501);
}
