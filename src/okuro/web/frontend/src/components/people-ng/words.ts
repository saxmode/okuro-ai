/**
 * PEOPLE-NG — the words and the small pure rules the four sections share.
 *
 * Everything here is data or a pure function, so it is unit-tested without a
 * DOM (`words.test.ts`). The glossary terms (PLAN v2 §1) are spelled ONCE, in
 * `TERMS`, and every section reads them from here — a renamed term is one
 * edit, not a sweep.
 */

import { CONTACT_KEYS } from "@/lib/people-ng-api";
import { listDate } from "./person/dates";
import type {
  AgentChannel,
  AgentOwnerHat,
  Capacity,
  Contact,
  ContactKey,
  ContactOther,
  CommNeeds,
  CommNeedsInput,
  HatRef,
  MapPerson,
  ModalityNeed,
  OwnerHat,
  Relation,
  RelationType,
  Usage,
} from "@/lib/people-ng-api";

/** PLAN v2 §1 — the fixed glossary. */
export const TERMS = {
  hat: "Hat",
  hats: "Hats",
  ownerHat: "Owner hat",
  ownerHats: "My hats",
  relation: "Relation",
  relations: "Relations",
  channel: "Channel",
  channels: "Channels",
  commNeeds: "Communication needs",
} as const;

/** Modalities the backend validates in code (PLAN v2 §2, person_modality). */
export const MODALITIES = ["page", "long_doc", "deck", "audio", "video", "chat", "call"] as const;
export type Modality = (typeof MODALITIES)[number];

export const MODALITY_LABEL: Record<Modality, string> = {
  page: "Page",
  long_doc: "Long document",
  deck: "Deck",
  audio: "Audio",
  video: "Video",
  chat: "Chat",
  call: "Call",
};

export function modalityLabel(m: string): string {
  return (MODALITY_LABEL as Record<string, string>)[m] ?? m;
}

export const USAGES: readonly Usage[] = ["required", "preferred", "prohibited"];

export const OWNER_HAT_CONTEXTS = ["work", "private", "civic"] as const;
/** A channel's purpose kinds — a CLOSED set server-side (peer/channels.py PURPOSE_KINDS). */
export const PURPOSE_KINDS = ["general", "project", "deal", "governance", "advice", "support", "private"] as const;
export const REGISTERS = ["formal", "neutral", "informal"] as const;

/**
 * How the OWNER relates to a person, per context (`connections`). Mirrors
 * KNOWN_CONNECTION_TYPES (peer/crm.py); the server accepts an unknown type with
 * a hint, and the agent level reduces it to "other". The v1 page's copy
 * (components/people/RelationsPanel.tsx) leaves with that page.
 */
export const CONNECTION_TYPES = [
  "co-shareholder", "business-partner", "customer", "client", "vendor",
  "supplier", "board-peer", "investor", "advisor", "colleague",
  "friend", "family", "acquaintance", "other",
] as const;

/** Radix Select refuses "" as an item value; this stands in for "none". */
export const NONE = "__none__";

/** "role @ company", the way a hat reads everywhere in this leaf. */
export function hatText(hat: Pick<HatRef, "role" | "company_name"> | null | undefined): string {
  if (!hat) return "";
  const role = hat.role?.trim();
  return role ? `${role} @ ${hat.company_name}` : hat.company_name;
}

/**
 * Whether a label already names its company as a whole word ("CAIO · Northwind"
 * names Northwind; "Manager" does not name "AG"). Measured on live: hats seeded
 * with the company in their label read "label · company · company" everywhere
 * the company was appended.
 */
export function labelNamesCompany(label: string, company: string | null | undefined): boolean {
  const c = company?.trim();
  if (!c) return false;
  const escaped = c.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  return new RegExp(`(^|[^\\p{L}\\p{N}])${escaped}($|[^\\p{L}\\p{N}])`, "iu").test(label);
}

/** "label · company", or the label alone when it has no company or already names it. */
export function ownerHatText(hat: Pick<OwnerHat, "label" | "company_name">): string {
  return hat.company_name && !labelNamesCompany(hat.label, hat.company_name)
    ? `${hat.label} · ${hat.company_name}`
    : hat.label;
}

/**
 * Tolerance is computed server-side — how many of the forms are not prohibited
 * — and is null when no modality row exists: "unknown", never a number.
 */
export function toleranceText(t: number | null | undefined): string {
  if (t == null || Number.isNaN(t)) return "unknown";
  const n = Number.isInteger(t) ? String(t) : t.toFixed(2);
  return `${n} of ${MODALITIES.length} forms usable`;
}

/**
 * A relation seen from ONE of its two persons: who is on the other side and
 * which label each side wears. `null` when `personId` is neither end.
 */
export function relationFrom(
  rel: Pick<Relation, "person_a" | "person_b" | "hat_a" | "hat_b" | "label_a" | "label_b">,
  personId: string,
) {
  if (rel.person_a.id === personId) {
    return { mine: rel.label_a, myHat: rel.hat_a, other: rel.person_b, theirs: rel.label_b, otherHat: rel.hat_b, side: "a" as const };
  }
  if (rel.person_b.id === personId) {
    return { mine: rel.label_b, myHat: rel.hat_b, other: rel.person_a, theirs: rel.label_a, otherHat: rel.hat_a, side: "b" as const };
  }
  return null;
}

/** "label_a ↔ label_b" — the paired label a relation or a channel shows. */
export function pairLabel(a: string, b: string): string {
  return `${a} ↔ ${b}`;
}

/**
 * ON A CHANNEL THE OWNER IS ALWAYS SIDE A of its relation type. "I am
 * <label_b>" is therefore said by sending the type's `inverse` key; a
 * symmetric type has no sides and keeps its key.
 */
export function relationKeyFor(t: Pick<RelationType, "key" | "inverse" | "symmetric">, side: "a" | "b"): string {
  if (side === "a" || t.symmetric) return t.key;
  return t.inverse ?? t.key;
}

/**
 * The picker lists each pair ONCE — the vocabulary carries both directions
 * (manager/report and report/manager), and the "I am" toggle already chooses
 * the direction. The first of each pair in the server's order is kept, plus
 * `keep` (a stored key) so an existing channel always shows its own type.
 */
export function pickableRelationTypes(types: readonly RelationType[], keep?: string | null): RelationType[] {
  const seen = new Set<string>();
  const out: RelationType[] = [];
  for (const t of types) {
    if (seen.has(t.key) && t.key !== keep) continue;
    seen.add(t.key);
    if (t.inverse) seen.add(t.inverse);
    out.push(t);
  }
  return out;
}

/**
 * Case-insensitive search over what the agent level carries: the name, every
 * active hat (role and company) and the relation word. Owner fields (notes,
 * organisation …) are searched server-side, on the owner route only.
 */
export function filterPersons<P extends MapPerson>(persons: readonly P[], query: string): P[] {
  const q = query.trim().toLowerCase();
  const sorted = [...persons].sort((x, y) => x.display_name.localeCompare(y.display_name));
  if (!q) return sorted;
  return sorted.filter((p) =>
    [p.display_name, p.relation_type, ...p.hats.flatMap((h) => [h.role, h.company_name])]
      .filter(Boolean)
      .some((s) => String(s).toLowerCase().includes(q)),
  );
}

/** In the shape both levels share (review m7): no purpose, no hat notes. */
export type ChannelGroup = { hat: AgentOwnerHat | null; channels: AgentChannel[] };

/**
 * Channels grouped by owner hat, in the owner's hat order (default first, then
 * label). A channel whose hat is not in `hats` lands in a trailing `hat: null`
 * group rather than vanishing.
 */
export function groupByOwnerHat(channels: readonly AgentChannel[], hats: readonly AgentOwnerHat[]): ChannelGroup[] {
  const order = [...hats].sort(
    (a, b) => Number(b.is_default) - Number(a.is_default) || a.label.localeCompare(b.label),
  );
  const known = new Set(order.map((h) => h.id));
  const byLabel = (a: AgentChannel, b: AgentChannel) =>
    a.person.display_name.localeCompare(b.person.display_name) || a.label.localeCompare(b.label);
  const groups: ChannelGroup[] = order.map((hat) => ({
    hat,
    channels: channels.filter((c) => c.owner_hat.id === hat.id).sort(byLabel),
  }));
  const orphans = channels.filter((c) => !known.has(c.owner_hat.id)).sort(byLabel);
  if (orphans.length) groups.push({ hat: null, channels: orphans });
  return groups;
}

/** One editable row per modality — the form's shape for Communication needs. */
export type ModalityDraft = {
  modality: Modality;
  usage: Usage | "";
  rank: string;
  basis: ModalityNeed["basis"];
  source: string | null;
};

export type CommNeedsDraft = {
  rows: ModalityDraft[];
  timeBudget: string;
  canonicalForm: string;
};

export function commNeedsDraft(needs: CommNeeds | null | undefined): CommNeedsDraft {
  const byModality = new Map((needs?.modalities ?? []).map((m) => [m.modality, m]));
  return {
    rows: MODALITIES.map((modality) => {
      const row = byModality.get(modality);
      return {
        modality,
        usage: row?.usage ?? "",
        rank: row?.rank != null ? String(row.rank) : "",
        basis: row?.basis ?? "owner_observed",
        source: row?.source ?? null,
      };
    }),
    timeBudget: needs?.time_budget_minutes != null ? String(needs.time_budget_minutes) : "",
    canonicalForm: needs?.canonical_form ?? "",
  };
}

function intOrNull(s: string): number | null {
  const t = s.trim();
  if (!t) return null;
  const n = Number(t);
  return Number.isFinite(n) ? Math.round(n) : null;
}

/** The PUT body: rows without a usage are dropped; tolerance is never sent. */
export function commNeedsPayload(draft: CommNeedsDraft): CommNeedsInput {
  return {
    modalities: draft.rows
      .filter((r): r is ModalityDraft & { usage: Usage } => r.usage !== "")
      .map((r) => ({
        modality: r.modality,
        usage: r.usage,
        rank: r.usage === "preferred" ? intOrNull(r.rank) : null,
        basis: r.basis,
        source: r.source,
      })),
    time_budget_minutes: intOrNull(draft.timeBudget),
    canonical_form: draft.canonicalForm || null,
  };
}

/**
 * persons.contact as a form: the FIXED keys (contract v2.1) plus `other`.
 *
 * A record written before v2.1 may carry keys outside the set. Dropping them
 * on the first save would lose data silently, and sending them would be
 * refused — so each one is FOLDED into `other` as {label: key, value}, which
 * the owner sees and can keep, rename or remove before saving.
 */
/** An "other" row in the editor: `key` is its React identity, never sent (review n5). */
export type ContactOtherRow = ContactOther & { key: string };

let otherRowSeq = 0;
/** A fresh row key: a removed row never hands its field to the row below it. */
export function otherRow(label = "", value = ""): ContactOtherRow {
  otherRowSeq += 1;
  return { key: `other-${otherRowSeq}`, label, value };
}

export type ContactDraft = {
  fields: Record<ContactKey, string>;
  other: ContactOtherRow[];
  /** Legacy keys folded into `other` on load — shown so the move is visible. */
  folded: string[];
};

function asText(v: unknown): string {
  if (v == null) return "";
  return typeof v === "string" ? v : JSON.stringify(v);
}

export function contactDraft(contact: Record<string, unknown> | null | undefined): ContactDraft {
  const c = contact ?? {};
  const fields = Object.fromEntries(CONTACT_KEYS.map((k) => [k, asText(c[k])])) as Record<ContactKey, string>;
  const other: ContactOtherRow[] = Array.isArray(c.other)
    ? (c.other as unknown[]).map((o) => {
        const r = (o ?? {}) as Record<string, unknown>;
        return otherRow(asText(r.label), asText(r.value));
      })
    : [];
  const known = new Set<string>([...CONTACT_KEYS, "other"]);
  const folded: string[] = [];
  for (const [k, v] of Object.entries(c)) {
    if (known.has(k) || v == null || v === "") continue;
    folded.push(k);
    other.push(otherRow(k, asText(v)));
  }
  return { fields, other, folded };
}

/** The PUT body: only the fixed keys, empty ones left out, blank `other` rows dropped. */
export function contactPayload(draft: ContactDraft): Contact {
  const out: Contact = {};
  for (const k of CONTACT_KEYS) {
    const v = draft.fields[k].trim();
    if (v) out[k] = v;
  }
  const other = draft.other
    .map((o) => ({ label: o.label.trim(), value: o.value.trim() }))
    .filter((o) => o.label || o.value);
  if (other.length) out.other = other;
  return out;
}

export const CONTACT_LABEL: Record<ContactKey, string> = {
  email: "Email",
  phone: "Phone",
  mobile: "Mobile",
  linkedin: "LinkedIn",
  website: "Website",
  address: "Address",
};

/** A JSON download from a Blob, named after the person. */
export function exportFileName(personId: string): string {
  return `person-${personId.replace(/[^\w.-]+/g, "_")}.json`;
}

// ── MAP › Roles · People (PEOPLE-PORT W4) ─────────────────────────────────

export type MapView = "roles" | "people";

/** The words of MAP's two views. Roles is the ecomap (the default); People is the ring and the circles. */
export const MAP_WORDS = {
  view: { roles: "Roles", people: "People" } satisfies Record<MapView, string>,
  viewSwitch: "Roles or People",
  peopleLegend: "Dotted: relation · click a person to open them · Shift-click, or Pick several in the bar below, to pick people",
  circlesHint: "Click a circle's name to pick it; drag the name to move it, drag a person in or out to change who is in it.",
  makeCircle: "Make a circle",
  newCircle: "New circle",
  selected: (n: number) => `${n} selected`,
  circle: "Circle",
  circleName: "Circle name",
  removeCircle: "Remove from the map",
  removeCircleWhy: "Takes the circle off the map. An audience you drew here goes; one okuro uses elsewhere stays.",
  placeAudience: "Place an existing audience",
  placeAudienceNone: "Every audience is on the map",
  unlockForCircles: "Unlock to see your circles",
  unlockForCirclesWhy: "Your circles, where you placed people and what was adapted for them are yours: the locked map shows the ring and the relations only.",
  unlock: "Unlock",
  saving: "Saving…",
  notSaved: "Not saved",
  // W4 review m5: a lock purges the page's copy, so the change is not re-sent after an unlock.
  // Also the accepted closing-save limit (W4 delta review): a page closed while
  // a save was still on its way may have its last change refused; the next
  // load says so.
  notSavedWhy: "Your last change to the map was not saved — the owner view locked, or the page closed while a save was still on its way. Make the change again (unlock first if the view is locked).",
  reloaded: "Changed elsewhere — reloaded",
  reloadedWhy: "The map was changed elsewhere (an agent, another tab, an erase or a merge) and your last change could not be put on top of it safely. The map shows the saved version now; make the change again.",
  loading: "Placing your people…",
  circleTitle: (name: string) => `Circle: ${name} — click to pick it, drag the name to move it`,
  people: (n: number) => `${n} ${n === 1 ? "person" : "people"}`,
  derived: "from hats",
  derivedWhy: "Its members come from their hats (a company or a role); the map cannot add or remove them. A person dropped in it lands outside.",
  badgeTitle: "Texts adapted for them: how many, and the newest",
  yourCircles: "your circles",
} as const;

// ── the sender stance (PEOPLE-PORT W3b) ───────────────────────────────────

/**
 * The words of an owner hat's role class as the SENDER (peer/sender.py). The
 * voice lines themselves are the server's (GET /api/crm/role-classes `voices`,
 * the resolution's `sender_stance`): one table, never copied here.
 */
export const SENDER_WORDS = {
  roleClassHint: "Sets your voice on this hat's channels; a relation on the channel overrides it",
  /** migration 294: the hat's email is the self-form's contact (peer.sender.owner_sender). */
  hatEmailHint: "the email you use in this hat — the self-service form names it as the contact; only you see it",
  voice: (line: string) => `voice: ${line}`,
  noVoice: "no voice defined",
  privateNoVoice: "no voice — a private hat speaks without one",
  section: "Sender stance",
  noneNoClass: "None — your hat has no role class. Set one in HATS.",
  nonePrivate: "None — a private channel speaks without a sender stance.",
  noneUnknown: "None — your hat's role class has no voice.",
  noneDefined: (roleClass: string, via: string) => `None defined for role class ${roleClass} — from ${via}.`,
  // A formal register also sets the formal form of address where a language
  // has one (compile's address line; COMPOSE escalates a formal/informal
  // mismatch) — W3b review minor 2.
  registerDefault: (register: string) =>
    `${register} — applies only on a channel without a relation` +
    (register === "formal" ? "; formal also means the formal form of address in de, fr and it" : ""),
} as const;

/**
 * What HATS shows beside an owner hat's role class: its voice, "no voice
 * defined", or none for a private hat (channel_resolve gives a private hat no
 * stance). null when there is no class, or the voices have not loaded.
 */
export function hatVoiceText(
  hat: Pick<OwnerHat, "role_class" | "context">,
  voices: Record<string, string | null> | undefined,
): string | null {
  if (!hat.role_class) return null;
  if (hat.context === "private") return SENDER_WORDS.privateNoVoice;
  if (!voices) return null;
  const line = voices[hat.role_class];
  return line ? SENDER_WORDS.voice(line) : SENDER_WORDS.noVoice;
}

/** The none state of the Resolution's "Sender stance" section, by why it is none. */
export function senderStanceNoneText(r: {
  recipient: { capacity: Capacity };
  channel: { owner_hat: Pick<OwnerHat, "role_class" | "context"> };
}): string {
  if (r.recipient.capacity === "private" || r.channel.owner_hat.context === "private") return SENDER_WORDS.nonePrivate;
  return r.channel.owner_hat.role_class ? SENDER_WORDS.noneUnknown : SENDER_WORDS.noneNoClass;
}

/** The owner-only activity badge on a person: "3 adapted · last 6 Jul" (one count, server side). */
export function activityText(a: { count: number; last_at: string | null }, now: Date = new Date()): string {
  return a.last_at ? `${a.count} adapted · last ${listDate(a.last_at, now)}` : `${a.count} adapted`;
}
