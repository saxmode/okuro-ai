// SPDX-License-Identifier: Apache-2.0
/**
 * SYSTEM › GPU — the client of `/api/gpu/*` (backend: `okuro/web/gpu_page.py`).
 *
 * The server is the edition gate: on `air` every route answers 404 with
 * `detail.gated`, and the leaf is not in the IA at all (`shell/ia.ts`).
 */
import { api } from "@/lib/api";

/** What granted a lease — the backend's `ALLOWED_BY` vocabulary. */
export type AllowedBy =
  | "runtime"
  | "serving"
  | "standing"
  | "gpu-run"
  | "legacy-protocol"
  | "lease";

export interface LeaseProcess {
  pid: number;
  identity: string | null;
  used_mb: number;
  link: string | null;
  /** compute load the card measured for this process, % (null: not measured) */
  sm_pct?: number | null;
}

/** What a holder is doing, in plain words (backend: `okuro/web/gpu_words.py`). */
export type DoingState = "working" | "ready" | "waiting" | "starting" | "off" | string;

export interface GpuDoing {
  state: DoingState;
  /** "Making an image with MOSS-Image" · "Ready · MOSS-Image loaded" · "Off" */
  headline: string;
  /** "Draw · “a fox in the snow” · 40 %" — may be empty */
  detail: string;
  /** what it makes: image · video · audio · 3d · … (null: unknown) */
  kind: string | null;
  /** Unix s the run started, when known */
  since: number | null;
}

export interface GpuLease {
  type: "lease";
  lease_id: string;
  subject: string;
  allowed_by: AllowedBy;
  requested_by: string;
  caller: string;
  since: number | null;
  booked_gb: number | null;
  planned_gb: number | null;
  real_gb: number | null;
  whole: boolean;
  phase: string | null;
  in_flight: number;
  group: number[];
  processes: LeaseProcess[];
  /** compute load of its processes together, % (null: not measured) */
  sm_pct?: number | null;
  /** booked for it but not filled yet, GB — its share of the GPU's "planned" */
  unfilled_gb?: number | null;
  /** plain words: who holds it ("ComfyUI", "okuro-embed") and what it does */
  title: string;
  headline: string;
  detail: string;
  state: DoingState;
}

export type HolderClass = "leased" | "governed" | "okuro" | "desktop" | "intruder" | string;

export interface GpuProcess {
  type: "process";
  class: HolderClass;
  identity: string | null;
  pid: number;
  used_mb: number;
  governed: string | null;
  lease_id: string | null;
  /** the program's display name ("chrome", not the unit) */
  name: string;
  /** compute load the card measured, % (null: not measured) */
  sm_pct?: number | null;
  /** the card measures it computing (backend threshold, gpu_words.BUSY_SM_PCT) */
  busy?: boolean;
}

/**
 * ONE GPU'S MEMORY, four parts that add up to the card (backend:
 * `gpu_page.memory_model`). `free_gb` is what a new request gets now — the
 * broker's own number. null: unknown (the GPU owner is not answering).
 */
export interface GpuMemory {
  total_gb: number | null;
  /** filled right now */
  used_gb: number | null;
  /** promised to a program that has not filled it yet */
  planned_gb: number | null;
  /** kept free on purpose (safety margin, the screen's share) */
  kept_gb: number | null;
  /** what a new job can get now */
  free_gb: number | null;
}

/** The one sentence a GPU card leads with (backend: `gpu_words.gpu_summary`). */
export interface GpuSummary {
  state: "busy" | "waiting" | "idle" | "empty" | string;
  text: string;
}

/**
 * One admission problem of the last hour, per program (backend:
 * `gpu_page.recent_problems`): "ComfyUI could not get room — 9 times".
 */
export interface GpuProblem {
  title: string;
  /** "could not get room" · "had to wait for room" · "was skipped — no room" · "gave up waiting for room" */
  label: string;
  count: number;
  first_at: number;
  last_at: number;
  /** the latest reason, in plain words */
  detail: string;
  /** when the same program got room afterwards; null: still open */
  resolved_at: number | null;
}

export interface GpuNowCard {
  index: number;
  /** owner-facing name (conventions.gpus, e.g. ALPHA), else "GPU n" */
  label?: string;
  name?: string;
  model?: string;
  util_pct?: number | null;
  vram_used_mb?: number | null;
  vram_total_mb?: number | null;
  temp_c?: number | null;
  power_w?: number | null;
  power_limit_w?: number | null;
  total_gb?: number | null;
  booked_gb: number;
  leases: GpuLease[];
  processes: GpuProcess[];
  memory?: GpuMemory;
  summary?: GpuSummary;
  /** requests waiting for room on this GPU (the same rows as `queue`) */
  waiting?: GpuQueued[];
  /** nvidia-smi's own busy figure; `util_pct` is the per-process sum */
  util_smi_pct?: number | null;
  /** admission problems of the last hour on this GPU (newest first) */
  problems?: GpuProblem[];
}

export interface GpuRuntime {
  name: string;
  state: string;
  gpu: number | null;
  door: string | null;
  vram_gb: number | null;
  booked_gb: number | null;
  planned_gb: number | null;
  in_flight: number;
  ws_open: number;
  idle_s: number | null;
  idle_stop_in_s: number | null;
  unloaded: boolean;
  last_error: string | null;
  lease_id: string | null;
  /** "ComfyUI", "Shape · hunyuan3d-omni" — `name` is the id the actions take */
  title: string;
  doing: GpuDoing;
}

export interface GpuEngine {
  bundle: string;
  gpu: number;
  lease_id: string;
  in_flight: number;
  booked_gb: number | null;
  real_gb: number | null;
  /** the model's display name */
  title: string;
}

export interface GpuQueued {
  model_id: string;
  requested_by: string;
  priority: string;
  since: number | null;
  gpus: unknown;
  reason: string | null;
  /** who waits ("ComfyUI") and why, in plain words */
  title: string;
  detail: string;
  /** the least it needs, GB */
  need_gb?: number | null;
}

export interface GpuNow {
  at: number;
  edition: string;
  owner: { up: boolean; error: string | null };
  gpus: GpuNowCard[];
  /** index → owner-facing GPU name */
  names?: Record<string, string>;
  queue: GpuQueued[];
  runtimes: GpuRuntime[];
  engines: GpuEngine[];
  intruders: { mode?: string; active?: unknown[] };
  governor: { mode?: string; free_bar_gb?: number };
}

export interface GpuEvent {
  at: number;
  gpu: number | null;
  source: "lease" | "governor" | "intruder" | "event";
  kind: string;
  subject: string;
  lease_id?: string | null;
  allowed_by?: AllowedBy;
  requested_by?: string;
  whole?: boolean;
  gb?: number | null;
  from_gb?: number | null;
  to_gb?: number | null;
  detail?: string;
  /** Back-to-back identical governor rows collapsed into this one. */
  count?: number;
  /** With `count`: when the first of them happened. */
  first_at?: number;
  /** The subject as the live view names it ("ComfyUI" for runtime:comfyui-alpha). */
  title?: string;
  /** detail=simple: what happened, in plain words ("Loaded", "Waiting for room") */
  label?: string;
  /** detail=simple, one row per reservation (kind "span"): held from … to (null: still held) */
  start_at?: number | null;
  end_at?: number | null;
  /** how the reservation ended ("unloaded to make room") */
  ended?: string | null;
}

/** simple: one row per reservation, bookkeeping hidden, routines folded · all: every ledger row */
export type HistoryDetail = "simple" | "all";

export interface GpuHistory {
  since: number;
  until: number;
  gpu: number | null;
  detail?: HistoryDetail;
  events: GpuEvent[];
  truncated: boolean;
}

/** The detail a gated route answers with (air). */
export interface GpuGate {
  gated: true;
  edition: string;
  why: string;
  tiers: string;
}

const enc = encodeURIComponent;

export const gpuApi = {
  now: () => api<GpuNow>("/api/gpu/now"),
  history: (p: { gpu: number | null; since: number; limit?: number; detail?: HistoryDetail }) =>
    api<GpuHistory>(
      `/api/gpu/history?since=${p.since}&limit=${p.limit ?? 500}&detail=${p.detail ?? "simple"}` +
        (p.gpu === null ? "" : `&gpu=${p.gpu}`),
    ),
  startRuntime: (name: string) =>
    api<{ starting: boolean }>(`/api/gpu/runtimes/${enc(name)}/start`, { method: "POST" }),
  stopRuntime: (name: string) =>
    api<{ stopped?: boolean; why?: string }>(`/api/gpu/runtimes/${enc(name)}/stop`, {
      method: "POST",
    }),
  unloadRuntime: (name: string) =>
    api<{ unloaded?: boolean; why?: string }>(`/api/gpu/runtimes/${enc(name)}/unload`, {
      method: "POST",
    }),
  unloadEngine: (bundle: string) =>
    api<{ unloaded?: boolean; why?: string }>(`/api/gpu/serving/${enc(bundle)}/unload`, {
      method: "POST",
    }),
};

// ── the rolling samples behind the sparklines ─────────────────────────

export interface GpuSample {
  t: number;
  util: number;
  vramPct: number;
}

/** How far back a sparkline reaches. */
export const SAMPLE_WINDOW_S = 300;

/**
 * Samples per GPU, kept at MODULE level: a leaf pane unmounts when the user
 * moves to another leaf, and the line should still be there on return. Five
 * minutes at the page's poll rate is a few hundred numbers — nothing to persist.
 */
const samples = new Map<number, GpuSample[]>();

/** Append one poll's readings and drop what fell out of the window. */
export function recordSamples(now: GpuNow): void {
  for (const g of now.gpus) {
    if (g.util_pct == null || !g.vram_total_mb) continue;
    const list = samples.get(g.index) ?? [];
    const last = list[list.length - 1];
    if (last && last.t >= now.at) continue; // the same poll, seen twice
    list.push({
      t: now.at,
      util: g.util_pct,
      vramPct: ((g.vram_used_mb ?? 0) / g.vram_total_mb) * 100,
    });
    while (list.length && list[0]!.t < now.at - SAMPLE_WINDOW_S) list.shift();
    samples.set(g.index, list);
  }
}

export function samplesFor(gpu: number): readonly GpuSample[] {
  return samples.get(gpu) ?? [];
}

/** Test seam: forget every sample. */
export function resetSamples(): void {
  samples.clear();
}
