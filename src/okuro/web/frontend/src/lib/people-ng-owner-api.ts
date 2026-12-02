/**
 * PEOPLE-NG OWNER LEVEL — the owner session and the owner-only reads under
 * /api/people-ng/owner/* (frozen shapes v1, 7552de1b §4–§5.3, §5.7).
 *
 * THE TYPES MIRROR THE FROZEN SHAPES field for field. They are the only copy
 * on this side: a page that needs an owner shape imports it from here.
 *
 * TWO LEVELS, ONE BEARER. The browser holds the same global bearer as every
 * agent, so without an owner session it sees exactly the agent level
 * (`people-ng-api.ts`). The owner level is served only to a request that also
 * carries the HttpOnly `okuro_owner` cookie, which `fetch` sends on its own
 * (same-origin default credentials, `lib/api.ts`); this file never reads or
 * sets it. Without the cookie every owner route answers 403
 * `owner_session_required` — never 401, which `api()` would retry with a
 * token refresh.
 *
 * The owner profile read is `profileV2Api.get` (one client for the
 * configurator); this file defines its shape, `OwnerProfile`.
 *
 * Every query built on these routes keeps its key under
 * `[PEOPLE_NG_KEY, "owner", …]`, so locking purges all of it at once.
 */

import { ApiError, api } from "./api";
// A pin returns B2's person_activity row (§5.5); its one client type is B4's.
import type { Activity } from "./people-ng-capture-api";
import {
  json,
  queryString,
  type Channel,
  type CommNeeds,
  type Contact,
  type HatRef,
  type OwnerHat,
  type Person360,
  type Relation,
  type RelationTypeEnum,
  type Resolution,
  type RoleMap,
  type Scope,
  type TimelineItem,
} from "./people-ng-api";
import type {
  PracticalKey,
  PracticalStored,
  Profile,
  ProfileValue,
  SliderState,
} from "./profile-v2-api";

const BASE = "/api/people-ng/owner";
const enc = encodeURIComponent;

// ── Session (§5.2) ──────────────────────────────────────────────────────────

export type OwnerSession = {
  unlocked: boolean;
  /** ISO 8601 UTC; null while locked. The TTL slides on every owner request. */
  expires_at: string | null;
  ttl_seconds: number;
  /** Printed verbatim: what the lock does and does not promise. */
  claim: string;
  /** Printed verbatim (contract r2 §2): the three known residuals. */
  residuals: string[];
};

/** The error codes this level answers with (§4); chosen by code, never by wording. */
export const OWNER_SESSION_REQUIRED = "owner_session_required";
export const OWNER_UNLOCK_REFUSED = "owner_unlock_refused";
export const OWNER_UNLOCK_RATE_LIMITED = "owner_unlock_rate_limited";
export const KEYRING_NOT_INITIALIZED = "keyring_not_initialized";

/**
 * A structured refusal's `detail` object (code, reason, retry_after_s,
 * session_id …), or {} — THE one parser for every PEOPLE-NG client (review m8).
 */
export function errorDetail(e: unknown): Record<string, unknown> {
  if (!(e instanceof ApiError)) return {};
  const inner = (e.details as { detail?: unknown } | null | undefined)?.detail;
  return inner && typeof inner === "object" ? (inner as Record<string, unknown>) : {};
}

/** A 403 that means "unlock first" — as opposed to every other refusal. */
export function isOwnerSessionRequired(e: unknown): boolean {
  return e instanceof ApiError && e.status === 403 && errorDetail(e).code === OWNER_SESSION_REQUIRED;
}

/** `retry_after_s` of a rate-limited unlock, or null. */
export function retryAfter(e: unknown): number | null {
  const d = errorDetail(e);
  return d.code === OWNER_UNLOCK_RATE_LIMITED && typeof d.retry_after_s === "number" ? d.retry_after_s : null;
}

/** The refusal's code (`detail.code`), or null. */
export function ownerErrorCode(e: unknown): string | null {
  const code = errorDetail(e).code;
  return typeof code === "string" ? code : null;
}

// ── Owner reads (§5.3) ──────────────────────────────────────────────────────

/**
 * Who wrote a value (B2 `origin_of`), decided on the server — never re-derived here.
 * `import`: an import trait the owner accepted (PEOPLE-PORT W2b, owner decision
 * ed15516e (3)) — its own origin, so peer.scope can treat it apart from `about`.
 */
export type Origin = "self" | "about" | "import" | "owner" | "agent" | "migrated" | "unknown";
export const ORIGINS: readonly Origin[] = ["self", "about", "import", "owner", "agent", "migrated", "unknown"];

export type ProfileCounts = {
  sliders_set: number;
  sliders_total: number;
  practical_set: number;
  by_origin: Record<Origin, number>;
  /** Values stored but held out of every render (N1 = B). */
  held_out: number;
  sources_count: number;
  last_survey_at: string | null;
  last_selfform_at: string | null;
  last_about_at: string | null;
};

export type LastTouch = { at: string; kind: "note" | "met" | "followup" | "delivery"; ref_id: string };

/** The Directory row at the owner level. Notes are searched server-side, never listed. */
export type OwnerRow = {
  id: string;
  display_name: string;
  hats: HatRef[];
  relation_type: RelationTypeEnum | null;
  scope: Scope;
  relation_to_user: string | null;
  organization: string | null;
  role: string | null;
  tags: string[];
  last_touch: LastTouch | null;
  profile: ProfileCounts;
  updated_at: string;
};

export type DatedHat = HatRef & { started_at: string | null; ended_at: string | null };

/** Where an accepted proposal lands (profession, function, seniority …). */
export type OwnerFact = {
  field_path: string;
  /** The proposal card's label for the path (B2 `sources._field_label`). */
  field_label?: string;
  value: unknown;
  /** The ledger class: self · public · owner · agent. */
  source_class: string;
  origin: Origin;
  /** Someone other than the person stated it and the owner applied it. */
  accepted?: boolean;
  at: string | null;
  /** A backfilled fact: "from before sources were tracked" (backend r7) — the server's words. */
  source_note?: string | null;
};

/** R1-D2 = B: the person's notes verbatim, or a pinned quote (≤300 chars, substring-checked server-side). */
export type InShortLine = {
  text: string;
  kind: "owner_line" | "pinned_quote";
  ref: { type: "person_note" | "activity"; id: string };
  quoted_from?: string;
  at: string | null;
};

export type Owner360 = {
  level: "owner";
  person: {
    id: string;
    display_name: string;
    organization: string | null;
    role: string | null;
    relation_type: RelationTypeEnum | null;
    relation_to_user: string | null;
    connection_types: string[];
    scope: Scope;
    tags: string[];
    notes: string | null;
    contact: Contact & Record<string, unknown>;
  };
  hats: DatedHat[];
  current_hat: HatRef | null;
  relations: Relation[];
  channels: Channel[];
  comm_needs: CommNeeds;
  profile: ProfileCounts;
  facts: OwnerFact[];
  in_short: InShortLine[];
  to_confirm: { proposals: number; relations: number };
  last_touch: LastTouch | null;
  /** Excludes kind "activity": those rows live in B4's ActivityPanel (B4-R9). */
  timeline: TimelineItem[];
  legacy: Person360["legacy"];
};

/** A v2 value as the owner sees it: who wrote it, and whether renders may use it. */
type Owned = { origin: Origin | null; held_out: boolean };
export type OwnerSliderState = SliderState & Owned;
export type OwnerProfileValue<V> = ProfileValue<V> & Owned;
/**
 * One topic line a text render can send (PEOPLE-PORT W1, review m1): built by
 * the translator's own scan targets and line builder (reader_view
 * render_disclosure). The prompt prints `  - {label}: {says}`, only for a topic
 * the text touches. `basis` "unknown" = the survey topic's "nothing known" line.
 */
export type TopicLine = { label: string; says: string; basis: string };
/** The render gates (cognitive_profile.RENDER_GATES). */
export type RenderSurface = "text" | "deck" | "prism" | "resonance";
/** Renders refuse while a v1 safety constraint stands that the surface cannot honour. */
export type RenderRefusal = { kinds: string[]; surfaces: RenderSurface[] };

/**
 * Where the role suggestions of a lens come from (PEOPLE-PORT W2a,
 * peer.crm.suggestion_origin), read from the suggestions themselves.
 * `hat_id` = the hat whose role class decides the lens (all hats: the primary
 * hat); `via` = that hat's class or title, or the person's own role.
 */
export type SuggestionFrom = {
  role: string | null;
  via: "class" | "title" | "person" | null;
  hat_id: string | null;
};

export type OwnerProfile = Omit<Profile, "sliders" | "practical"> & {
  sliders: Record<string, OwnerSliderState>;
  practical: { [K in PracticalKey]?: OwnerProfileValue<PracticalStored<K>> | null };
  /** Owner read only — never on an agent route, and not in the PUT answer. */
  topic_lines: TopicLine[];
  render_refusal: RenderRefusal | null;
  suggestion_from: SuggestionFrom;
};

/** One person's adapted texts (translate.translation_stats, over the record and its merged duplicates). */
export type MapActivity = { count: number; last_at: string | null };

/**
 * The map at the owner level: the RoleMap plus `activity` (PEOPLE-PORT W4),
 * owner level only — the agent map never carries it. A person with no adapted
 * text is absent.
 */
export type OwnerMap = RoleMap & { level: "owner"; activity: Record<string, MapActivity> };

// ── MAP › People: the saved arrangement (GET/PUT /api/people/layout, owner level) ──

export type LayoutPoint = { x: number; y: number };

/**
 * A circle = a target group with geometry (the server's `GraphGroupIn`, field
 * for field). `center` is in CENTRE coordinates; `memberIds` are bare person ids.
 */
export type LayoutCircle = {
  id: string;
  name: string;
  memberIds: string[];
  center?: LayoutPoint;
  radius?: number;
  geomVersion?: number;
  /**
   * Read only, from the server: a company or role-class audience takes its
   * members from affiliations, so the map never changes them (W4 review M3).
   */
  membersDerived?: boolean;
};

/**
 * The People view's arrangement. `positions` is keyed by BARE person ids — the
 * v1 People page's keys, so an arrangement it stored returns — and holds the
 * top-left of a 96-px node, as v1 wrote it (people-map.ts converts).
 */
export type PeopleLayout = {
  positions: Record<string, LayoutPoint>;
  groups: LayoutCircle[];
  settings: { connectionStyle?: string };
  /** null = never written. The server stamps it on every PUT. */
  saved_at: string | null;
  /**
   * The stored document's identity (a hash the server computes from the
   * store, so every writer moves it). A PUT sends it back as `baseRevision`
   * and is refused 409 stale_layout when the store moved since (W4 review M2).
   */
  revision: string;
};

export type PeopleLayoutWrite = Pick<PeopleLayout, "positions" | "groups">;

// ── Memory links (§5.7 = B1 plan §2.5) ──────────────────────────────────────

export type MemoryLink = {
  ref: string;
  kind: "memory" | "artifact" | "note";
  title: string;
  date: string | null;
  project: string | null;
  match: "full_name" | "first_name_hat" | "first_name_only";
  shared_by?: number;
  url: string;
  /** Whether the owner endorsed it (okuro.sense.provenance). */
  authority?: "owner_decision" | "agent_proposal" | "evidence" | "unverified" | null;
  /** His words when endorsed. */
  owner_quote?: string | null;
  /** Whether his words were found in his own messages (migration 291). */
  quote_status?: "unchecked" | "found" | "not_found" | null;
};

export type MemoryLinks = {
  person_id: string;
  /** "private_scope": gate step 1 — every list is empty and the section is not shown. */
  section: "shown" | "private_scope";
  links: MemoryLink[];
  /** A first name shared by ≥2 persons: shown, never linked. */
  possible: MemoryLink[];
  held: { private_context: number; not_allowed_project: number; dismissed: number };
  /** Only with reveal=true: the private-context items. */
  revealed: MemoryLink[];
};

export type MemoryPrefs = { allow_projects: string[]; deny_projects: string[]; dismissed: string[] };

// ── Older profile sources (PEOPLE-PORT W2b, owner decision ed15516e (2)) ──────

/**
 * One applied ledger row behind a v1 column (GET /persons/{id}/sources): the
 * retired People page's per-person source list. Grouped on this side by
 * (source_type, source_ref) — the removable unit.
 */
export type LedgerSource = {
  id: string;
  source_type: string;
  source_ref: string | null;
  field_path: string;
  extracted_value: unknown;
  confidence: number;
  applied: number | boolean;
  superseded_by: string | null;
  created_at: string;
  writer: string | null;
  rejected_at: string | null;
};

/**
 * DELETE /api/people/{id}/sources: the group's rows are gone, these fields
 * were rebuilt. On an import's group (`imp:<id>`) it is the COMPLETE undo:
 * the accepted facts revert, and each v2 value still governed by the import
 * goes back to what it replaced (`values_restored`) or, when it replaced
 * nothing, is cleared (`values_cleared`), as "profile_v2.<lens>.<key>".
 * Values changed since and pending items stay; 404 when nothing is left.
 */
/** DELETE /api/people/{id}/sources — every key always sent (pin: tests/contracts/people_sources_delete.json). */
export type SourceRemoved = {
  removed_rows: number;
  fields_reverted: string[];
  values_cleared: string[];
  values_restored: string[];
};

type ScopeCell = { rows: number; persons: number };
/** COUNTS ONLY (GET /legacy-sources/counts): no name, id, value or ref. */
export type LegacySourceCounts = {
  level: "owner";
  by_source_type: {
    source_type: string;
    source_class: string;
    /** Its v1 writer is retired (eml, notes, pdf, preset). */
    retired_writer: boolean;
    rows: number;
    persons: number;
    by_scope: { professional: ScopeCell; private: ScopeCell; synthetic: ScopeCell };
  }[];
  totals: { rows: number; persons: number; by_scope: { professional: number; private: number; synthetic: number } };
  retired_writer_types: string[];
};

// ── Client ──────────────────────────────────────────────────────────────────


export const ownerApi = {
  status: () => api<OwnerSession>(`${BASE}/status`),
  unlock: (secret: string) => api<OwnerSession>(`${BASE}/unlock`, json("POST", { secret })),
  lock: () => api<OwnerSession>(`${BASE}/lock`, json("POST")),

  persons: (q?: string) =>
    api<{ level: "owner"; people: OwnerRow[] }>(`${BASE}/persons${queryString({ q })}`),
  person360: (personId: string) => api<Owner360>(`${BASE}/persons/${enc(personId)}/360`),
  exportPerson: (personId: string) => api<unknown>(`${BASE}/persons/${enc(personId)}/export`),
  ownerHats: () => api<{ hats: OwnerHat[] }>(`${BASE}/owner-hats`),
  channels: (filter: { person_id?: string; owner_hat_id?: string; status?: string } = {}) =>
    api<{ channels: Channel[] }>(`${BASE}/channels${queryString(filter)}`),
  relations: (personId?: string) =>
    api<{ relations: Relation[] }>(`${BASE}/relations${queryString({ person_id: personId })}`),
  resolve: (channelId: string) => api<Resolution>(`${BASE}/channels/${enc(channelId)}/resolve`),
  map: (actAs?: string | null) => api<OwnerMap>(`${BASE}/map${queryString({ act_as: actAs ?? undefined })}`),
  /** MAP › People's saved arrangement (the v1 route, owner level). */
  layout: () => api<PeopleLayout>("/api/people/layout"),
  /**
   * Replace the whole arrangement (write level). `keepalive` lets the request
   * outlive the page — the pagehide flush. No settings are sent: the stored
   * connection style is kept, and the server stamps saved_at itself.
   */
  putLayout: (doc: PeopleLayoutWrite, opts: { keepalive?: boolean; baseRevision?: string | null } = {}) =>
    api<{ ok: boolean; positions: number; groups: number; saved_at: string | null; revision: string }>(
      "/api/people/layout",
      {
        ...json("PUT", {
          positions: doc.positions,
          groups: doc.groups.map(({ membersDerived: _derived, ...g }) => g),
          ...(opts.baseRevision ? { baseRevision: opts.baseRevision } : {}),
        }),
        ...(opts.keepalive ? { keepalive: true } : {}),
      },
    ),

  memoryLinks: (personId: string, reveal = false) =>
    api<MemoryLinks>(
      `${BASE}/persons/${enc(personId)}/memory-links${queryString({ reveal: reveal ? "true" : undefined })}`,
    ),
  memorySnippet: (personId: string, ref: string, reveal = false) =>
    api<{ ref: string; snippet: string }>(
      `${BASE}/persons/${enc(personId)}/memory-links/${enc(ref)}/snippet${queryString({ reveal: reveal ? "true" : undefined })}`,
    ),
  pinQuote: (personId: string, body: { ref: string; quote: string; reveal_ack?: boolean }) =>
    api<{ activity: Activity }>(`${BASE}/persons/${enc(personId)}/memory-links/pin`, json("POST", body)),
  dismissLink: (personId: string, ref: string) =>
    api<{ prefs: MemoryPrefs }>(`${BASE}/persons/${enc(personId)}/memory-links/dismiss`, json("POST", { ref })),
  memoryPrefs: (personId: string) => api<MemoryPrefs>(`${BASE}/persons/${enc(personId)}/memory-prefs`),
  /** Allow ONE project for this person, server side: the deny list and the dismissals are untouched (B1, review M3). */
  allowMemoryProject: (personId: string, project: string) =>
    api<MemoryPrefs>(`${BASE}/persons/${enc(personId)}/memory-prefs`, json("PATCH", { allow_project: project })),
  undismissLink: (personId: string, ref: string) =>
    api<MemoryPrefs>(`${BASE}/persons/${enc(personId)}/memory-prefs/dismissed/${enc(ref)}`, json("DELETE")),

  /** The applied ledger rows behind the person's v1 columns (owner level). */
  sources: (personId: string) =>
    api<{ sources: LedgerSource[] }>(`${BASE}/persons/${enc(personId)}/sources${queryString({ applied_only: "true" })}`),
  /**
   * Remove one source group and revert the fields it set (the v1 route, write
   * level: the owner session is required and recorded as the writer).
   */
  removeSource: (personId: string, group: { source_type: string; source_ref: string | null }) =>
    api<SourceRemoved>(`/api/people/${enc(personId)}/sources`, json("DELETE", group)),
  legacySourceCounts: () => api<LegacySourceCounts>(`${BASE}/legacy-sources/counts`),
};
