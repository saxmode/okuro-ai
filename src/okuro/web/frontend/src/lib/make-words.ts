// <!-- AGENT_HEADER
// role: code
// purpose: The words PRODUCE says, as pure functions: Auto's guess of the
//   ability from what the user typed, the estimate line under the Make box,
//   the inline set-up card's line, and Made's detail line. Pure so every
//   sentence the user reads is pinned by a test.
// index: guessAbility | guessWithInput | aboutTime | wallTime | estimateLine | setupLine | madeWhen | detailLine
//   | Prompt Sets: resultNouns | ruleWords | countLine | compareLine | moreRows
//   | timeWords | translationWords | recipeWords | LIST_DELETED | listDeletedLine
//   | prunedLine | kindNouns (a Made kind's result nouns — compare group, Try other models)
// AGENT_HEADER_END -->
import type {
  AbilityId, Estimate, MadeItem, MadeKind, RunEstimate, RunTranslations, SetRule, SetupOffer,
} from "./make-api";

/**
 * AUTO'S GUESS — which ability the words ask for, shown as the selected chip
 * BEFORE anything runs ("slow motion" means Film). First match wins, in this
 * order: the rarer, more specific intents first, so "a song about a picture"
 * is Compose and "animate this photo" is Film. Plain descriptive words ("a red
 * fox in snow") are a picture — that is what most people mean when they
 * describe a thing; a question or an instruction to write is Write.
 */
const RULES: ReadonlyArray<readonly [AbilityId, RegExp]> = [
  ["shape", /\b(3d|3-d|three[- ]d(imensional)?|mesh|sculpt(ure)?|figurine|printable|\.glb|\.obj)\b/],
  ["compose", /\b(music|song|melody|tune|jingle|soundtrack|beat|piano piece|symphony|lo-?fi|chords?|compose)\b/],
  ["listen", /\b(transcribe|transcript(ion)?|speech to text|what (is|was) said)\b/],
  ["see", /\b(what('?s| is) in (this|the) (picture|image|photo|screenshot)|describe (this|the) (picture|image|photo|screenshot)|read (this|the) screenshot)\b/],
  ["film", /\b(video|clip|film|movie|animat(e|ed|ion)|slow[- ]?motion|time-?lapse|footage|cinematic shot|camera (pans?|zooms?|moves?)|\d+\s*(s|sec|secs|seconds)\b)/],
  ["speak", /\b(read (this |it )?aloud|say this|voice ?over|narrat(e|ion)|speak|pronounce|in a (calm |deep |warm )?voice|text to speech)\b/],
  ["write", /\b(write|draft|email|letter|essay|summar(y|ise|ize)|translate|explain|poem|story|list of|code|function|script|blog|tweet|reply|rewrite|outline)\b/],
  ["draw", /\b(picture|image|photo(graph)?|draw(ing)?|paint(ing)?|illustrat(e|ion)|logo|poster|portrait|sketch|icon|wallpaper|render)\b/],
];

export function guessAbility(words: string): AbilityId | null {
  const w = words.toLowerCase().trim();
  if (!w) return null;
  for (const [id, re] of RULES) if (re.test(w)) return id;
  // A question gets an answer; a description gets a picture.
  return /\?\s*$/.test(w) ? "write" : "draw";
}

/**
 * Auto's guess when a file was dropped (p7): a sound or video is something to
 * write down (Listen); a picture is something to build in 3D when the words
 * say so (Shape), a clip's starting picture when they ask for motion (Film),
 * something to look at and answer about when there are no words or they ask a
 * question (See) — and any other words ask to CHANGE the picture (owner
 * 2026-11-04): `alter`, the Module the page found that alters a picture with a
 * model that can, else no guess (the person chooses). Never a description of
 * the picture in place of a change.
 */
export function guessWithInput(words: string, input: "picture" | "sound" | null,
  alter: AbilityId | null = null): AbilityId | null {
  if (input === "sound") return "listen";
  if (input === "picture") {
    // "animate this" with a picture: a clip that starts from it
    const g = guessAbility(words);
    if (g === "shape" || g === "film") return g;
    const w = words.toLowerCase().trim();
    if (!w || g === "see" || /\?\s*$/.test(w)) return "see";
    return alter;
  }
  return guessAbility(words);
}

/** "about 5 s" · "about 2 min" · "about 1 h 10 min" — rounded, never exact-looking. */
export function aboutTime(seconds: number): string {
  if (seconds < 60) return `about ${Math.max(1, Math.round(seconds))} s`;
  const min = Math.round(seconds / 60);
  if (min < 60) return `about ${min} min`;
  const h = Math.floor(min / 60);
  const m = min % 60;
  return m ? `about ${h} h ${m} min` : `about ${h} h`;
}

/** A measured wall time, exact: "52 s" · "1 min 52 s". */
export function wallTime(seconds: number): string {
  const s = Math.round(seconds);
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  const r = s % 60;
  return r ? `${m} min ${r} s` : `${m} min`;
}

/**
 * The line under the Make box: "Film · 6 seconds · about 2 min on this
 * computer · + about 1 min to start". The time part appears ONLY with a
 * measured estimate, the start part only with a measured cold start while
 * the engine is not loaded — no measurement, no time (never a constant).
 */
export function estimateLine(
  abilityName: string,
  ability: AbilityId,
  settings: Record<string, number | string> | undefined,
  estimate: Estimate | null | undefined,
  startSeconds?: number | null,
): string {
  const parts = [abilityName];
  if ((ability === "film" || ability === "compose") && settings?.seconds) {
    parts.push(`${settings.seconds} ${settings.seconds === 1 ? "second" : "seconds"}`);
  } else if (ability === "draw") {
    const n = Number(settings?.count) || 1;
    parts.push(n === 1 ? "1 picture" : `${n} pictures`);
  } else if (ability === "shape") {
    parts.push("1 3D object");
  }
  if (estimate && Number.isFinite(estimate.seconds)) {
    parts.push(`${aboutTime(estimate.seconds)} on this computer`);
  }
  // Only when nothing of this ability is loaded AND a cold start was measured.
  if (startSeconds && Number.isFinite(startSeconds)) {
    parts.push(`+ ${aboutTime(startSeconds)} to start`);
  }
  return parts.join(" · ");
}

const gb = (n: number) => `${n >= 10 ? Math.round(n) : Math.round(n * 10) / 10} GB`;

/**
 * The set-up card's line: "Adds music making. Download 8 GB · about 8 min ·
 * 130 GB free after." Each part only when known; unknown parts are left out,
 * not guessed.
 */
export function setupLine(offer: SetupOffer): string {
  const bits: string[] = [];
  if (offer.size_gb) bits.push(`Download ${gb(offer.size_gb)}`);
  if (offer.time_s) bits.push(aboutTime(offer.time_s));
  if (offer.free_after_gb != null) bits.push(`${gb(offer.free_after_gb)} free after`);
  else if (offer.free_gb != null) bits.push(`${gb(offer.free_gb)} free`);
  const tail = bits.length ? ` ${bits.join(" · ")}.` : "";
  return `${offer.adds}${tail}`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

export function parseWhen(iso: string): Date | null {
  // Store timestamps come as "2026-09-26 10:00:00" (UTC, no zone) or ISO with Z.
  const s = iso.includes("T") ? iso : iso.replace(" ", "T") + "Z";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "made today" · "made yesterday" · "made 12 Sep" · "made 12 Sep 2025". */
export function madeWhen(iso: string | null | undefined, now: Date = new Date()): string | null {
  if (!iso) return null;
  const d = parseWhen(iso);
  if (!d) return null;
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86_400_000);
  if (diff === 0) return "made today";
  if (diff === 1) return "made yesterday";
  const base = `made ${d.getDate()} ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === now.getFullYear() ? base : `${base} ${d.getFullYear()}`;
}

// ── Prompt Sets: the count bar and the ask-first card ───────────────────────────────

/** What a run makes, by the Module's OUTPUT kind (never by its name). */
const RESULT_NOUNS: Record<string, readonly [string, string]> = {
  image: ["picture", "pictures"], video: ["clip", "clips"], audio: ["sound", "sounds"],
  text: ["text", "texts"], "3d": ["3D object", "3D objects"],
};

/** "1 picture" · "30 pictures" · "30 results" for an output with no noun. */
export function resultNouns(output: string | null | undefined): (n: number) => string {
  const [one, many] = RESULT_NOUNS[output ?? ""] ?? ["result", "results"];
  return (n) => `${n} ${n === 1 ? one : many}`;
}

/** A Made kind as the output type the result nouns read. */
const KIND_OUTPUT: Record<MadeKind, string> = {
  picture: "image", clip: "video", voice: "audio", music: "audio", text: "text", "3d": "3d",
};

/** "2 pictures" for a Made kind (none: "2 results"). */
export function kindNouns(kind: MadeKind | null | undefined): (n: number) => string {
  return resultNouns(kind ? KIND_OUTPUT[kind] : null);
}

/** A set's rule as its chip reads: "every · 10" · "1 random of 5" ·
 *  "3 random, each its own · of 8" · "3 random in one prompt · of 8" · "fixed · owl". */
export function ruleWords(rule: SetRule, n: number, size: number, fixed: string | null): string {
  if (rule === "every") return `every · ${size}`;
  if (rule === "fixed") return `fixed · ${fixed ?? ""}`;
  if (rule === "together") return `${n} random in one prompt · of ${size}`;
  return n === 1 ? `1 random of ${size}` : `${n} random, each its own · of ${size}`;
}

/** "10 × 1 × 3 = 30 pictures" · "10 × 1 × 3 = 30 · minus 3 excluded = 27 pictures".
 *  One set: "10 pictures". The count is the server's, exact. */
export function countLine(
  factors: readonly number[],
  count: number,
  nominal: number,
  excluded: number,
  noun: (n: number) => string,
): string {
  const head = factors.length > 1 ? `${factors.join(" × ")} = ` : "";
  if (excluded > 0) return `${head}${nominal} · minus ${excluded} excluded = ${noun(count)}`;
  return `${head}${noun(count)}`;
}

/** The same lists in other tools: "the same lists elsewhere: 400 if every
 *  list multiplies · 10 if lists pair by position". */
export function compareLine(cross: number, pair: number): string {
  return `the same lists elsewhere: ${cross} if every list multiplies · ${pair} if lists pair by position`;
}

/** What a set whose list was deleted says — on its chip, its canvas list
 *  node and its rule panel (the server's library.LIST_DELETED). A deleted
 *  list never blocks opening a Prompt (owner 2026-10-19 "B: Prompts never
 *  block"); nothing runs until the set gets another list or leaves. */
export const LIST_DELETED = "this set's list was deleted";

/** The count bar's sentence instead of a count, naming the sets — the same
 *  words expand and propose refuse with (library.deleted_sentence). */
export function listDeletedLine(names: readonly string[]): string {
  const quoted = names.map((n) => `“${n}”`);
  if (quoted.length === 1) return `${quoted[0]}: ${LIST_DELETED} — pick another list or remove the set`;
  const named = `${quoted.slice(0, -1).join(", ")} and ${quoted[quoted.length - 1]}`;
  return `${named}: these sets' lists were deleted — for each, pick another list or remove the set`;
}

/** After a set was pointed at another list: "2 weights / 1 exclusion did not
 *  match the new list and were removed". null when nothing went. */
export function prunedLine(d: { weights: number; exclusions: number }): string | null {
  const parts = [
    d.weights ? `${d.weights} ${d.weights === 1 ? "weight" : "weights"}` : "",
    d.exclusions ? `${d.exclusions} ${d.exclusions === 1 ? "exclusion" : "exclusions"}` : "",
  ].filter(Boolean);
  if (!parts.length) return null;
  return `${parts.join(" / ")} did not match the new list and ${d.weights + d.exclusions === 1 ? "was" : "were"} removed`;
}

/** Under the first rows: "… and 28 more". */
export function moreRows(n: number): string {
  return `… and ${n} more`;
}

/** The ask-first time: "about 5 min — from your last 12 quick runs of this
 *  version", or the server's own sentence when nothing was measured. */
export function timeWords(est: RunEstimate): string {
  return est.seconds != null && Number.isFinite(est.seconds)
    ? `${aboutTime(est.seconds)} — ${est.basis}`
    : est.basis;
}

/** "30 translations · 12 remembered", or that the words go as written. */
export function translationWords(tr: RunTranslations): string {
  if (!tr.translator) return "this Recipe sends your words as written";
  const head = `${tr.prompts} ${tr.prompts === 1 ? "translation" : "translations"}`;
  return tr.remembered ? `${head} · ${tr.remembered} remembered` : head;
}

/** "Recipe version 4". */
export function recipeWords(recipe: { version: number }): string {
  return `Recipe version ${recipe.version}`;
}

/** Made's detail line: "fox clip · Film · 6 s · made today in 1 min 52 s". */
export function detailLine(item: MadeItem, now: Date = new Date()): string {
  const parts = [item.name];
  if (item.ability_name) parts.push(item.ability_name);
  if (item.duration_s) parts.push(`${Math.round(item.duration_s)} s`);
  const when = madeWhen(item.made_at, now);
  if (when) parts.push(item.wall_s ? `${when} in ${wallTime(item.wall_s)}` : when);
  return parts.join(" · ");
}
