// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM › GPU, the plain view — the client of `GET /api/gpu/plain`
 * (backend: `okuro/web/gpu_plain.py`). What each graphics card is doing in
 * plain words, how long it takes, what is next, who waits and why, and the
 * timeline. Every estimate carries its basis; what okuro does not record is
 * said as unknown (`for_unknown`), never guessed.
 */
import { api } from "@/lib/api";

/** The design system's standard category slot an activity is painted with
 *  (`var(--category-N)` + `var(--category-N-foreground)`), by KIND — video is
 *  always category-1, whatever else is on the page. */
export type CategorySlot = `category-${1 | 2 | 3 | 4 | 5}`;

export type ActivityKind =
  | "video" | "image" | "3d" | "pictures" | "text" | "listen" | "speak" | "sound" | "other"
  | "upscale" | "upscale_image"
  | "helper" | "standby" | "screen";

export interface PlainAction {
  label: string;
  kind: "cancel_make" | "runtime_stop" | "serving_unload" | "open_task";
  target: string;
}

export interface PlainPurpose {
  task_id: string | null;
  title: string | null;
  onboarding: boolean;
  step: number | null;
  steps: number;
  step_name: string | null;
  next_step: string | null;
  started_at: number | null;
  path: string[];
}

export interface PlainBatch {
  total: number;
  /** per item, in order: done | running | waiting | next | failed */
  states: string[];
  done: number;
  running: number;
  waiting: number;
  left: number;
  plan?: { n: number; card: string; start: number; end: number }[];
  done_at?: number;
}

export interface PlainActivity {
  id: string;
  kind: ActivityKind;
  slot: CategorySlot | null;
  /** "loading": a model whose lease is still loading — its asker waits for the load */
  state: "working" | "loading" | "ready" | "always" | "waiting";
  verb: string;
  item?: string;
  subject?: string;
  /** the bare model name ("HiDream O1 Image"); null when private or unknown */
  model?: string | null;
  gpu: number | null;
  card: string;
  words?: string | null;
  for?: string | null;
  for_unknown?: boolean;
  started_at?: number | null;
  elapsed_s?: number | null;
  expected_s?: number | null;
  left_s?: number | null;
  end_known: boolean;
  basis?: string;
  progress?: number | null;
  memory_gb?: number | null;
  reserved_gb?: number | null;
  power_pct?: number | null;
  purpose?: PlainPurpose | null;
  batch?: PlainBatch | null;
  make_id?: string | null;
  actions: PlainAction[];
  tech?: { k: string; v: string }[];
  note?: string | null;
  programs?: { name: string; gb: number }[];
}

export interface PlainWaiting {
  id: string;
  kind: ActivityKind;
  slot: CategorySlot | null;
  verb: string;
  subject: string;
  model?: string | null;
  purpose: PlainPurpose | null;
  /** card name -> GB it needs there */
  need: Record<string, number>;
  /** card name -> GB free there now */
  free: Record<string, number | null>;
  since: number | null;
  waited_s: number | null;
  tries: number;
  words?: string | null;
  rows: number;
  batch: PlainBatch | null;
  may_start: { at: number; card: string } | null;
  /** card name -> what keeps the room there */
  held: Record<string, { label: string; gb: number }[]>;
  actions: PlainAction[];
}

export interface PlainMemorySegment {
  kind: string;
  slot: CategorySlot | null;
  label: string;
  gb: number;
  /** in use now · kept for loaded programs / safety, still empty · free for a new job */
  group: "use" | "kept" | "free";
}

export interface PlainCard {
  index: number;
  card: string;
  model: string | null;
  size: "big" | "small";
  total_gb: number | null;
  /** memory filled right now (never reservations — owner 2026-11-05) */
  used_gb: number | null;
  /** booked for loaded programs that may grow + okuro's safety space: empty, but no new job gets it */
  kept_gb: number | null;
  free_gb: number | null;
  used_pct: number | null;
  /** the card's COMPUTE, split by who computes; parts add up to 100 */
  busy: { label: string; slot: CategorySlot | null; pct: number; group: "busy" | "idle" }[];
  /** nothing works on this card */
  resting: boolean;
  rest_note: string | null;
  power_pct: number | null;
  temp_c: number | null;
  memory: PlainMemorySegment[];
  activities: string[];
  next: { verb: string | null; item: string; start: number; end: number } | null;
  waiting: string[];
}

export interface PlainBlock {
  id: string;
  kind: string;
  slot: CategorySlot | null;
  state: "past" | "now" | "plan" | "wait";
  label: string;
  start: number;
  end: number | null;
  open: boolean;
  progress?: number | null;
}

export interface PlainFailure {
  id: string;
  kind: ActivityKind;
  slot: CategorySlot | null;
  /** "2 test videos timed out" */
  title: string;
  subject: string;
  /** "videos 3 and 4 of 9", or "" */
  items: string;
  count: number;
  cards: string[];
  first_at: number | null;
  last_at: number | null;
  errors: string[];
  make_ids: string[];
  engine: string | null;
  purpose: PlainPurpose | null;
  /** the request okuro's chat investigates: a class-level error, or this job? */
  ask: string;
}

export interface PlainView {
  at: number;
  sentence: { text: string; kind?: string; slot?: CategorySlot }[];
  cards: PlainCard[];
  activities: Record<string, PlainActivity>;
  waiting: PlainWaiting[];
  also: { id: string; label: string; members?: string[] }[];
  /** Failed items of the last hour, grouped per engine + kind of error. */
  failures: PlainFailure[];
  timeline: {
    from: number;
    to: number;
    now: number;
    night: { start: number; end: number; label: string }[];
    lanes: { gpu: number; card: string; rows: PlainBlock[][] }[];
  };
  owner?: { up: boolean; error: string | null };
}

/** A block of the past (`GET /api/gpu/past`): a PlainBlock with state
 *  "past" plus how many items it holds, how many failed, and their models. */
export interface PastBlock extends PlainBlock {
  n: number;
  failed: number;
  models: string[];
}

/** What each card DID in a window — the plan's scroll-back
 *  (backend: `okuro/web/gpu_past.py` `past_lanes`). `gpu` null = work whose
 *  card okuro did not record (before 5 Nov 2026), never guessed. */
export interface PastLanes {
  from: number;
  to: number;
  now: number;
  night: { start: number; end: number; label: string }[];
  lanes: { gpu: number | null; card: string; rows: PastBlock[][] }[];
}

/** Where one card's GPU time went in a period (`GET /api/gpu/stats`). */
export interface CardStats {
  gpu: number | null;
  card: string;
  busy_s: number;
  busy_pct: number | null;
  by_kind: { kind: string; slot: CategorySlot | null; verb: string; seconds: number }[];
  top: { name: string; kind: string; slot: CategorySlot | null; seconds: number; items: number; unit: "items" | "loads" }[];
  done: number;
  failed: number;
  waited: number;
}

export interface GpuStats {
  from: number;
  to: number;
  window_s: number;
  cards: CardStats[];
  unknown: CardStats | null;
  basis: string;
}

const q = (since: number, until: number) => `since=${Math.floor(since)}&until=${Math.ceil(until)}`;

export const gpuPlainApi = {
  plain: () => api<PlainView>("/api/gpu/plain"),
  /** since / until are absolute Unix seconds, never a duration. */
  past: (since: number, until: number) => api<PastLanes>(`/api/gpu/past?${q(since, until)}`),
  stats: (since: number, until: number) => api<GpuStats>(`/api/gpu/stats?${q(since, until)}`),
};

// ── words for times ─────────────────────────────────────────────────

/** Seconds as said: "45 s", "26 min", "1 h 51 min". */
export function mins(s: number | null | undefined): string {
  if (s === null || s === undefined) return "";
  const v = Math.max(0, s);
  if (v < 60) return `${Math.round(v)} s`;
  const m = Math.round(v / 60);
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r ? `${h} h ${r} min` : `${h} h`;
}

/** Epoch seconds as a local clock: "01:37". */
export function clock(ts: number | null | undefined): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

/** The time line of an activity, as the tile says it. */
export function timeWords(a: PlainActivity): { big: string; small: string } {
  if (a.state !== "working") return { big: a.item ?? "", small: "" };
  if (!a.end_known) return { big: a.item || "running", small: "end unknown" };
  const left = a.left_s ?? null;
  const elapsed = a.elapsed_s ?? null;
  const small = elapsed !== null && a.expected_s ? `${mins(elapsed)} in · usually ${mins(a.expected_s)}` : "";
  if (left === null) return { big: "running", small };
  if (left <= 60) return { big: left < -300 ? "taking longer than usual" : "finishing now", small };
  return { big: `≈ ${mins(left)} left`, small };
}

/** The CSS paint of a category slot (the design system's standard set). */
export function slotPaint(slot: CategorySlot | null | undefined): { bg: string; fg: string; tint: string } {
  if (!slot) {
    return {
      bg: "var(--color-fg-tertiary)",
      fg: "var(--color-surface)",
      tint: "color-mix(in oklab, var(--color-fg-tertiary) 16%, transparent)",
    };
  }
  return {
    bg: `var(--${slot})`,
    fg: `var(--${slot}-foreground)`,
    tint: `color-mix(in oklab, var(--${slot}) 16%, transparent)`,
  };
}
