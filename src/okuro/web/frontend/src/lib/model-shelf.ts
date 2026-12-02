// <!-- AGENT_HEADER
// role: code
// purpose: The model shelf's screens (okuro-produce plan 4697741f M4; owner
//   decisions a53b0c2e, 53352c1a, d4d2e134, 8e360ef3, 1c3348c3) as pure
//   functions, so every sentence is pinned by a test. The KIND CHIP's words
//   (the user's kind, else okuro's guess from the words, else "unsure" — never
//   a block), which kind a make may send (only one of the Module's CONFIRMED
//   kinds), the model card's lines (good at from the research report with its
//   section link, speed with the server's basis words, ratings and wins per
//   kind, marks), Change it's format row ("Re-make as <label>": the label is
//   the SERVER's when it sends one, else the raw value — never built here),
//   the kinds editor's draft rows, and the server's refusal in its own words.
//   No model, platform or kind name is written here: every name is data.
// index: KIND_UNSURE | kindChipText | sendableKind | guessWords | goodAtLines | lineHref
//   | candidatesOf | weaknessLines | speedLine | ratingLine | winLine | cardMarks | favouriteKinds
//   | formatOptions | remakeLabel | extendLabel | refusal | DraftKind | draftOf
//   | moveDraft | draftBody | draftChanged | KINDS_RULE
// AGENT_HEADER_END -->
import { ApiError } from "./api";
import type {
  FormatScalar, GoodAt, GoodAtCandidates, GoodAtLine, ModelFacts, ModuleKinds, ResultFormat,
  ShelfKind, ShelfSpeed, Weakness,
} from "./make-api";
import { aboutTime } from "./make-words";
import { engineWords } from "./readiness";
import { errorParts } from "./error-toast";

/** The kind chip when okuro has no kind for this make (the server's word). */
export const KIND_UNSURE = "unsure";

/** The server's rule for a kinds list, said where the list is edited. */
export const KINDS_RULE = "Any change to the list clears its confirmation: okuro guesses no kind "
  + "until you confirm the list again.";

/**
 * The kind chip's words: "kind: <the kind you set>", else "kind: <okuro's
 * guess>", else "kind: …" while okuro reads the words, else "kind: unsure".
 */
export function kindChipText(s: {
  chosen?: Pick<ShelfKind, "name"> | null;
  guessed?: string | null;
  asking?: boolean;
}): string {
  if (s.chosen) return `kind: ${s.chosen.name}`;
  if (s.guessed) return `kind: ${s.guessed}`;
  if (s.asking) return "kind: …";
  return `kind: ${KIND_UNSURE}`;
}

/** The kind a make may send: the user's, only while it is one of the
 *  Module's CONFIRMED kinds (the server refuses any other); else none. */
export function sendableKind(kinds: ModuleKinds | null | undefined, chosen: string | null | undefined): ShelfKind | null {
  if (!kinds?.confirmed || !chosen) return null;
  return kinds.kinds.find((k) => k.id === chosen) ?? null;
}

/** The words the pick preview may read to guess the kind: only when the
 *  Module has confirmed kinds and the user set none — otherwise "" (the
 *  ladder alone: nothing is guessed, no language model is asked). */
export function guessWords(kinds: ModuleKinds | null | undefined, chosen: ShelfKind | null, words: string): string {
  return kinds?.confirmed && kinds.kinds.length > 0 && !chosen ? words.trim() : "";
}

/** The good-at lines as {text, section, anchor}: the server's M4a lines, or
 *  M3's plain strings (no section known). */
export function goodAtLines(g: Pick<GoodAt, "lines"> | null | undefined): GoodAtLine[] {
  return (g?.lines ?? []).map((l) =>
    typeof l === "string" ? { text: l, section: null, anchor: null } : { ...l, section: l.section ?? null, anchor: l.anchor ?? null });
}

/** A line's link into the report: the server's page link, at the line's
 *  section when it has one; null without the server's link. */
export function lineHref(href: string | null | undefined, anchor: string | null | undefined): string | null {
  if (!href) return null;
  return anchor ? `${href}#${encodeURIComponent(anchor)}` : href;
}

/** GET …/good-at/candidates answered as a list or as {candidates, says}. */
export function candidatesOf(a: GoodAtCandidates | GoodAtLine[] | null | undefined): GoodAtCandidates {
  if (!a) return { candidates: [] };
  return Array.isArray(a) ? { candidates: a } : { ...a, candidates: a.candidates ?? [] };
}

/** A model's weaknesses as {text, evidence}: the Recipe's stored objects, or
 *  plain strings (no evidence known). */
export function weaknessLines(ws: readonly Weakness[] | null | undefined): { text: string; evidence: string | null }[] {
  return (ws ?? []).map((w) => (typeof w === "string"
    ? { text: w, evidence: null }
    : { text: String(w?.text ?? ""), evidence: w?.evidence ? String(w.evidence) : null }))
    .filter((w) => w.text.trim() !== "");
}

/** One quality's speed: "about 12 s · <the server's basis>" — the basis as
 *  the server wrote it ("time unknown — never measured here"). */
export function speedLine(s: ShelfSpeed | null | undefined): string {
  if (!s) return "time unknown";
  if (s.seconds == null || !Number.isFinite(s.seconds)) return s.basis;
  return s.basis ? `${aboutTime(s.seconds)} · ${s.basis}` : aboutTime(s.seconds);
}

/** "illustration: 2 up · 1 down" (the kind's name, or "kind not recorded"). */
export function ratingLine(r: { name: string; up: number; down: number }): string {
  return `${r.name}: ${r.up} up · ${r.down} down`;
}

/** "illustration: 3 wins (1 thumb up, 2 compare picks)". */
export function winLine(w: { name: string; wins: number; thumbs: number; compares: number }): string {
  const parts = [
    w.thumbs ? `${w.thumbs} ${w.thumbs === 1 ? "thumb up" : "thumbs up"}` : "",
    w.compares ? `${w.compares} ${w.compares === 1 ? "compare pick" : "compare picks"}` : "",
  ].filter(Boolean);
  return `${w.name}: ${w.wins} ${w.wins === 1 ? "win" : "wins"}${parts.length ? ` (${parts.join(", ")})` : ""}`;
}

/** The kinds this model is the favourite for, by name, in the list's order. */
export function favouriteKinds(f: Pick<ModelFacts, "favourite_for">, kinds: readonly Pick<ShelfKind, "id" | "name">[]): string[] {
  return kinds.filter((k) => f.favourite_for.includes(k.id)).map((k) => k.name);
}

/** What a card says after the model's name: yours · benched · favourite for … · its state. */
export function cardMarks(f: Pick<ModelFacts, "own" | "benched" | "favourite_for" | "status">,
  kinds: readonly Pick<ShelfKind, "id" | "name">[]): string[] {
  const marks: string[] = [];
  if (f.own) marks.push("yours");
  if (f.benched) marks.push("benched");
  const fav = favouriteKinds(f, kinds);
  if (fav.length) marks.push(`favourite for ${fav.join(", ")}`);
  if (f.status && f.status !== "ready") marks.push(engineWords(f.status));
  return marks;
}

/** The most values a range format shows as buttons without the server's own
 *  list — the rule Make already uses for a Module's knobs (make-tab moduleKnobs). */
const RANGE_SHOWN = 10;

/**
 * One button per value of a format: {value, label}. The label is the
 * server's when it sends one (model shelf M4a), else the raw value as it is
 * — never a unit or a word made up here. A range lists the server's values;
 * without them its whole span, only while it is short.
 */
export function formatOptions(f: Pick<ResultFormat, "kind" | "values" | "range">): { value: FormatScalar; label: string }[] {
  const vals = f.values ?? [];
  if (vals.length) {
    return vals.map((v) => (typeof v === "object" && v !== null
      ? { value: v.value, label: v.label || String(v.value) }
      : { value: v, label: String(v) }));
  }
  if (f.kind === "range" && f.range && f.range[1] - f.range[0] <= RANGE_SHOWN) {
    const [lo, hi] = f.range;
    return Array.from({ length: hi - lo + 1 }, (_, i) => ({ value: lo + i, label: String(lo + i) }));
  }
  return [];
}

export function remakeLabel(label: string): string {
  return `Re-make as ${label}`;
}

export function extendLabel(label: string): string {
  return `Extend to ${label}`;
}

/** The server's refusal in its own words ("owner_action needs the owner's web
 *  UI session …"), else the error's message. */
export function refusal(e: unknown): string {
  if (e instanceof ApiError || e instanceof Error) return e.message;
  return errorParts(e).message;
}

/** One row of the kinds editor: a kind being edited (`id` kept for a kind
 *  that is stored, so its favourite stays with it). */
export interface DraftKind {
  key: string;
  id?: string;
  name: string;
  description: string;
}

let draftSeq = 0;
/** A new row's key (never sent). */
export function draftKey(): string {
  draftSeq += 1;
  return `k${draftSeq}`;
}

export function draftOf(kinds: readonly Pick<ShelfKind, "id" | "name" | "description">[]): DraftKind[] {
  return kinds.map((k) => ({ key: `id:${k.id}`, id: k.id, name: k.name, description: k.description ?? "" }));
}

/** Move row `i` one place up (-1) or down (+1). */
export function moveDraft(rows: readonly DraftKind[], i: number, by: -1 | 1): DraftKind[] {
  const j = i + by;
  if (i < 0 || j < 0 || i >= rows.length || j >= rows.length) return [...rows];
  const out = [...rows];
  [out[i], out[j]] = [out[j]!, out[i]!];
  return out;
}

/** The body PUT / confirm send: {id?, name, description} in order. */
export function draftBody(rows: readonly DraftKind[]): { id?: string; name: string; description: string }[] {
  return rows.map((r) => ({ ...(r.id ? { id: r.id } : {}), name: r.name.trim(), description: r.description.trim() }));
}

/** The rows differ from the stored list (a save would clear the confirmation). */
export function draftChanged(rows: readonly DraftKind[], stored: readonly Pick<ShelfKind, "id" | "name" | "description">[]): boolean {
  const a = JSON.stringify(draftBody(rows));
  const b = JSON.stringify(draftBody(draftOf(stored)));
  return a !== b;
}
