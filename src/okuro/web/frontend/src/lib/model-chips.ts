// <!-- AGENT_HEADER
// role: code
// purpose: Model chips in Make, as pure functions (owner decision 672cee4e:
//   "not single choice but multiple choice. whatever chip is active leads to
//   generation … list * chosen models"). The chips of a Module are its READY
//   models (GET /api/make abilities[].models; own ones marked "yours", benched
//   and paid ones marked); no chip on = okuro picks (M1 ladder), one = a pin,
//   two or more = one compare group that asks first (same words, one seed).
//   Here: which chips there are and which are on, what each chip says, the
//   ask-first card's count, time and cost lines, the "okuro picks" and "Made
//   with" sentences. Pure so every sentence is pinned by a test; every time
//   and price is the server's, never a constant.
// index: chipModels | activeModels | CHIPS_SHOWN | shownModels | toggled | chipTags | paidWords | chipTitle
//   | pickReason | madeWithLine | picksLine | compareCount | modelTimeLine
//   | totalTimeLine | recipeVersions | proposalPrompts | costLine | promptWords
//   | promptsByModels | otherModels | tryCount (model shelf M2: "Try other
//   models" from a Made card — the Module's models without the item's own; the
//   ask-first count with the original staying first). M2 fix pass: a Made
//   result's model is ALWAYS the server's `item.model` (make.model_named, the
//   one reader) — madeWithLine and otherModels read it, never `pick`.
// AGENT_HEADER_END -->
import type {
  MadeItem, MadePick, MakeAbility, MakeModel, ManyEstimate, ModelEstimate, ModelPick,
} from "./make-api";
import { aboutTime } from "./make-words";

/**
 * A Module's chips: its READY models. A server without model chips sends no
 * `models`; then the user's own engines are the chips, as the old engine
 * choice offered them. A Module that cannot run now has none.
 */
export function chipModels(a: MakeAbility | undefined): MakeModel[] {
  if (!a?.runnable) return [];
  if (a.models) return a.models;
  return (a.own_engines ?? []).map((e) => ({
    id: e.id, name: e.name, family: e.family, own: true, benched: false, paid: false, price: null,
  }));
}

/** The chips that are on, in the Module's order; ids it no longer lists drop out. */
export function activeModels(models: readonly MakeModel[], on: readonly string[]): MakeModel[] {
  return models.filter((m) => on.includes(m.id));
}

/** How many chips the row shows before "+ N more" (a Module can have many
 *  READY models: 16 Write models filled 15 lines and pushed Make below the
 *  fold at 1440 px, measured 2026-10-19 on the real API). */
export const CHIPS_SHOWN = 6;

/** The chips the row shows: all when opened; else the first CHIPS_SHOWN and
 *  every chip that is on (a chip that is on is never hidden). */
export function shownModels(
  models: readonly MakeModel[], on: readonly string[], all: boolean, limit = CHIPS_SHOWN,
): { shown: MakeModel[]; hidden: number } {
  if (all || models.length <= limit) return { shown: [...models], hidden: 0 };
  const shown = models.filter((m, i) => i < limit || on.includes(m.id));
  return { shown, hidden: models.length - shown.length };
}

/** One chip pressed: on becomes off, off becomes on (kept in press order). */
export function toggled(on: readonly string[], id: string): string[] {
  return on.includes(id) ? on.filter((x) => x !== id) : [...on, id];
}

/** "paid" when the route's price is known, else "paid route, price unknown". */
export function paidWords(m: Pick<MakeModel, "paid" | "price">): string | null {
  if (!m.paid) return null;
  return m.price ? "paid" : "paid route, price unknown";
}

/** What a chip says after its name: yours · benched · paid. */
export function chipTags(m: MakeModel): string[] {
  const tags: string[] = [];
  if (m.own) tags.push("yours");
  if (m.benched) tags.push("benched");
  const paid = paidWords(m);
  if (paid) tags.push(paid);
  return tags;
}

/** The chip's tooltip: what each mark means for this make. */
export function chipTitle(m: MakeModel): string {
  const bits: string[] = [];
  if (m.own) bits.push("From your own files.");
  if (m.benched) bits.push("Benched: okuro does not pick it, but this chip runs it.");
  if (m.paid) bits.push(m.price ? `A paid route: ${m.price}.` : "A paid route; its price is unknown.");
  return bits.join(" ");
}

/** The server's pick sentence without the model's name in front ("FLUX — the
 *  suggestion for Draw." -> "the suggestion for Draw."). */
export function pickReason(p: Pick<MadePick, "name" | "says">): string {
  const head = p.name ? `${p.name} — ` : "";
  return head && p.says.startsWith(head) ? p.says.slice(head.length) : p.says;
}

/**
 * A Made card's line, the model from the server's `item.model` (the one
 * reader) and the why from its pick: "Made with FLUX · you picked it for this
 * make." · "Made with kokoro" (made before picks were kept: no why) · "Made
 * with Cloud assistant" (the record says cloud) · "Model not recorded" (the
 * server's words when the record names none). Null when the item carries no
 * model at all.
 */
export function madeWithLine(item: Pick<MadeItem, "model" | "pick">): string | null {
  const m = item.model;
  if (!m) return null;
  if (m.id === null) return m.name.charAt(0).toUpperCase() + m.name.slice(1);
  const why = !m.cloud && item.pick?.says ? pickReason(item.pick) : "";
  return why ? `Made with ${m.name} · ${why}` : `Made with ${m.name}`;
}

/** No chip on: "okuro picks: FLUX — the suggestion for Draw." */
export function picksLine(pick: Pick<ModelPick, "says">): string {
  return `okuro picks: ${pick.says}`;
}

/** The ask-first count: "12 pictures · 3 models × 4 each · the same words, one seed". */
export function compareCount(models: number, perMake: number, noun: (n: number) => string): string {
  const each = perMake > 1 ? ` × ${perMake} each` : "";
  return `${noun(models * perMake)} · ${models} models${each} · the same words, one seed`;
}

/** A basis that is a code, not words for the person ("test" · "past"). */
const BASIS_CODES = new Set(["test", "past"]);
const words = (basis: string | null | undefined) => (basis && !BASIS_CODES.has(basis) ? basis : null);

/** One model's time: "FLUX · about 40 s + about 20 s to load · from your last
 *  4 runs of this model" — the basis exactly as the server wrote it (it says
 *  "load time unknown" when a load counts as 0); unmeasured: the server's
 *  "time unknown — never measured here". */
export function modelTimeLine(e: Pick<ModelEstimate, "name" | "seconds" | "load_s"> & { basis?: string | null }): string {
  const said = words(e.basis);
  if (e.seconds == null || !Number.isFinite(e.seconds)) return `${e.name} · ${said ?? "time unknown"}`;
  const load = e.load_s && Number.isFinite(e.load_s) ? ` + ${aboutTime(e.load_s)} to load` : "";
  return `${e.name} · ${aboutTime(e.seconds)}${load}${said ? ` · ${said}` : ""}`;
}

/** The sum: "about 3 min · 3 models one after another, each with one model
 *  load" — the basis as the server wrote it (it names unknown models and
 *  unmeasured loads), never rebuilt here. */
export function totalTimeLine(est: Pick<ManyEstimate, "seconds" | "basis">): string {
  const said = words(est.basis);
  if (est.seconds != null && Number.isFinite(est.seconds)) {
    return said ? `${aboutTime(est.seconds)} · ${said}` : aboutTime(est.seconds);
  }
  return said ?? "time unknown";
}

/** Each model's pinned Recipe version: "FLUX: Recipe version 2 · SDXL: Recipe version 5". */
export function recipeVersions(per: readonly { name: string; recipe: { version: number } }[]): string {
  return per.map((p) => `${p.name}: Recipe version ${p.recipe.version}`).join(" · ");
}

/** The prompts of a proposal over several models: each model's row count,
 *  when they all agree (prompt-major rows: every prompt on every model). */
export function proposalPrompts(per: readonly { count?: number }[]): number | null {
  const counts = per.map((p) => p.count);
  if (!counts.length || counts.some((c) => c == null)) return null;
  return counts.every((c) => c === counts[0]) ? counts[0]! : null;
}

/**
 * What the paid routes cost: "paid: Cloud X $0.04 a picture · Cloud Y price
 * unknown", or "no paid route". The price is the estimate's when it has one,
 * else the chip's.
 */
export function costLine(models: readonly MakeModel[], per: readonly ModelEstimate[] = []): string {
  const priceOf = new Map(per.map((e) => [e.model, e.price]));
  const paid = models.filter((m) => m.paid);
  if (!paid.length) return "no paid route";
  return `paid: ${paid.map((m) => `${m.name} ${priceOf.get(m.id) ?? m.price ?? "price unknown"}`).join(" · ")}`;
}

/** "3 prompts" · "1 prompt". */
export function promptWords(n: number): string {
  return `${n} ${n === 1 ? "prompt" : "prompts"}`;
}

/**
 * A Prompt Set run with model chips: "3 prompts × 2 models = 6 pictures"
 * ("Try 3 first" counts PROMPTS; each runs on every model). The count is the
 * server's; the breakdown only when the prompts it proposed times the models
 * make that count — never made up.
 */
export function promptsByModels(prompts: number, models: number, count: number, noun: (n: number) => string): string {
  if (models > 1 && prompts * models === count) {
    return `${promptWords(prompts)} × ${models} models = ${noun(count)}`;
  }
  return models > 1 ? `${noun(count)} · ${models} models` : noun(count);
}

/** "Try other models" on a Made item: its Module's models without the one
 *  that made it — the server's `item.model`, exactly what POST
 *  /api/make/from/{id}?action=compare refuses as the item's own (an item made
 *  before picks were kept included). A record naming no model refuses none. */
export function otherModels(models: readonly MakeModel[], item: Pick<MadeItem, "model">): MakeModel[] {
  const own = item.model?.id ?? null;
  return own === null ? [...models] : models.filter((m) => m.id !== own);
}

/** Its ask-first count: "4 pictures · 2 other models × 2 each · the same
 *  words and seed as this one, which stays first". */
export function tryCount(models: number, perMake: number, noun: (n: number) => string): string {
  const each = perMake > 1 ? ` × ${perMake} each` : "";
  const other = models === 1 ? "other model" : "other models";
  return `${noun(models * perMake)} · ${models} ${other}${each} · the same words and seed as this one, which stays first`;
}
