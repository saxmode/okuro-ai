/**
 * PEOPLE-NG — a person's profile in plain words (r1 FINAL §7, critique M6).
 *
 * THE WORDS COME FROM THE REGISTRY, NOT FROM THE MEASUREMENT. A slider's
 * label and its two poles (`/profile/meta`: label · left · right, from
 * `peer/profile_v2/registry.py`) are stable; the instruction a value sends
 * (`effective.ops`) is gated by the L1 allowlist, which flipped 6 of 26
 * poles between two runs (todo 9f54b7a6). So a person's description depends
 * only on the stored value:
 *
 *   1 / 5   the pole itself       "Essentials only"
 *   2 / 4   leaning               "Leans to essentials only"
 *   3       the middle            "Depth: middle"
 *   unset   not known             listed once, under "Not known (N)"
 *
 * Owner level only (L1 = A): the values these words describe are never
 * served to agents, so nothing here runs on the agent level.
 */

import type { RenderRefusal, RenderSurface, TopicLine } from "@/lib/people-ng-owner-api";
import type { PracticalValues, ProfileMeta, SliderMeta } from "@/lib/profile-v2-api";
import {
  ACCESS_LABEL,
  ADDRESS_LABEL,
  COMFORT_LABEL,
  LENGTH_LABEL,
  capitalise,
  labelOf,
  practicalOptions,
  presentationLines,
} from "../profile/words";

/** One slider value in words, or null when it is unset. */
export function valueWords(slider: Pick<SliderMeta, "label" | "left" | "right">, value: number | null | undefined): string | null {
  if (value == null) return null;
  if (value <= 1) return capitalise(slider.left);
  if (value >= 5) return capitalise(slider.right);
  if (value === 2) return `Leans to ${slider.left}`;
  if (value === 4) return `Leans to ${slider.right}`;
  return `${slider.label}: middle`;
}

export type WordRow = { key: string; label: string; value: number; words: string };

/**
 * Every slider of the registry, in its order: the set ones as words, the
 * unset ones by label. `valueOf` reads the stored value of a key.
 */
export function profileWords(
  meta: ProfileMeta | undefined,
  valueOf: (key: string) => number | null | undefined,
): { known: WordRow[]; unknown: { key: string; label: string }[] } {
  const known: WordRow[] = [];
  const unknown: { key: string; label: string }[] = [];
  for (const group of meta?.groups ?? []) {
    for (const s of group.sliders) {
      const v = valueOf(s.key);
      const words = valueWords(s, v);
      if (v == null || words == null) unknown.push({ key: s.key, label: s.label });
      else known.push({ key: s.key, label: s.label, value: v, words });
    }
  }
  return { known, unknown };
}

/** "Not known (3): focus, depth, pace" — the registry's labels, lower-case. */
export function unknownLine(unknown: readonly { label: string }[]): string {
  if (unknown.length === 0) return "";
  return `Not known (${unknown.length}): ${unknown.map((u) => u.label.toLowerCase()).join(", ")}`;
}

/** The label meta gives a format value ("page" → "Page"), or this file's fallback. */
function formatLabel(meta: ProfileMeta | undefined, value: string): string {
  return practicalOptions(meta, "formats").find((o) => o.value === value)?.label ?? labelOf({}, value);
}

function lengthText(meta: ProfileMeta | undefined, v: PracticalValues["length"]): string {
  const label = practicalOptions(meta, "length").find((o) => o.value === v)?.label ?? labelOf(LENGTH_LABEL, v);
  return `${label} to read`;
}

function languageText(v: PracticalValues["language"]): string {
  return v.map((l) => `${l.lang} (${labelOf(COMFORT_LABEL, l.comfort).toLowerCase()})`).join(", ");
}

function addressText(v: PracticalValues["address_form"]): string {
  return Object.entries(v)
    .map(([lang, form]) => `${labelOf(ADDRESS_LABEL, form).toLowerCase()} in ${lang}`)
    .join(", ");
}

function formatsText(meta: ProfileMeta | undefined, v: PracticalValues["formats"]): string {
  const parts: string[] = [];
  if (v.required.length) parts.push(`only ${v.required.map((f) => formatLabel(meta, f).toLowerCase()).join(" or ")}`);
  if (v.preferred.length) parts.push(v.preferred.map((f) => formatLabel(meta, f).toLowerCase()).join(" or "));
  if (v.never.length) parts.push(`never ${v.never.map((f) => formatLabel(meta, f).toLowerCase()).join(" or ")}`);
  return parts.join(" · ");
}

/**
 * A practical value as one plain line. Access needs say only how many there
 * are: their names show on a deliberate open (consent, r1 §7). Presentation
 * reads in the same registry words as the Profile and the You card.
 *
 * EXHAUSTIVE: a new practical key fails `tsc` here instead of rendering an
 * empty line (PEOPLE-PORT W3 review mn1 — a silent `default` hid presentation).
 */
export function practicalWords<K extends keyof PracticalValues>(
  meta: ProfileMeta | undefined,
  key: K,
  value: PracticalValues[K],
): string {
  const k: keyof PracticalValues = key;
  switch (k) {
    case "length":
      return lengthText(meta, value as PracticalValues["length"]);
    case "language":
      return languageText(value as PracticalValues["language"]);
    case "address_form":
      return addressText(value as PracticalValues["address_form"]);
    case "formats":
      return formatsText(meta, value as PracticalValues["formats"]);
    case "access_needs": {
      const n = (value as PracticalValues["access_needs"]).needs.length;
      return `Access needs: ${n}`;
    }
    case "presentation":
      return presentationLines(value as PracticalValues["presentation"], meta)
        .map((l) => `${l.label}: ${l.words}`)
        .join(" · ");
    default: {
      const unhandled: never = k;
      return unhandled;
    }
  }
}

/** The access needs by name, for the deliberate open. */
export function accessNeedNames(value: PracticalValues["access_needs"]): string[] {
  return value.needs.map((n) => labelOf(ACCESS_LABEL, n));
}

/**
 * What the locked "How to reach" part holds — every kind of value in it is
 * named, so a locked reader knows it is there (sweep review d3: presentation
 * was missing).
 */
export const REACH_LOCKED = "their language, preferred forms, how things are shown to them and contact details";

// ── "Profile lines sent to the AI" (PEOPLE-PORT W1) ─────────────────────────

/** Instruction text, labelled as what the AI is told — never as a description of the person. */
export const AI_WORDS = {
  open: "Profile lines sent to the AI",
  hide: "Hide",
  topicsTitle: "May also be sent: topic lines from the knowledge map",
  topicsWhen:
    "One line per topic a text touches, as sent for a text clearly about it — a looser match gets more explanation.",
  closeArea: "A topic close to one of the areas above may get that area's line instead.",
  // Review m2: topic lines are v1 data; the N1 hold-out covers profile values only (memory 230fa924).
  olderProfile: "From the older profile — not covered by 'Held back'.",
  perHat: "These are the lines for all hats; a hat's own values change them (Edit › Profile).",
} as const;

/** The render gates (cognitive_profile.RENDER_GATES) in the owner's words. */
export const REFUSING_SURFACE: Record<RenderSurface, string> = {
  text: "texts",
  deck: "motion decks",
  prism: "prism decks",
  resonance: "resonance renders",
};

/** A safety-constraint kind (cognitive_profile.SAFETY_CONSTRAINT_KINDS, or its markers) in words. */
export function constraintWords(kind: string): string {
  if (kind === "unknown") return "a kind okuro does not know";
  const [base, marker] = kind.split(":");
  const words = (base ?? kind).replace(/_/g, " ");
  return marker === "invalid_ref" ? `${words} (its target cannot be read)` : words;
}

/** Which renders refuse, and why — per surface: the others still render. */
export function refusalLine(name: string, refusal: RenderRefusal): string {
  const where = refusal.surfaces.map((s) => REFUSING_SURFACE[s]).join(", ");
  const kinds = refusal.kinds.map(constraintWords).join(", ");
  return `Renders for ${name} refuse (${where}): a safety constraint okuro cannot honour yet (${kinds}). Those renders send nothing while it stands.`;
}

/**
 * The topic lines as the owner reads them: lines with a basis one by one; the
 * survey topics' "nothing known" lines grouped by their identical text.
 */
export function topicGroups(lines: readonly TopicLine[]): {
  known: TopicLine[];
  unknown: { labels: string[]; says: string }[];
} {
  const known = lines.filter((l) => l.basis !== "unknown");
  const bySays = new Map<string, string[]>();
  for (const l of lines) if (l.basis === "unknown") bySays.set(l.says, [...(bySays.get(l.says) ?? []), l.label]);
  return { known, unknown: [...bySays].map(([says, labels]) => ({ labels, says })) };
}
