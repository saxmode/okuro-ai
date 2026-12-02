/**
 * PROFILE v2 configurator — the words and the small pure rules (spec draft r3
 * §2–§3, contract cc075887 §4). Data or pure functions only, so it is
 * unit-tested without a DOM (`words.test.ts`).
 *
 * Labels live here; stored values never change with the label (translate the
 * label, never the datum).
 */

import {
  ACCESS_NEEDS,
  ADDRESS_FORMS,
  COMFORTS,
  DECISION_KINDS,
  FORMATS,
  LENGTHS,
  PRESENTATION_MODALITIES,
  type AccessNeed,
  type Allowlist,
  type Comfort,
  type EditSource,
  type Effective,
  type EffectiveOp,
  type Format,
  type FormatList,
  type FormatsValue,
  type InstructionValue,
  type LanguageEntry,
  type Length,
  type PracticalKey,
  NONE_FOR_HAT,
  type PoleStanding,
  type PracticalOption,
  type PresentationValue,
  type Profile,
  type ProfileMeta,
  type ProfileSource,
  type SliderMeta,
  type SliderState,
} from "@/lib/profile-v2-api";
import type { RoleClassEffects } from "@/lib/crm-api";
import type { HatRef } from "@/lib/people-ng-api";
import type { SuggestionFrom } from "@/lib/people-ng-owner-api";
import { hatText } from "../words";

export const TICKS = [1, 2, 3, 4, 5] as const;

/** The source chip, in the spec's words (§3). */
export const SOURCE_LABEL: Record<ProfileSource, string> = {
  stated: "stated",
  your_view: "your view",
  observed: "observed",
  v1_survey: "v1 survey",
  v1_manual: "v1 manual",
};

/** The edit-source selector: what the owner is asserting when they click. */
export const EDIT_SOURCE_LABEL: Record<EditSource, string> = {
  your_view: "Your view",
  stated: "They told me",
  observed: "Observed",
};

export const LENGTH_LABEL: Record<Length, string> = {
  lt1: "< 1 min",
  "1to3": "1–3 min",
  "3to10": "3–10 min",
  gt10: "> 10 min",
};

export const COMFORT_LABEL: Record<Comfort, string> = {
  effortless: "Effortless",
  fine: "Fine",
  effort: "Takes effort",
};

export const ADDRESS_LABEL: Record<(typeof ADDRESS_FORMS)[number], string> = {
  formal: "Formal",
  informal: "Informal",
};

export const ACCESS_LABEL: Record<AccessNeed, string> = {
  audio_version: "Audio version",
  larger_text: "Larger text",
  screen_reader: "Screen-reader friendly",
  easy_language: "Easy language",
  captions: "Captions",
  no_calls: "No calls",
};

/** A practical key's name — the configurator's section titles and the import diff. */
export const PRACTICAL_LABEL: Record<PracticalKey, string> = {
  length: "Length",
  language: "Languages",
  address_form: "Address form",
  formats: "Formats",
  access_needs: "Access needs",
  presentation: "Presentation",
};

export const UNSET_TEXT = "not set — rules for everyone apply";

/** A label for any enum value, falling back to the value itself. */
export function labelOf(map: Record<string, string>, value: string): string {
  return map[value] ?? value.replace(/_/g, " ");
}

const FALLBACK: Record<PracticalKey, readonly string[]> = {
  length: LENGTHS,
  language: COMFORTS,
  address_form: ADDRESS_FORMS,
  formats: FORMATS,
  access_needs: ACCESS_NEEDS,
  presentation: PRESENTATION_MODALITIES,
};

const FALLBACK_LABEL: Record<PracticalKey, Record<string, string>> = {
  length: LENGTH_LABEL,
  language: COMFORT_LABEL,
  address_form: ADDRESS_LABEL,
  formats: {},
  access_needs: ACCESS_LABEL,
  // No local copy of the registry's words: without meta the value itself shows.
  presentation: {},
};

/** "takes effort" → "Takes effort": registry labels are lower-case, buttons start upper. */
export function capitalise(label: string): string {
  return label ? label[0]!.toUpperCase() + label.slice(1) : label;
}

/**
 * A practical key's options, in order, with their labels. The registry (via
 * /profile/meta: `[{value, label}]`) is the source of truth for both; a bare
 * string list takes this file's labels; the contract's §3 enum stands in only
 * when meta carries nothing for the key.
 */
export function practicalOptions(meta: ProfileMeta | undefined, key: PracticalKey): PracticalOption[] {
  const opts = meta?.practical?.[key]?.options;
  const local = (v: string) => ({ value: v, label: labelOf(FALLBACK_LABEL[key], v) });
  if (Array.isArray(opts) && opts.length > 0) {
    const out: PracticalOption[] = [];
    for (const o of opts as unknown[]) {
      if (typeof o === "string") out.push(local(o));
      else if (o && typeof o === "object" && typeof (o as PracticalOption).value === "string") {
        const { value, label } = o as PracticalOption;
        out.push({ value, label: typeof label === "string" && label ? capitalise(label) : local(value).label });
      }
    }
    if (out.length) return out;
  }
  return FALLBACK[key].map(local);
}

/** The server's language-tag rule (peer/channels.py LANGUAGE_RE), from meta when present. */
export const LANGUAGE_PATTERN_FALLBACK = "^[a-z]{2,3}(-[A-Za-z]{2,4})?$";
export const LANGUAGE_MAX_FALLBACK = 6;

export function languageRules(meta: ProfileMeta | undefined): { pattern: RegExp; max: number } {
  const lm = meta?.practical?.language;
  let pattern: RegExp;
  try {
    pattern = new RegExp(lm?.lang_pattern ?? LANGUAGE_PATTERN_FALLBACK);
  } catch {
    pattern = new RegExp(LANGUAGE_PATTERN_FALLBACK);
  }
  return { pattern, max: lm?.max_items ?? LANGUAGE_MAX_FALLBACK };
}

/** "role:ceo" → "role ceo" — the suggestion chip's source in words. */
export function suggestionSourceText(source: string | null | undefined): string {
  if (!source) return "";
  return source.replace(/^role:/, "role ");
}

/** An absent slider reads as unset — the profile may list only the set keys. */
export function sliderState(profile: Profile | undefined, key: string): SliderState {
  return (
    profile?.sliders?.[key] ?? {
      value: null,
      source: null,
      confidence: null,
      updated_at: null,
      writer: null,
      suggestion: null,
      suggestion_source: null,
    }
  );
}

/** Clicking the selected value again clears it (§3: Clear = back to unset). */
export function nextValue(current: number | null, clicked: number): number | null {
  return current === clicked ? null : clicked;
}

export type Pole = "low" | "high";

/** 1–2 lean to the left pole, 4–5 to the right; 3 and unset carry no instruction. */
export function poleOf(value: number | null | undefined): Pole | null {
  if (value == null) return null;
  if (value < 3) return "low";
  if (value > 3) return "high";
  return null;
}

/**
 * Whether a slider's instruction is ON (measured by the L1 probe). The
 * allowlist is per pole; without an entry, the meta's slider-level `active`
 * stands in. For a value with no pole (3 / unset) the row counts as on when
 * either pole is — the badge then says the slider as a whole is unmeasured.
 */
export function isActive(
  meta: Pick<SliderMeta, "key" | "active">,
  allowlist: Allowlist | undefined,
  value: number | null,
): boolean {
  const entry = allowlist?.sliders?.[meta.key];
  const pole = (p: Pole) => entry?.[p]?.active ?? meta.active;
  const p = poleOf(value);
  return p ? pole(p) : pole("low") || pole("high");
}

/** The badge for a held-back pole, by its allowlist standing (X2a m9). */
export const HELD_BADGE: Record<PoleStanding, string> = {
  not_measured: "not active yet",
  stale: "stale — re-measure",
  inactive: "not active — no effect measured",
  measured: "not active yet",
};

/**
 * The standing of the pole a value leans to, or null for 3 / unset or when
 * the allowlist does not say (an older server): the badge then falls back to
 * "not active yet".
 */
export function poleStanding(key: string, allowlist: Allowlist | undefined, value: number | null): PoleStanding | null {
  const p = poleOf(value);
  return p ? allowlist?.sliders?.[key]?.[p]?.state ?? null : null;
}

/** The exact instruction the AI receives for this value, or null for 3 / unset. */
export function instructionFor(meta: Pick<SliderMeta, "instructions">, value: number | null): string | null {
  if (value == null || value === 3) return null;
  return meta.instructions[String(value) as InstructionValue] ?? null;
}

/** The PUT body's sliders for a group's Clear: every key back to unset. */
export function clearGroup(sliders: readonly Pick<SliderMeta, "key">[]): Record<string, null> {
  return Object.fromEntries(sliders.map((s) => [s.key, null]));
}

/** How many sliders of a group carry a value — "3 of 7 set". */
export function setCount(profile: Profile | undefined, sliders: readonly Pick<SliderMeta, "key">[]): number {
  return sliders.filter((s) => sliderState(profile, s.key).value != null).length;
}

/** The dropped reasons that mean "measured or not, this pole is not on yet". */
const HELD_REASONS = new Set(["not_measured", "inactive"]);

export type HeldOp = { key: string; instruction: string | null; why: string };

/**
 * The Effective panel, split the way it reads:
 *   sent     ops with a rank, in rank order — what the translator receives
 *   held     set, but the pole is not active (not measured / did not pass)
 *   dropped  active, but cut (over the cap) — with the server's words
 *   fixed    access / language / address form / length lines (never capped)
 *   presentation  lines for surfaces that draw — never the text translator
 * A rank, not `active`, decides "sent": an active op over the cap has none.
 */
export function effectiveView(effective: Effective | undefined): {
  sent: EffectiveOp[];
  held: HeldOp[];
  dropped: HeldOp[];
  fixed: { key: string; instruction: string }[];
  presentation: { key: string; instruction: string }[];
  floor: string[];
} {
  const ops = effective?.ops ?? [];
  const instruction = (key: string) => ops.find((o) => o.key === key)?.instruction ?? null;
  const sent = ops.filter((o) => o.rank != null).sort((a, b) => (a.rank ?? 0) - (b.rank ?? 0));
  const split = (held: boolean) =>
    (effective?.dropped ?? [])
      .filter((d) => HELD_REASONS.has(d.reason) === held)
      .map((d) => ({ key: d.key, instruction: instruction(d.key), why: d.detail ?? d.reason.replace(/_/g, " ") }));
  return {
    sent,
    held: split(true),
    dropped: split(false),
    fixed: effective?.fixed ?? [],
    presentation: effective?.presentation ?? [],
    floor: effective?.floor ?? [],
  };
}

// ── Practical drafts ────────────────────────────────────────────────────────

/**
 * A language tag as stored: trimmed, the language lower-case, a 2-letter
 * region upper-case, a 4-letter script title-case ("DE-ch" → "de-CH",
 * "sr-latn" → "sr-Latn"). The server's pattern accepts any case after the
 * hyphen, so this is the one spelling, not a validation.
 */
export function normLang(code: string): string {
  const [lang = "", sub, ...rest] = code.trim().split("-");
  if (sub === undefined || rest.length) return code.trim().toLowerCase();
  const tag =
    sub.length === 2 ? sub.toUpperCase() : sub.length === 4 ? sub[0]!.toUpperCase() + sub.slice(1).toLowerCase() : sub;
  return `${lang.toLowerCase()}-${tag}`;
}

export function moveItem<T>(list: readonly T[], from: number, to: number): T[] {
  if (to < 0 || to >= list.length || from === to) return [...list];
  const out = [...list];
  const [item] = out.splice(from, 1);
  out.splice(to, 0, item!);
  return out;
}

/** The ranked list as sent: blank codes dropped, codes normalised, duplicates kept once (first wins, any case). */
export function languagePayload(rows: readonly LanguageEntry[]): LanguageEntry[] {
  const seen = new Set<string>();
  const out: LanguageEntry[] = [];
  for (const r of rows) {
    const lang = normLang(r.lang);
    if (!lang || seen.has(lang.toLowerCase())) continue;
    seen.add(lang.toLowerCase());
    out.push({ lang, comfort: r.comfort });
  }
  return out;
}

/** The tags in a draft the server would refuse, as typed (blank rows are not errors). */
export function invalidLanguages(rows: readonly LanguageEntry[], pattern: RegExp): string[] {
  return rows.map((r) => r.lang.trim()).filter((t) => t && !pattern.test(normLang(t)));
}

/**
 * Address form keys: every ranked language, plus any stored key whose language
 * left the list (shown so it can be removed, never dropped silently).
 */
export function addressLanguages(languages: readonly LanguageEntry[], stored: Record<string, string>): string[] {
  const ranked = languagePayload(languages).map((l) => l.lang);
  const extra = Object.keys(stored).filter((k) => !ranked.includes(k));
  return [...ranked, ...extra];
}

export const FORMAT_LISTS: readonly FormatList[] = ["required", "preferred", "never"];

export const FORMAT_LIST_LABEL: Record<FormatList, string> = {
  required: "Only these",
  preferred: "Preferred, in order",
  never: "Never",
};

/**
 * A stored formats value with all three lists. A value written before the
 * `required` list existed lacks it; reading it as [] keeps every write whole
 * (a PUT replaces formats, so a missing list would be wiped).
 */
export function normFormats(value: Partial<FormatsValue> | null | undefined): FormatsValue {
  return { required: value?.required ?? [], preferred: value?.preferred ?? [], never: value?.never ?? [] };
}

/**
 * A format sits in ONE list at most (the server answers 400 otherwise).
 * Toggling it into a list takes it out of the other two; the other lists
 * are carried through unchanged. Preferred keeps click order = rank.
 */
export function toggleFormat(value: Partial<FormatsValue>, list: FormatList, format: Format): FormatsValue {
  const v = normFormats(value);
  const has = v[list].includes(format);
  const out = normFormats({});
  for (const l of FORMAT_LISTS) {
    out[l] = l === list ? (has ? v[l].filter((f) => f !== format) : [...v[l], format]) : v[l].filter((f) => f !== format);
  }
  return out;
}

/** The PUT value: null when every list is empty (the server refuses an empty formats). */
export function formatsPayload(value: FormatsValue): FormatsValue | null {
  return FORMAT_LISTS.some((l) => value[l].length > 0) ? value : null;
}

export function emptyFormats(): FormatsValue {
  return normFormats({});
}

/**
 * A practical value in one line — what a hat lens inherits from all hats.
 * Labels come from the options (registry), so nothing is spelled twice.
 */
export function practicalSummary(key: PracticalKey, value: unknown, meta: ProfileMeta | undefined): string {
  const label = (v: string) => practicalOptions(meta, key === "language" ? "language" : key).find((o) => o.value === v)?.label ?? v;
  if (value == null) return "";
  if (value === NONE_FOR_HAT) return "none";
  switch (key) {
    case "length":
      return label(String(value));
    case "language":
      return (value as LanguageEntry[]).map((l) => `${l.lang} (${label(l.comfort).toLowerCase()})`).join(", ");
    case "address_form":
      return Object.entries(value as Record<string, string>)
        .map(([lang, f]) => `${lang} ${label(f).toLowerCase()}`)
        .join(", ");
    case "formats": {
      const f = normFormats(value as Partial<FormatsValue>);
      return [
        f.required.length ? `only ${f.required.map(label).join(", ")}` : "",
        f.preferred.length ? `preferred ${f.preferred.map(label).join(", ")}` : "",
        f.never.length ? `never ${f.never.map(label).join(", ")}` : "",
      ]
        .filter(Boolean)
        .join(" · ");
    }
    case "access_needs":
      return (value as { needs: string[] }).needs.map(label).join(", ");
    case "presentation":
      return presentationLines(value as PresentationValue, meta)
        .map((l) => `${l.label.toLowerCase()} ${l.words.toLowerCase()}`)
        .join(" · ");
  }
}

// ── Source ranking (X2a M9): a 409 names what it would replace ──────────────

export type SourceConflict = { key: string; lens: string; existing_source: ProfileSource; existing_writer: string | null };

/** The conflicts of a 409 body {detail: {message, conflicts}}; [] when the body has none. */
export function sourceConflicts(details: unknown): SourceConflict[] {
  const inner = (details as { detail?: { conflicts?: unknown } } | null)?.detail;
  const list = inner && typeof inner === "object" ? (inner as { conflicts?: unknown }).conflicts : undefined;
  return Array.isArray(list)
    ? list.filter((c): c is SourceConflict => !!c && typeof c === "object" && typeof (c as SourceConflict).key === "string")
    : [];
}

const REPLACE_WHAT: Partial<Record<ProfileSource, string>> = {
  stated: "what they told you",
  v1_survey: "their survey answer",
  observed: "what was observed",
};

/** "Replace what they told you?" — named by the stronger source(s) being replaced. */
export function replaceLabel(conflicts: readonly SourceConflict[]): string {
  const sources = [...new Set(conflicts.map((c) => c.existing_source))];
  const what = sources.length === 1 ? REPLACE_WHAT[sources[0]!] : undefined;
  return `Replace ${what ?? (sources.length ? "the stored values" : "what they told you")}?`;
}

// ── The role behind the suggestions (PEOPLE-PORT W2a) ───────────────────────
//
// A hat's role class decides three things (critique H3): the faint slider
// suggestions, the audiences the person is in, the channel role lines. The
// server computes all three for a change (PUT …?dry_run=1); these words only
// say them. Keys stay keys — "product_manager" is shown as words, never sent so.

export const ROLE_CLASS_WORDS = {
  change: "Change",
  changeLabel: "Change the role class",
  title: "Role class",
  intro: "The role class shapes three things okuro writes. Nothing you set on the profile changes.",
  field: "Role class",
  none: "None",
  pick: "Pick another role class to see what changes.",
  checking: "Checking what changes…",
  suggestions: "Suggestions",
  audiences: "Audiences",
  channels: "Channel role lines",
  noSuggestions: "No suggestion changes.",
  noAudiences: "Joins or leaves no audience.",
  noChannels: "No channel role lines change.",
  cancel: "Cancel",
  save: "Save role class",
  saved: "Role class saved",
  notSaved: "Role class not saved",
  notChecked: "Could not check what changes",
  locked: "the role class",
} as const;

/** "product_manager" → "product manager"; no class → "none". */
export function roleClassText(key: string | null | undefined): string {
  return key ? key.replace(/_/g, " ") : "none";
}

/**
 * A hat's role-class options: the server's catalog in words — the ONE list
 * both hat pickers show (review M1). A stored class the catalog no longer
 * lists stays visible as the current one.
 */
export function roleClassOptions(keys: readonly string[], current = ""): { value: string; label: string }[] {
  const all = current && !keys.includes(current) ? [current, ...keys] : keys;
  return all.map((k) => ({ value: k, label: roleClassText(k) }));
}

/**
 * "Suggestions from: role engineer (hat CTO @ Acme)" — the role and its real
 * source as the server read it (suggestion_from, review m4): the hat's class,
 * the hat's title, or the person's own role, never credited to a hat.
 */
export function suggestionsFromText(from: SuggestionFrom, hat: Pick<HatRef, "role" | "company_name"> | null): string {
  if (!from.role) return "Suggestions from: no role";
  const role = `role ${roleClassText(from.role)}`;
  if (from.via === "person") return `Suggestions from: ${role} (their own role)`;
  if (!hat) return `Suggestions from: ${role}`;
  return `Suggestions from: ${role} (hat ${hatText(hat)}${from.via === "title" ? ", from its title" : ""})`;
}

const sugg = (v: number | null) => (v == null ? "none" : String(v));

/** The suggestion changes, one line per lens in the server's order (this hat, then all hats). */
export function suggestionEffectLines(e: RoleClassEffects, labelOf: (key: string) => string): string[] {
  const byLens = new Map<string, string[]>();
  for (const s of e.suggestions) {
    byLens.set(s.lens, [...(byLens.get(s.lens) ?? []), `${labelOf(s.key)} ${sugg(s.from)} → ${sugg(s.to)}`]);
  }
  return [...byLens].map(([lens, parts]) => `${lens === "all" ? "All hats" : "This hat"} — ${parts.join(" · ")}`);
}

/** "Joins A, B" then "Leaves C" — only the sides that move. */
export function audienceEffectLines(e: RoleClassEffects): string[] {
  const names = (list: readonly { name: string }[]) => list.map((g) => g.name).join(", ");
  return [
    ...(e.audiences.join.length ? [`Joins ${names(e.audiences.join)}`] : []),
    ...(e.audiences.leave.length ? [`Leaves ${names(e.audiences.leave)}`] : []),
  ];
}

const lines = (key: string | null) => (key ? `${roleClassText(key)} lines` : "none");

/** One line per change of role lines, naming the channels it moves. */
export function channelEffectLines(e: RoleClassEffects): string[] {
  const byChange = new Map<string, string[]>();
  for (const c of e.channels) {
    const change = `${lines(c.from)} → ${lines(c.to)}`;
    byChange.set(change, [...(byChange.get(change) ?? []), c.label]);
  }
  return [...byChange].map(([change, labels]) => `${labels.join(", ")}: ${change}`);
}

// ── Presentation (PEOPLE-PORT W3) ───────────────────────────────────────────
//
// How information is SHOWN, next to the sliders that say how it is
// structured. ONE set of words for every mount of PresentationItem: a
// person's Practical panel, the owner's Settings › Communication and the
// owner's You card — so the owner reads themself in a person's words.

export const PRESENTATION_WORDS = {
  title: "Presentation",
  hint:
    "How information is shown: the sense it reaches, and the decisions taken by seeing a sample of each option. " +
    "Decks and agents that build visuals use it; the text translator never does.",
  modality: "Shown",
  kinds: "Decides by seeing",
  kindsHint: "For these decisions every option is shown as a sample of its real outcome, side by side.",
  notSet: "Not set",
  effectiveTitle: "For decks & agents",
  effectiveHint: "Only surfaces that can draw get these lines — never the text translator.",
} as const;

/** "Listening first" may be kept only as what the person said (owner decision 47791378). */
export function statedOnlyText(labels: readonly string[], personName: string): string {
  const what = labels.map((l) => `“${l}”`).join(", ");
  return `${what} is kept only as something ${personName} told you. Choose “They told me” under “Edits saved as” to set it, or to change the decisions next to it.`;
}

export type PresentationOptions = {
  modalities: PracticalOption[];
  kinds: PracticalOption[];
  /** Options a person's value takes only from source "stated" (from meta; empty without it). */
  selfStatedOnly: readonly string[];
};

/** The registry's options and labels (via /profile/meta); the bare enum when meta has none. */
export function presentationOptions(meta: ProfileMeta | undefined): PresentationOptions {
  const pm = meta?.practical?.presentation;
  const kinds = (pm?.decision_kinds ?? [])
    .filter((o): o is PracticalOption => !!o && typeof o.value === "string")
    .map((o) => ({ value: o.value, label: typeof o.label === "string" && o.label ? capitalise(o.label) : o.value }));
  return {
    modalities: practicalOptions(meta, "presentation"),
    kinds: kinds.length ? kinds : DECISION_KINDS.map((k) => ({ value: k, label: k })),
    selfStatedOnly: Array.isArray(pm?.self_stated_only) ? pm.self_stated_only : [],
  };
}

/** A stored presentation as labelled lines in registry order; [] when unset or unreadable. */
export function presentationLines(
  value: PresentationValue | null | undefined,
  meta: ProfileMeta | undefined,
): { key: "modality" | "kinds"; label: string; words: string }[] {
  if (!value || typeof value !== "object") return [];
  const o = presentationOptions(meta);
  const out: { key: "modality" | "kinds"; label: string; words: string }[] = [];
  const modality = o.modalities.find((m) => m.value === value.modality);
  if (modality) out.push({ key: "modality", label: PRESENTATION_WORDS.modality, words: modality.label });
  const kinds = Array.isArray(value.decide_by_seeing) ? value.decide_by_seeing : [];
  const named = o.kinds.filter((k) => kinds.includes(k.value as never)).map((k) => k.label.toLowerCase());
  if (named.length) out.push({ key: "kinds", label: PRESENTATION_WORDS.kinds, words: named.join(", ") });
  return out;
}

/**
 * The value an edit writes: `modality` and `decide_by_seeing` as given
 * (kinds in registry order), or null when both are empty — null clears, an
 * empty object is refused by the server.
 */
export function presentationValue(
  modality: string | null | undefined,
  kinds: readonly string[],
): PresentationValue | null {
  const ordered = DECISION_KINDS.filter((k) => kinds.includes(k));
  const out: PresentationValue = {};
  if (modality) out.modality = modality as PresentationValue["modality"];
  if (ordered.length) out.decide_by_seeing = ordered;
  return Object.keys(out).length ? out : null;
}

/**
 * A stored presentation as the editor and the You card read it: known values
 * only, kinds in registry order; null when unset or unreadable (a stored bad
 * value renders nothing, as every server-side reader does).
 */
export function readPresentation(raw: unknown): PresentationValue | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return null;
  const r = raw as { modality?: unknown; decide_by_seeing?: unknown };
  const modality = PRESENTATION_MODALITIES.find((m) => m === r.modality) ?? null;
  const kinds = Array.isArray(r.decide_by_seeing) ? r.decide_by_seeing.filter((k): k is string => typeof k === "string") : [];
  return presentationValue(modality, kinds);
}

/**
 * The OWNER's PATCH body (Settings › Communication). PATCH /api/onboarding/profile
 * DEEP-merges and a null inside removes that key (onboarding._deep_merge), so
 * both keys are always sent — null when absent — and the stored value becomes
 * exactly `value`. A null value clears it whole.
 */
export function ownerPresentationPatch(value: PresentationValue | null): {
  presentation: { modality: string | null; decide_by_seeing: string[] | null } | null;
} {
  if (!value) return { presentation: null };
  return {
    presentation: {
      modality: value.modality ?? null,
      decide_by_seeing: value.decide_by_seeing?.length ? [...value.decide_by_seeing] : null,
    },
  };
}
