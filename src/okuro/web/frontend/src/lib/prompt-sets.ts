// <!-- AGENT_HEADER
// role: code
// purpose: The edits the Make box's chip field makes to the ONE stored Prompt
//   (okuro-produce plan 98062cf7 §1-2; owner decisions 119d44b4 Q4/Q5) as pure
//   functions: Make a set from marked words, a list dropped on a word or a
//   chip, a chip back to plain words, a rule / weight / exclusion change. The
//   field and the canvas (P7) both edit through these, so they cannot drift.
//   The field's text carries each set as an invisible token (MARK id MARK);
//   no other copy of the words exists. Nothing here names a Module, a model or
//   a list, and no word of any language is read for meaning. A Prompt holds
//   any number of sets (owner 2026-11-04: "only two lists per prompt" was a
//   UI bug, never a rule): appendSet is the one "a new set at the end" both
//   the field and the canvas use.
// index: MARK | tokenOf | plainPrompt | docOf | segmentsOf | withDoc | trimRange
//   | touchesSet | wordAt | newSetId | makeSet | appendSet | bindList | prunedBy | unsetSet
//   | changeSet | addExclusion | removeExclusion | setOrder | readingOf | setSlot
//   | newPickSeed | SEED_MAX
// AGENT_HEADER_END -->
import { CATEGORY_SLOTS } from "./palette";
import type { PromptExclusion, PromptModel, PromptSegment, PromptSetSpec } from "./make-api";

/** U+2063 INVISIBLE SEPARATOR — never typed by a person; brackets a set's id. */
export const MARK = "⁣";
const TOKEN_RE = new RegExp(`${MARK}([^${MARK}]+)${MARK}`, "g");

/** The largest pick seed the server takes (2^32 - 1). */
export const SEED_MAX = 4294967295;

export const tokenOf = (setId: string) => `${MARK}${setId}${MARK}`;

/** A Prompt with no sets: the words as one piece. */
export function plainPrompt(words: string, pickSeed: number): PromptModel {
  return {
    name: "", module: null, quality: null, pick_seed: pickSeed,
    segments: [{ text: words }], sets: [], exclusions: [], layout: {},
  };
}

/** The field's text: the words, each set as its token. */
export function docOf(p: Pick<PromptModel, "segments">): string {
  return p.segments.map((s) => (s.set !== undefined ? tokenOf(s.set) : s.text)).join("");
}

/** The segments of a field text: adjacent words merged, empty words dropped,
 *  a token naming no known set dropped. At least one segment, always. */
export function segmentsOf(doc: string, known: ReadonlySet<string>): PromptSegment[] {
  const out: PromptSegment[] = [];
  const text = (raw: string) => {
    const t = raw.split(MARK).join("");   // a stray mark is never a word
    if (!t) return;
    const last = out[out.length - 1];
    if (last && last.set === undefined) out[out.length - 1] = { text: last.text + t };
    else out.push({ text: t });
  };
  let at = 0;
  for (const m of doc.matchAll(TOKEN_RE)) {
    text(doc.slice(at, m.index));
    const id = m[1]!;
    if (known.has(id)) out.push({ set: id });
    at = m.index + m[0].length;
  }
  text(doc.slice(at));
  return out.length ? out : [{ text: "" }];
}

/** A changed field text applied to the Prompt: the segments are read again;
 *  a set whose place is gone leaves the Prompt, with the exclusions naming it. */
export function withDoc(p: PromptModel, doc: string): PromptModel {
  const segments = segmentsOf(doc, new Set(p.sets.map((s) => s.id)));
  const placed = new Set(segments.flatMap((s) => (s.set !== undefined ? [s.set] : [])));
  return {
    ...p,
    segments,
    sets: p.sets.filter((s) => placed.has(s.id)),
    exclusions: p.exclusions.filter((e) => placed.has(e.set) && placed.has(e.with_set)),
  };
}

/** The range without the spaces at its two ends. */
export function trimRange(doc: string, from: number, to: number): [number, number] {
  let a = Math.min(from, to);
  let b = Math.max(from, to);
  while (a < b && /\s/.test(doc[a]!)) a++;
  while (b > a && /\s/.test(doc[b - 1]!)) b--;
  return [a, b];
}

/** True when the range holds or cuts a set's token. */
export function touchesSet(doc: string, from: number, to: number): boolean {
  for (const m of doc.matchAll(TOKEN_RE)) {
    const a = m.index;
    const b = a + m[0].length;
    if (from < b && to > a) return true;
  }
  return doc.slice(from, to).includes(MARK);
}

export const WORD_CHAR = /[\p{L}\p{N}\p{M}'’-]/u;

/** The word around `pos`: letters, digits, apostrophes and hyphens of any
 *  script, never across a set. null when `pos` is on no word. */
export function wordAt(doc: string, pos: number): [number, number] | null {
  for (const m of doc.matchAll(TOKEN_RE)) {
    if (pos > m.index && pos < m.index + m[0].length) return null;   // inside a set
  }
  let a = pos;
  let b = pos;
  while (a > 0 && doc[a - 1] !== MARK && WORD_CHAR.test(doc[a - 1]!)) a--;
  while (b < doc.length && doc[b] !== MARK && WORD_CHAR.test(doc[b]!)) b++;
  return b > a ? [a, b] : null;
}

/** A set id the Prompt does not use yet: s1, s2, … */
export function newSetId(p: Pick<PromptModel, "sets">): string {
  const used = new Set(p.sets.map((s) => s.id));
  let i = 1;
  while (used.has(`s${i}`)) i++;
  return `s${i}`;
}

/** "Make a set": the range [from, to) of the field text becomes a set drawing
 *  from `list` (rule every). from === to inserts the set there. */
export function makeSet(
  p: PromptModel,
  from: number,
  to: number,
  set: { id: string; name: string; list: string },
): PromptModel {
  const doc = docOf(p);
  const spec: PromptSetSpec = {
    id: set.id, name: set.name, list: set.list, rule: "every", n: 1, fixed: null, weights: {},
  };
  const next = { ...p, sets: [...p.sets, spec] };
  return withDoc(next, doc.slice(0, from) + tokenOf(set.id) + doc.slice(to));
}

/** A NEW set reading `list`, at the end of the words (a space before it when
 *  the words do not end in one) — never a change to a set that is there. */
export function appendSet(p: PromptModel, set: { name: string; list: string }): PromptModel {
  const d = docOf(p);
  const sep = d && !/\s$/.test(d) ? " " : "";
  const q = withDoc(p, d + sep);
  const at = d.length + sep.length;
  return makeSet(q, at, at, { id: newSetId(q), name: set.name, list: set.list });
}

/** Point a set at another list. A fixed item the new list does not hold
 *  becomes its first item, so a fixed set never names nothing. The set's
 *  weights and the exclusions naming it keep only the items the new list
 *  holds — a rebind never carries a dead entry (prunedBy counts what went). */
export function bindList(p: PromptModel, setId: string, listId: string, items: readonly string[]): PromptModel {
  const has = new Set(items);
  const next = changeSet(p, setId, (s) => ({
    list: listId,
    fixed: s.fixed !== null && !has.has(s.fixed) ? items[0] ?? s.fixed : s.fixed,
    weights: Object.fromEntries(Object.entries(s.weights).filter(([item]) => has.has(item))),
  }));
  return {
    ...next,
    exclusions: next.exclusions.filter((e) =>
      (e.set !== setId || has.has(e.item)) && (e.with_set !== setId || has.has(e.with_item))),
  };
}

/** What a rebind took away between two states of one Prompt: for each set
 *  whose list changed, the weights it lost and the exclusions naming it that
 *  are gone ("N weights / M exclusions did not match the new list"). */
export function prunedBy(before: PromptModel, after: PromptModel): { weights: number; exclusions: number } {
  const was = new Map(before.sets.map((s) => [s.id, s]));
  const moved = new Set(after.sets.filter((s) => was.has(s.id) && was.get(s.id)!.list !== s.list).map((s) => s.id));
  if (!moved.size) return { weights: 0, exclusions: 0 };
  let weights = 0;
  for (const s of after.sets) {
    if (!moved.has(s.id)) continue;
    weights += Object.keys(was.get(s.id)!.weights).filter((item) => !(item in s.weights)).length;
  }
  const exclusions = before.exclusions.filter((e) =>
    (moved.has(e.set) || moved.has(e.with_set)) && !after.exclusions.some((x) => sameExclusion(x, e))).length;
  return { weights, exclusions };
}

/** A set back to plain words: its place takes `words`; its exclusions go. */
export function unsetSet(p: PromptModel, setId: string, words: string): PromptModel {
  const doc = docOf(p).split(tokenOf(setId)).join(words);
  return withDoc({ ...p, sets: p.sets.filter((s) => s.id !== setId) }, doc);
}

/** Change one set's settings (rule, n, fixed, weights, name, list). */
export function changeSet(
  p: PromptModel,
  setId: string,
  change: Partial<Omit<PromptSetSpec, "id">> | ((s: PromptSetSpec) => Partial<Omit<PromptSetSpec, "id">>),
): PromptModel {
  return {
    ...p,
    sets: p.sets.map((s) => (s.id === setId ? { ...s, ...(typeof change === "function" ? change(s) : change) } : s)),
  };
}

const sameExclusion = (a: PromptExclusion, b: PromptExclusion) =>
  (a.set === b.set && a.item === b.item && a.with_set === b.with_set && a.with_item === b.with_item) ||
  (a.set === b.with_set && a.item === b.with_item && a.with_set === b.set && a.with_item === b.item);

/** "never X with Y" — once, between two different sets. */
export function addExclusion(p: PromptModel, ex: PromptExclusion): PromptModel {
  if (ex.set === ex.with_set || p.exclusions.some((e) => sameExclusion(e, ex))) return p;
  return { ...p, exclusions: [...p.exclusions, ex] };
}

export function removeExclusion(p: PromptModel, ex: PromptExclusion): PromptModel {
  return { ...p, exclusions: p.exclusions.filter((e) => !sameExclusion(e, ex)) };
}

/** The sets in the order they first appear in the words (the server's order). */
export function setOrder(p: Pick<PromptModel, "segments" | "sets">): PromptSetSpec[] {
  const by = new Map(p.sets.map((s) => [s.id, s]));
  const seen = new Map<string, PromptSetSpec>();
  for (const seg of p.segments) {
    const s = seg.set !== undefined ? by.get(seg.set) : undefined;
    if (s && !seen.has(s.id)) seen.set(s.id, s);
  }
  return [...seen.values()];
}

/** The words as one sentence: each set reads as its fixed item or its list's
 *  first item, else its name. */
export function readingOf(
  p: Pick<PromptModel, "segments" | "sets">,
  itemsOf: (listId: string) => readonly string[] | undefined,
): string {
  const by = new Map(p.sets.map((s) => [s.id, s]));
  return p.segments.map((seg) => {
    if (seg.set === undefined) return seg.text;
    const s = by.get(seg.set);
    if (!s) return "";
    if (s.rule === "fixed" && s.fixed) return s.fixed;
    return itemsOf(s.list)?.[0] ?? s.name;
  }).join("");
}

/** The palette slot a set is painted with: by first appearance, five categories. */
export function setSlot(p: Pick<PromptModel, "segments" | "sets">, setId: string): string {
  const i = setOrder(p).findIndex((s) => s.id === setId);
  return CATEGORY_SLOTS[(i < 0 ? 0 : i) % CATEGORY_SLOTS.length]!;
}

/** "Roll again": a new pick seed, drawn here (the server never draws one). */
export function newPickSeed(): number {
  const a = new Uint32Array(1);
  crypto.getRandomValues(a);
  return a[0]!;
}
