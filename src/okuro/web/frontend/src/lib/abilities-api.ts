// <!-- AGENT_HEADER
// role: code
// purpose: API client + the words of PRODUCE · Abilities (wireframes 5.3, 5.4,
//   5.7; flow 4): the page in one read, remove / add again (consent-gated),
//   the 90-day setting, first run. Engine names travel ONLY inside
//   `details.engines`; everything else is abilities, states, sizes and times.
// index: types | abilitiesApi | gbText | dayLabel | lastUsedLabel | spaceLine |
//   engineLabel | firstRunButton | firstRunWriteLine
// AGENT_HEADER_END -->
import { api } from "./api";
import type { AbilityId, AbilityState, MadeItem } from "./make-api";
import type { Readiness } from "./readiness";

export interface EngineSpeed {
  metric: string;
  value: number;
  unit: string;
  basis: string;
}

/** One engine row — only ever rendered inside the folded Details. */
export interface EngineRow {
  id: string;
  /** "runtime" = a model served only by its registered runtime (no bundle) */
  kind: "bundle" | "builtin" | "runtime";
  name: string;
  capability: string;
  status: string;
  size_gb: number | null;
  added_on: string | null;
  last_used: string | null;
  speed: EngineSpeed | null;
  speed_text: string | null;
  good_at: string[];
  used_by: string[];
  uses_line: string | null;
  in_use: boolean;
  removable: boolean;
  frees_gb?: number;
  keeps_gb?: number;
  cost: string | null;
  label?: string;
  comes_back?: "linked" | "download";
}

export interface AbilityRow {
  id: AbilityId;
  name: string;
  state: AbilityState;
  label: string;
  message: string | null;
  progress: number | null;
  source?: "on_disk" | "download" | "again";
  size_gb: number | null;
  status_line: string;
  /** ONE readiness truth (ai_models/readiness) — the object Make and Studio read */
  readiness?: Readiness | null;
  used_by: string[];
  used_by_line: string | null;
  tagline: string | null;
  good_at: string[];
  weak_at: string[];
  /** the ability map's Best engine id (null: none) */
  best: string | null;
  /** the user's best results with this ability (null: not read) */
  best_results: { label: string | null; items: MadeItem[] } | null;
  notice: { text: string; engine: string } | null;
  /** "<Ability> can get better" — only an engine that passed its test here */
  better?: BetterOffer | null;
  details: { engines: EngineRow[] };
}

/** The upgrade card (5.4). Model names only inside `details`. */
export interface BetterOffer {
  id: string;
  ability: AbilityId;
  reason: string;
  /** "A newer engine draws readable text and hands. 12 GB. Tested fine on this computer: 9 s per picture." */
  text: string;
  size_gb: number | null;
  speed_text: string | null;
  later: boolean;
  /** what "Keep new" frees (the current engine's removal) */
  frees_gb: number | null;
  details: { new: string | null; current: string | null; name: string | null };
}

/** One side-by-side / Compare run: the same words on 2-3 engines. */
export interface CompareRun {
  group: string;
  words: string;
  ability: AbilityId;
  jobs: { slot: string; engine: string; job_id: string }[];
}

/** "What is best for logos?" */
export interface BestForAnswer {
  ability: AbilityId;
  ability_name: string;
  topic: string;
  made_for: string | null;
  engine: string | null;
  label?: string;
  reason?: string | null;
  speed_text?: string | null;
  answer: string;
  compare: string[];
}

export interface SpaceDisk {
  mount: string;
  downloads_land_here: boolean;
  total_gb: number | null;
  free_gb: number | null;
  abilities: { id: AbilityId; name: string; gb: number }[];
  other_gb: number | null;
  /** "other", split (2026-09-28). Absent when the inventory is unreadable. */
  other_tools_gb?: number;
  tools?: { name: string; gb: number; units: number; also: string[]; probable: boolean }[];
  unused_gb?: number;
  unused?: UnusedModel[];
  other_files_gb?: number | null;
  /** in okuro's recycle bin: still on the disk, NOT free until emptied */
  recycle_gb?: number;
  /** GB of an ability's files that another tool also uses (billed to the ability) */
  shared_gb?: Record<string, number>;
}

export interface RecycleEntry {
  id: string;
  name: string;
  original_path: string;
  gb: number;
  moved_at: number;
  expires_at: number;
}

export interface RecycleBin {
  items: RecycleEntry[];
  gb: number;
  keep_days: number;
}

/** A model on disk with no known use (can go to the recycle bin, with consent). */
export interface UnusedModel {
  unit_id: string;
  name: string;
  path: string;
  gb: number;
  last_read: number | null;
  read_in_bulk: boolean;
  added: string | null;
}

export interface CleanupItem {
  engine: string;
  name: string;
  ability: AbilityId;
  ability_name: string;
  frees_gb: number;
  last_used: string | null;
  status: string;
  cost: string;
  uses: string | null;
  used_by: string[];
}

export interface AbilitiesSettings {
  auto_remove: boolean;
  auto_remove_days: number;
  auto_remove_text: string;
}

export interface AbilitiesOverview {
  schema: string;
  local: boolean;
  abilities: AbilityRow[];
  space: { disks: SpaceDisk[]; counting: string };
  cleanup: { items: CleanupItem[]; kept_gb: number };
  settings: AbilitiesSettings;
  first_run: boolean;
  history_since: string | null;
}

export interface RemovalPlan {
  engine: string;
  frees_gb: number;
  delete: { path: string; gb: number }[];
  keep: { path: string; gb: number; why: string }[];
}

export interface FirstRunGroup {
  id: "write" | "draw" | "voice" | "see";
  name: string;
  abilities: AbilityId[];
  recommended: boolean;
  local: boolean;
  gb: number | null;
  minutes: number | null;
  text?: string;
}

export interface FirstRunPlan {
  local: boolean;
  title: string;
  intro: string;
  groups: FirstRunGroup[];
  recommended: string[];
  recommended_gb: number | null;
  recommended_minutes: number | null;
  write_minutes: number | null;
  free_gb: number | null;
  fit: { fits: boolean | null; text: string | null };
  needed: boolean;
  run: { state: string; steps: { id: string; name: string; state: string; error: string | null }[] };
}

/** Abilities › Write: the text models that can be Make's local prompt assistant. */
export interface PromptAssistantOptions {
  isolated?: string | null;
  model: string | null;
  on: boolean;
  missing: string | null;
  candidates: { id: string; name: string; vram_gb: number | null; serving_ctx: number | null; tok_s: number | null }[];
  min_context: number;
}

export const abilitiesApi = {
  overview: () => api<AbilitiesOverview>("/api/abilities/overview"),
  promptAssistant: () => api<PromptAssistantOptions>("/api/abilities/prompt-assistant"),
  registerPromptAssistant: (model: string | null) =>
    api<PromptAssistantOptions>("/api/abilities/prompt-assistant", { method: "PUT", body: JSON.stringify({ model }) }),
  removal: (id: string) =>
    api<RemovalPlan>(`/api/abilities/engines/${encodeURIComponent(id)}/removal`),
  remove: (id: string) =>
    api<{ ok: boolean; frees_gb: number }>(
      `/api/abilities/engines/${encodeURIComponent(id)}/remove`,
      { method: "POST", body: JSON.stringify({ confirm: true }) },
    ),
  addAgain: (id: string, confirm: boolean) =>
    api<{ ok: boolean; how: string }>(
      `/api/abilities/engines/${encodeURIComponent(id)}/add-again`,
      { method: "POST", body: JSON.stringify({ confirm }) },
    ),
  setAutoRemove: (on: boolean) =>
    api<AbilitiesSettings>("/api/abilities/settings", {
      method: "PUT",
      body: JSON.stringify({ auto_remove: on }),
    }),
  /** Moves to the recycle bin — never deletes. */
  removeUnused: (unitId: string) =>
    api<{ ok: boolean; in_bin_gb: number; entry: string }>("/api/abilities/unused/remove", {
      method: "POST",
      body: JSON.stringify({ unit_id: unitId, confirm: true }),
    }),
  recycle: () => api<RecycleBin>("/api/abilities/recycle"),
  putBack: (id: string) =>
    api<{ ok: boolean; path: string }>(`/api/abilities/recycle/${encodeURIComponent(id)}/put-back`, {
      method: "POST",
    }),
  emptyBin: () =>
    api<{ ok: boolean; freed_gb: number }>("/api/abilities/recycle/empty", {
      method: "POST",
      body: JSON.stringify({ confirm: true }),
    }),
  firstRun: () => api<FirstRunPlan>("/api/abilities/first-run"),
  startFirstRun: (choice: string[]) =>
    api<{ ok: boolean; steps: string[] }>("/api/abilities/first-run/start", {
      method: "POST",
      body: JSON.stringify({ choice, consent: true }),
    }),
  dismissFirstRun: () =>
    api<{ ok: boolean }>("/api/abilities/first-run/dismiss", { method: "POST" }),
  // --- p6: can get better, best for X
  better: (ability: AbilityId) =>
    api<{ offer: BetterOffer | null; past_prompts: string[] }>(
      `/api/abilities/${encodeURIComponent(ability)}/better`,
    ),
  compareBetter: (ability: AbilityId, words: string) =>
    api<CompareRun>(`/api/abilities/${encodeURIComponent(ability)}/better/compare`, {
      method: "POST",
      body: JSON.stringify({ words }),
    }),
  /** The click is the yes: the engine not kept is removed. */
  decide: (offerId: string, keep: "current" | "new") =>
    api<{ ok: boolean; keep: string; removed: string; frees_gb: number | null }>(
      "/api/abilities/better/decide",
      { method: "POST", body: JSON.stringify({ offer_id: offerId, keep, confirm: true }) },
    ),
  betterLater: (offerId: string) =>
    api<{ ok: boolean }>("/api/abilities/better/later", {
      method: "POST",
      body: JSON.stringify({ offer_id: offerId }),
    }),
  bestFor: (q: string) =>
    api<BestForAnswer>(`/api/abilities/best-for?q=${encodeURIComponent(q)}`),
  compare: (ability: AbilityId, words: string, engines?: string[]) =>
    api<CompareRun>(`/api/abilities/${encodeURIComponent(ability)}/compare`, {
      method: "POST",
      body: JSON.stringify({ words, engines: engines?.length ? engines : undefined }),
    }),
};

// --- words -------------------------------------------------------------------

/** "7 GB", "0.3 GB" — GiB, labelled GB like every okuro number. */
export function gbText(gb: number | null | undefined): string {
  if (gb == null) return "—";
  return gb >= 10 ? `${Math.round(gb)} GB` : `${Math.round(gb * 10) / 10} GB`;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

function parse(iso: string): Date | null {
  const s = iso.includes("T") ? iso : iso.replace(" ", "T") + "Z";
  const d = new Date(s);
  return Number.isNaN(d.getTime()) ? null : d;
}

/** "12 Aug" (this year) · "12 Aug 2025". */
export function dayLabel(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "—";
  const d = parse(iso);
  if (!d) return "—";
  const base = `${d.getDate()} ${MONTHS[d.getMonth()]}`;
  return d.getFullYear() === now.getFullYear() ? base : `${base} ${d.getFullYear()}`;
}

/** "today" · "yesterday" · "61 days ago" · "not recorded". */
export function lastUsedLabel(iso: string | null | undefined, now: Date = new Date()): string {
  if (!iso) return "not recorded";
  const d = parse(iso);
  if (!d) return "not recorded";
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86_400_000);
  if (diff <= 0) return "today";
  if (diff === 1) return "yesterday";
  return `${diff} days ago`;
}

/** "Film 160 GB · Write 90 GB · Draw 75 GB · other 60 GB · 130 GB free" */
export function spaceLine(d: SpaceDisk): { parts: string[]; free: string } {
  const sorted = [...d.abilities].filter((a) => a.gb >= 0.05).sort((a, b) => b.gb - a.gb);
  const parts = sorted.map((a) => `${a.name} ${gbText(a.gb)}`);
  if (d.other_tools_gb != null) {
    parts.push(`other tools ${gbText(d.other_tools_gb)}`);
    parts.push(`no known use ${gbText(d.unused_gb ?? 0)}`);
    if (d.recycle_gb) parts.push(`in recycle bin ${gbText(d.recycle_gb)}`);
    if (d.other_files_gb) parts.push(`other files ${gbText(d.other_files_gb)}`);
  } else if (d.other_gb != null) {
    parts.push(`other ${gbText(d.other_gb)}`);
  }
  return { parts, free: `${gbText(d.free_gb)} free` };
}

/**
 * How the cleanup list names an engine WITHOUT its model name (names live only
 * in the folded Details): "Write engine for code · 17 GB".
 */
export function engineLabel(abilityName: string, goodAt: string[] | undefined): string {
  const g = (goodAt ?? []).filter(Boolean);
  return g.length ? `${abilityName} engine for ${g.slice(0, 2).join(" and ")}` : `${abilityName} engine`;
}

/** "Set up the recommended four · 38 GB · about 25 min" */
export function firstRunButton(plan: Pick<FirstRunPlan, "recommended" | "recommended_gb" | "recommended_minutes">): string {
  const n = plan.recommended.length;
  const word = ["none", "one", "two", "three", "four", "five", "six"][n] ?? String(n);
  const bits = [`Set up the recommended ${word}`];
  if (plan.recommended_gb) bits.push(gbText(plan.recommended_gb));
  if (plan.recommended_minutes) bits.push(`about ${plan.recommended_minutes} min`);
  return bits.join(" · ");
}

/** "You can start writing in about 3 minutes. The rest arrives while you work." */
export function firstRunWriteLine(minutes: number | null): string {
  const lead = minutes
    ? `You can start writing in about ${minutes} ${minutes === 1 ? "minute" : "minutes"}.`
    : "You can start writing as soon as Write is ready.";
  return `${lead} The rest arrives while you work.`;
}
