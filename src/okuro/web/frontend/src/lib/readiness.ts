// <!-- AGENT_HEADER
// role: code
// purpose: ONE READINESS TRUTH (owner 2026-11-18: "what is active, what can be
//   used — a dummy user needs to be able to do this"). The server says, for
//   every Module, whether it is usable, why not in plain words, and the ONE
//   action that fixes it (src/okuro/ai_models/readiness.py) — on every row of
//   GET /api/make and of the Abilities overview. Every surface (Make, Studio's
//   palette and nodes, Abilities, Models) reads THIS object and nothing else
//   for readiness; this file only types it, reads it off a row (an older
//   server's row: its own message), and builds the addresses of the actions.
//   Plus the words for one ENGINE's state (a model's row: Models, a Module's
//   details), one table for both. A READY Module may carry `news`: a model
//   tested here since waits for the owner's go (owner 2026-11-19).
// index: Readiness | ReadinessAction | GoLiveChoice | ChoiceProof | dayOf | choiceSays |
//   ReadinessNews | readinessOf | isReady | newsOf | findModelHref | abilityHref |
//   ENGINE_WORDS | engineWords
// AGENT_HEADER_END -->

export type ReadinessState = "ready" | "busy" | "waiting_for_go" | "needs_model" | "unavailable";

/** One tested version the owner may make live: names for the confirm only. */
export interface GoLiveChoice {
  recipe: string;
  version: number;
  model?: string;
  name?: string | null;
  tested_at?: string | null;
  /** the version of that model in use now; null = a model new to the Module */
  live_version?: number | null;
  /** the version NAMED BY ITS TEST, never by its model ("Tested 16 Nov · 6 test
   *  runs passed · 66 results · liked 3 of 4"; ai_models/readiness proof_says) */
  says?: string | null;
  /** what the test proved and how its results were judged, counted from records */
  proof?: ChoiceProof | null;
}

export interface ChoiceProof {
  tested_at: string | null;
  runs: number;
  passing: number;
  results: number;
  liked: number;
  disliked: number;
  strengths: string[];
  weaknesses: string[];
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** "16 Nov" for a stored UTC stamp; the year when it is not this year's. */
export function dayOf(stamp: string | null | undefined, now: Date = new Date()): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(stamp ?? ""));
  if (!m) return null;
  const [y, mo, d] = [Number(m[1]), Number(m[2]), Number(m[3])];
  if (!(mo >= 1 && mo <= 12)) return null;
  return `${d} ${MONTHS[mo - 1]}${y === now.getUTCFullYear() ? "" : ` ${y}`}`;
}

/** A choice in the owner's words: the server's test name, else the version
 *  and its date — never the model's or the Recipe's name. */
export function choiceSays(c: GoLiveChoice, now?: Date): string {
  if (c.says) return c.says;
  const day = dayOf(c.tested_at ?? c.proof?.tested_at, now);
  return `version ${c.version}${day ? ` · tested ${day}` : ""}`;
}

export type ReadinessAction =
  | { kind: "go_live"; label: string; module: string; choices: GoLiveChoice[] }
  | { kind: "find_model"; label: string; module: string; mode: string | null }
  | { kind: "open_ability"; label: string; module: string };

export type GoLiveAction = Extract<ReadinessAction, { kind: "go_live" }>;

/** A READY Module with a model tested here since, that waits only for the
 *  owner's go (owner 2026-11-19): plain words and the same go-live action. */
export interface ReadinessNews {
  says: string;
  action: GoLiveAction;
}

export interface Readiness {
  state: ReadinessState;
  /** plain words, never a model name */
  says: string;
  action: ReadinessAction | null;
  /** only on a ready Module: a tested model waits for the owner's go */
  news?: ReadinessNews | null;
}

/** What a row carries for readiness (GET /api/make, the Abilities overview). */
interface ReadsReadiness {
  readiness?: Readiness | null;
  runnable?: boolean;
  state?: string;
  message?: string | null;
  label?: string | null;
}

/** The row's readiness — the server's object; a row from an older server
 *  (none sent) says its own message and offers nothing. */
export function readinessOf(row: ReadsReadiness | null | undefined): Readiness {
  if (row?.readiness) return row.readiness;
  const ready = row?.runnable ?? row?.state === "ready";
  return { state: ready ? "ready" : "unavailable", says: ready ? "Ready" : row?.message ?? row?.label ?? "", action: null };
}

export const isReady = (r: Readiness): boolean => r.state === "ready";

/** The news of a ready Module, or null (a Module that is not ready has its fix instead). */
export const newsOf = (r: Readiness | null | undefined): ReadinessNews | null =>
  r && r.state === "ready" && r.news ? r.news : null;

/** Discoveries, opened on the Module's mode: paste a link, Try. */
export function findModelHref(mode: string | null | undefined): string {
  return mode ? `/deliver/produce?view=abilities&cap=${encodeURIComponent(mode)}` : "/deliver/produce?view=abilities";
}

/** One Module's page in Abilities: its models, and the way back for one removed. */
export function abilityHref(module: string): string {
  return `/deliver/produce/${encodeURIComponent(module)}?view=abilities`;
}

/** One engine's state in plain words (the server's engine status words). */
export const ENGINE_WORDS: Readonly<Record<string, string>> = {
  trial: "being tried — not used until you keep it",
  waiting: "waiting for the graphics card",
  testing: "being tested",
  untested: "not tested yet",
  failed: "does not work on this computer",
  incomplete: "files missing",
  too_big: "too big for this graphics card",
  unsupported: "okuro cannot test this kind yet",
  needs_onboarding: "needs to be added again",
  not_licensed_here: "its licence does not cover your country",
  removed: "removed — can be added again",
};

/** An engine status as words; an unknown one as it came. */
export const engineWords = (status: string): string => ENGINE_WORDS[status] ?? status;
