/**
 * PEOPLE-NG API client — /api/people-ng/*.
 *
 * THE TYPES MIRROR THE FROZEN CONTRACT (okuro-people-ng PLAN v2 §4) field for
 * field, nullable where the contract writes `|null`. They are the only copy on
 * this side: a page that needs a shape imports it from here, never retypes it.
 *
 * Separate from people-api.ts and crm-api.ts on purpose — it maps to its own
 * router, so the old PEOPLE leaf and its surfaces are never touched.
 *
 * Glossary (PLAN v2 §1), the words the UI uses:
 *   Hat                  a person's role at a company (affiliations)
 *   Owner hat            one of the owner's own roles
 *   Relation             typed edge between two third-party persons
 *   Channel              owner hat × person (× their hat, or private capacity)
 *                        × purpose/project
 *   Communication needs  modality access/preference + time budget
 */

import { api, apiBlob } from "./api";
import type { ProfileCounts } from "./people-ng-owner-api";

const BASE = "/api/people-ng";
const enc = encodeURIComponent;

// ── Shapes (§4, frozen) ─────────────────────────────────────────────────────

export type OwnerHatContext = "work" | "private" | "civic";
export type ActiveOrPast = "active" | "past";

export type OwnerHat = {
  id: string;
  label: string;
  company_id: string | null;
  company_name: string | null;
  role: string | null;
  role_class: string | null;
  context: OwnerHatContext;
  is_default: boolean;
  status: ActiveOrPast;
  valid_from: string | null;
  valid_to: string | null;
  notes: string | null;
  /** The email the owner uses in this hat (migration 294) — owner level, like notes. */
  email: string | null;
};

export type PersonRef = { id: string; display_name: string };

export type HatRef = {
  id: string;
  company_id: string;
  company_name: string;
  role: string | null;
  role_class: string | null;
  status: string;
  is_primary: boolean;
};

/**
 * The list holds canonical AND inverse keys; `inverse` names the other
 * direction (null for a symmetric type). On a channel the OWNER is always
 * side A, so "I am <label_b>" is said by sending `inverse` instead of `key`.
 */
export type RelationType = {
  key: string;
  label_a: string;
  label_b: string;
  category: string;
  symmetric: boolean;
  inverse: string | null;
};

export type Relation = {
  id: string;
  person_a: PersonRef;
  hat_a: HatRef | null;
  person_b: PersonRef;
  hat_b: HatRef | null;
  type: string;
  label_a: string;
  label_b: string;
  status: ActiveOrPast;
  valid_from: string | null;
  valid_to: string | null;
  notes: string | null;
  source: string;
};

export type Capacity = "hat" | "private";
export type Register = "formal" | "neutral" | "informal";
export type ChannelStatus = "active" | "archived";

export type Channel = {
  id: string;
  owner_hat: OwnerHat;
  person: PersonRef;
  hat: HatRef | null;
  capacity: Capacity;
  /** The owner is always side A of this type. */
  relation_type: string | null;
  label: string;
  purpose_kind: string;
  purpose: string | null;
  project_slug: string | null;
  brand_company_id: string | null;
  language: string | null;
  register: Register | null;
  status: ChannelStatus;
};

export type BrandRule = "override" | "customer_side" | "internal" | "own_offer" | "none";
export type WarningKind =
  | "dual_hat"
  | "governance"
  | "archived"
  | "no_profile"
  | "hat_missing"
  | "legacy_conflict"
  | "no_allowed_container";

export type RoleRequirements = {
  role_class: string;
  decides: string;
  information_need: string;
  cadence: string;
  format: string;
  rights_note: string;
};

/**
 * The SENDER side (PEOPLE-PORT W3b, peer/sender.py): the owner hat's role
 * class — or the channel's relation, which outranks it — as one protective
 * line the render keeps. `line` null = the class has none defined.
 */
export type SenderStance = {
  role_class: string;
  line: string | null;
  /** The register default; it applies only on a channel without a relation. */
  register: Register | null;
  /** "relation <key>" or "your hat's role class". */
  via: string;
};

export type Resolution = {
  channel: Channel;
  sender: {
    owner_hat_id: string;
    label: string;
    company_name: string | null;
    role: string | null;
  };
  recipient: { person: PersonRef; hat: HatRef | null; capacity: Capacity };
  relation_label: string | null;
  lens_key: string | null;
  brand: {
    brand_id: string | null;
    company_id: string | null;
    company_name: string | null;
    rule: BrandRule;
  };
  role_requirements: RoleRequirements | null;
  /** null: private, or no role class and no governing relation (the why says which). */
  sender_stance: SenderStance | null;
  register: Register;
  language: string | null;
  modality: {
    /** null when every container is prohibited (warning no_allowed_container). */
    container: string | null;
    reasons: string[];
    alternatives: string[];
    tolerance: number | null;
  };
  /**
   * Owner route only: B2's ProfileCounts (the v1 observed_axes block is gone,
   * r1 §9). The agent resolve carries no profile at all (B1, 4dc5a5e8b).
   */
  profile?: ProfileCounts;
  warnings: { kind: WarningKind; message: string }[];
  why: string[];
};

export type Usage = "required" | "prohibited" | "preferred";
export type Basis = "self_stated" | "owner_observed" | "proposal";

export type ModalityNeed = {
  modality: string;
  usage: Usage;
  rank: number | null;
  basis: Basis;
  source: string | null;
};

export type CommNeeds = {
  modalities: ModalityNeed[];
  time_budget_minutes: number | null;
  canonical_form: string | null;
  tolerance: number | null;
};

/** What PUT /persons/{id}/comm-needs takes: CommNeeds without tolerance. */
export type CommNeedsInput = Omit<CommNeeds, "tolerance">;

export type TimelineKind =
  | "delivery"
  | "translation"
  | "survey"
  | "source"
  | "note"
  | "resonance"
  | "sparring"
  | "engagement"
  | "connection"
  // frozen shapes v1 §5.3 (K-P1): a recorded change, a survey about them, a merge
  | "change"
  | "survey_about"
  // polish 2026-11-23: an interview session is named by its mode (person360, survey_about.mode_of)
  | "interview_about"
  | "merge"
  // PEOPLE-PORT W4 (M5): "translation" is exactly an ADAPTED text (what MAP's
  // badge counts); a failed render or a COMPOSE draft is this one.
  | "translation_other";

export type TimelineItem = {
  at: string;
  kind: TimelineKind;
  title: string;
  ref_type: string;
  ref_id: string;
  /** Who wrote it (B2 `origin_of`), on the kinds that have a writer. */
  origin?: string;
};

/**
 * persons.contact — a FIXED key set (contract v2.1); PUT rejects any other key.
 * `other` holds whatever does not fit the named keys, as label/value pairs.
 */
export const CONTACT_KEYS = ["email", "phone", "mobile", "linkedin", "website", "address"] as const;
export type ContactKey = (typeof CONTACT_KEYS)[number];
export type ContactOther = { label: string; value: string };
export type Contact = Partial<Record<ContactKey, string | null>> & { other?: ContactOther[] };

export type Person360 = {
  person: {
    id: string;
    display_name: string;
    organization: string | null;
    role: string | null;
    relation_type: string | null;
    tags: string[];
    notes: string | null;
    /** Typed loosely on read: a row written before v2.1 may carry legacy keys. */
    contact: Record<string, unknown>;
  };
  hats: HatRef[];
  relations: Relation[];
  channels: Channel[];
  comm_needs: CommNeeds;
  profile: {
    observed_axes: number;
    total_axes: number;
    sources_count: number;
    last_survey_at: string | null;
  };
  timeline: TimelineItem[];
  legacy: {
    connections: {
      id: string;
      connection_type: string;
      context: string | null;
      company_id: string | null;
    }[];
    engagements: {
      id: string;
      project_slug: string;
      affiliation_id: string | null;
      company_id: string | null;
    }[];
  };
};

// ── Agent level (frozen shapes v1 §5.1) ────────────────────────────────────
//
// What every agent — and the owner's browser before an unlock — is served.
// Never notes, persons.role, relation_to_user, organization, tags, contact,
// values, sources, writers or confidences (G1). The owner level is in
// `people-ng-owner-api.ts`.

/** persons.relation_type — the DB CHECK enum (001_core.sql:92); never relation_to_user prose. */
export type RelationTypeEnum = "colleague" | "friend" | "family" | "professional" | "acquaintance" | "other";
/** The relation-to-you words, in picker order — the one list (review m8). */
export const RELATION_TYPES: readonly RelationTypeEnum[] = ["professional", "colleague", "acquaintance", "friend", "family", "other"];

/** B2 `scope()`: synthetic wins, then private (family / friend / partner), else professional. */
export type Scope = "professional" | "private" | "synthetic";

export type AgentOwnerHat = Omit<OwnerHat, "notes" | "email">;
export type AgentRelation = Omit<Relation, "notes" | "source">;
export type AgentChannel = Omit<Channel, "purpose" | "owner_hat"> & { owner_hat: AgentOwnerHat };

export type AgentPerson = {
  level: "agent";
  id: string;
  display_name: string;
  /** ACTIVE hats only, primary first (D-B1-2). */
  hats: HatRef[];
  relation_type: RelationTypeEnum | null;
  /** Known connection types, free text reduced to "other". */
  connection_types: string[];
  scope: Scope;
};

/**
 * The resolution at the agent level (frozen shapes §5.1, B1): the channel
 * without its purpose, and only the chosen container — the reasons,
 * alternatives and tolerance are built from v2 values, so they are owner level.
 */
export type AgentResolve = Omit<Resolution, "channel" | "modality"> & {
  channel: AgentChannel;
  modality: Pick<Resolution["modality"], "container"> & Partial<Omit<Resolution["modality"], "container">>;
};

/** L1 = A: no profile words, no values at this level. */
export type Agent360 = {
  level: "agent";
  person: AgentPerson;
  relations: AgentRelation[];
  channels: AgentChannel[];
};

/**
 * A map / Directory row at the agent level — frozen shapes v1 §5.1
 * `AgentMapRow`. ALL active hats, primary first (D-B1-2): "No hat recorded"
 * only when there is none (todo 8b447de7). The v1 `observed_axes` count and
 * `primary_hat` are gone (r1 §9).
 */
export type MapPerson = {
  id: string;
  display_name: string;
  hats: HatRef[];
  relation_type: RelationTypeEnum | null;
  scope: Scope;
};

export type MapChannel = {
  id: string;
  owner_hat_id: string;
  person_id: string;
  hat_id: string | null;
  label: string;
  purpose_kind: string;
  brand_company_id: string | null;
  status: string;
};

export type MapRelation = {
  id: string;
  person_a: string;
  person_b: string;
  hat_a: string | null;
  hat_b: string | null;
  type: string;
  label_a: string;
  label_b: string;
};

export type MapFlag = { person_id: string; kind: "dual_hat"; hat_ids: string[] };

export type RoleMap = {
  owner: { display_name: string };
  hats: OwnerHat[];
  persons: MapPerson[];
  channels: MapChannel[];
  relations: MapRelation[];
  flags: MapFlag[];
};

/** What both levels' maps share: the map view renders this, never a hat's notes. */
export type MapCore = Omit<RoleMap, "hats"> & { hats: AgentOwnerHat[] };

/** The map at the agent level (frozen shapes §5.1 AgentMap): owner hats without notes. */
export type AgentMap = MapCore & { level: "agent" };

// ── Request bodies ──────────────────────────────────────────────────────────

export type OwnerHatInput = {
  label: string;
  company_id?: string | null;
  role?: string | null;
  role_class?: string | null;
  context?: OwnerHatContext;
  is_default?: boolean;
  valid_from?: string | null;
  notes?: string | null;
  email?: string | null;
};
/** PUT is partial and may also move status / valid_to. */
export type OwnerHatPatch = Partial<OwnerHatInput> & {
  status?: ActiveOrPast;
  valid_to?: string | null;
};

export type RelationInput = {
  person_a: string;
  hat_a?: string | null;
  person_b: string;
  hat_b?: string | null;
  type: string;
  valid_from?: string | null;
  notes?: string | null;
};
export type RelationPatch = Partial<RelationInput> & {
  status?: ActiveOrPast;
  valid_to?: string | null;
};

export type ChannelInput = {
  owner_hat_id: string;
  person_id: string;
  hat_id?: string | null;
  capacity?: Capacity;
  relation_type?: string | null;
  purpose_kind?: string;
  purpose?: string | null;
  project_slug?: string | null;
  brand_company_id?: string | null;
  language?: string | null;
  register?: Register | null;
};
export type ChannelPatch = Partial<ChannelInput> & { status?: ChannelStatus };

export type TranslateResult = {
  translated_text: string;
  channel_id: string;
  why: string[];
  log_id: string | null;
};

export type ChannelFilter = {
  person_id?: string;
  owner_hat_id?: string;
  status?: ChannelStatus;
};

/** `?a=1&b=2` from the set fields only; "" when none is set. */
export function queryString(params: Record<string, string | undefined | null>): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v != null && v !== "") q.set(k, v);
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

/** THE request init for a JSON body, for every PEOPLE-NG client (review m8). */
export const json = (method: string, body?: unknown): RequestInit => ({
  method,
  ...(body === undefined ? {} : { body: JSON.stringify(body) }),
});

export const peopleNgApi = {
  // owner hats
  // The reads below are the AGENT level (frozen shapes §5.1): typed so, or an
  // editor could write back a field it never received (review m7).
  listOwnerHats: () => api<{ hats: AgentOwnerHat[] }>(`${BASE}/owner-hats`),
  createOwnerHat: (body: OwnerHatInput) =>
    api<OwnerHat>(`${BASE}/owner-hats`, json("POST", body)),
  updateOwnerHat: (id: string, body: OwnerHatPatch) =>
    api<OwnerHat>(`${BASE}/owner-hats/${enc(id)}`, json("PUT", body)),
  /** RETIRE, not delete (v2.1): status → past, its channels archived. */
  retireOwnerHat: (id: string) =>
    api<{ ok: true }>(`${BASE}/owner-hats/${enc(id)}`, json("DELETE")),

  // vocabularies
  relationTypes: () => api<{ types: RelationType[] }>(`${BASE}/relation-types`),
  roleRequirements: () =>
    api<{ requirements: Record<string, Omit<RoleRequirements, "role_class">> }>(
      `${BASE}/role-requirements`,
    ),

  // relations
  listRelations: (personId?: string) =>
    api<{ relations: AgentRelation[] }>(
      `${BASE}/relations${queryString({ person_id: personId })}`,
    ),
  createRelation: (body: RelationInput) =>
    api<Relation>(`${BASE}/relations`, json("POST", body)),
  updateRelation: (id: string, body: RelationPatch) =>
    api<Relation>(`${BASE}/relations/${enc(id)}`, json("PUT", body)),
  deleteRelation: (id: string) =>
    api<{ ok: true }>(`${BASE}/relations/${enc(id)}`, json("DELETE")),

  // channels
  listChannels: (filter: ChannelFilter = {}) =>
    api<{ channels: AgentChannel[] }>(`${BASE}/channels${queryString(filter)}`),
  createChannel: (body: ChannelInput) =>
    api<Channel>(`${BASE}/channels`, json("POST", body)),
  updateChannel: (id: string, body: ChannelPatch) =>
    api<Channel>(`${BASE}/channels/${enc(id)}`, json("PUT", body)),
  /** DELETE sets the channel archived — it is not a hard delete. A duplicate active channel is a 400 from POST/PUT. */
  archiveChannel: (id: string) =>
    api<{ ok: true }>(`${BASE}/channels/${enc(id)}`, json("DELETE")),
  /** Agent level (AgentResolve); the full Resolution is the owner route's. */
  resolveChannel: (id: string) => api<AgentResolve>(`${BASE}/channels/${enc(id)}/resolve`),
  translate: (id: string, body: { text: string; context?: string }) =>
    api<TranslateResult>(`${BASE}/channels/${enc(id)}/translate`, json("POST", body)),

  // persons
  commNeeds: (personId: string) => api<CommNeeds>(`${BASE}/persons/${enc(personId)}/comm-needs`),
  putCommNeeds: (personId: string, body: CommNeedsInput) =>
    api<CommNeeds>(`${BASE}/persons/${enc(personId)}/comm-needs`, json("PUT", body)),
  putContact: (personId: string, contact: Contact) =>
    api<{ contact: Contact }>(
      `${BASE}/persons/${enc(personId)}/contact`,
      json("PUT", { contact }),
    ),
  /** The agent level of the 360 (frozen shapes §5.1) — what the locked page shows. */
  agent360: (personId: string) => api<Agent360>(`${BASE}/persons/${enc(personId)}/360`),
  exportPerson: (personId: string) => apiBlob(`${BASE}/persons/${enc(personId)}/export`),

  // map
  map: (actAs?: string | null) =>
    api<AgentMap>(`${BASE}/map${queryString({ act_as: actAs ?? undefined })}`),
};

/** Every query this leaf owns starts with this key, so one invalidation refreshes them all. */
export const PEOPLE_NG_KEY = "people-ng" as const;
