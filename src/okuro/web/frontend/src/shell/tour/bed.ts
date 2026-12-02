// SPDX-License-Identifier: Apache-2.0
/**
 * THE DRONE BED — okuro's brand drone under the whole tour (owner feedback
 * 2026-11-17, memory 5e7c7a5a: the drone that runs under the daily briefs
 * runs under okuro's speech in the tour too). The script names one file at
 * its top level (`bed`, audio/bed/drone.mp3); this plays it as a SEAMLESS
 * LOOP under every step:
 *
 *   start      fades in over BED_FADE_IN_MS (the tour's start)
 *   pause      holds it (the tour's pause) — the context is suspended, so the
 *              loop resumes on the same sample
 *   level      a step's `bed_gain`; unity otherwise (the level is mixed into
 *              the file), ramped over BED_LEVEL_MS
 *   fadeOut    the tour ran to its end: fades out over BED_FADE_OUT_MS
 *   stop       the tour was closed: stops (a BED_STOP_MS ramp, so the cut
 *              does not click)
 *
 * GAPLESS. An <audio loop> element leaves a gap at the seam (the element
 * re-buffers, and an mp3 carries the encoder's delay and padding), so the file
 * is decoded once into an AudioBuffer and an AudioBufferSourceNode loops it
 * sample-accurately — never a media element. The loop runs between the
 * script's `bed_loop` points (its exact sample counts: the true loop without
 * the encoder's padding, `bedLoopPoints`); without them, between the first and
 * last AUDIBLE sample (`loopBounds`).
 *
 * AT THE BED'S OWN RATE. The context is created at BED_RATE (24 kHz, the rate
 * the drone is rendered at) when the browser allows it: a decode resampled to
 * 48 kHz made the seam tick (render agent, 2026-11-17). Else Web Audio
 * resamples, and the loop points (in seconds) still hold.
 *
 * MEASURED 2026-11-18, headless Chromium 157, the staged drone.mp3: its
 * decodeAudioData honours the LAME gapless header — 1,274,210 samples at
 * 24 kHz, exactly the loop (bed-report.json), first sample audible; ffmpeg
 * trims 2,833 samples of delay and 2,253 of padding to the same count.
 *
 * MISSING IS FINE. No Web Audio, a 404, a decode error: no bed, and the tour
 * runs without it. Never an error the user sees.
 */

import type { BedLoop } from "./script";

/** The rate the bed is rendered at; its context runs at it when it can. */
export const BED_RATE = 24000;
export const BED_FADE_IN_MS = 1500;
export const BED_FADE_OUT_MS = 2000;
export const BED_STOP_MS = 80;
export const BED_LEVEL_MS = 400;
/** Quieter than this (about -80 dBFS) is encoder padding, not the drone. */
export const BED_SILENCE = 1e-4;
/** At most this much is trimmed at either end, whatever the file holds. */
export const BED_MAX_TRIM_S = 0.25;

/** A playing bed. Every call is safe at any time, in any order. */
export interface TourBed {
  pause(): void;
  resume(): void;
  /** The bed's level, 0..1 (1 = as mixed in the file). */
  level(gain: number): void;
  fadeOut(): void;
  stop(): void;
}

/** The part of Web Audio the bed uses (a test passes a fake). */
export interface BedContext {
  readonly currentTime: number;
  readonly destination: unknown;
  readonly state?: string;
  createGain(): BedGain;
  createBufferSource(): BedSource;
  decodeAudioData(data: ArrayBuffer): Promise<BedBuffer>;
  suspend(): Promise<void>;
  resume(): Promise<void>;
  close(): Promise<void>;
}
export interface BedParam {
  value: number;
  setValueAtTime(v: number, t: number): unknown;
  linearRampToValueAtTime(v: number, t: number): unknown;
  cancelScheduledValues(t: number): unknown;
}
export interface BedGain {
  gain: BedParam;
  connect(to: unknown): unknown;
}
export interface BedBuffer {
  readonly duration: number;
  readonly sampleRate: number;
  readonly numberOfChannels: number;
  readonly length: number;
  getChannelData(channel: number): Float32Array;
}
export interface BedSource {
  buffer: BedBuffer | null;
  loop: boolean;
  loopStart: number;
  loopEnd: number;
  connect(to: unknown): unknown;
  start(when?: number, offset?: number): void;
  stop(when?: number): void;
}

export interface BedDeps {
  /** The script's `bed_loop` (null: find the audible ends). */
  loop?: BedLoop | null;
  /** A new audio context; null when the browser has none. */
  context?: () => BedContext | null;
  fetch?: (url: string) => Promise<{ ok: boolean; arrayBuffer(): Promise<ArrayBuffer> }>;
  /** Timers (the fade out ends the context after its ramp). */
  setTimeout?: (fn: () => void, ms: number) => unknown;
}

/**
 * The seam of the loop, in seconds: from the first to the last sample louder
 * than BED_SILENCE on any channel, trimming at most BED_MAX_TRIM_S (and a
 * quarter of the file) at each end.
 */
export function loopBounds(buffer: BedBuffer): [number, number] {
  const { sampleRate: sr, length: n, numberOfChannels: ch } = buffer;
  if (!n || !sr) return [0, buffer.duration || 0];
  const cap = Math.min(Math.floor(BED_MAX_TRIM_S * sr), Math.floor(n / 4));
  const data = Array.from({ length: ch }, (_, c) => buffer.getChannelData(c));
  const loud = (i: number) => data.some((d) => Math.abs(d[i] ?? 0) > BED_SILENCE);
  let first = 0;
  while (first < cap && !loud(first)) first += 1;
  let last = n - 1;
  while (n - 1 - last < cap && !loud(last)) last -= 1;
  return [first / sr, (last + 1) / sr];
}

/**
 * THE LOOP POINTS, in seconds of `buffer`. The script's `bed_loop` is where
 * the loop runs in a GAPLESS decode — one that honours the encoder's delay and
 * padding header, as Chromium's and ffmpeg's do — so a buffer of exactly that
 * length (within 2 samples, at whatever rate it was decoded) takes the points
 * as they are. A decoder that kept the padding gives a longer buffer: the loop
 * then starts at the first audible sample (the delay is silence) and keeps its
 * declared LENGTH, so the seam still joins the loop's last sample to its first.
 * No `bed_loop`: the audible ends (`loopBounds`).
 */
export function bedLoopPoints(buffer: BedBuffer, declared: BedLoop | null | undefined): [number, number] {
  if (!declared || !(declared.end_s > declared.start_s)) return loopBounds(buffer);
  const sr = buffer.sampleRate;
  const total = buffer.length / sr;
  const gapless = Math.round(declared.end_s * sr);
  if (Math.abs(buffer.length - gapless) <= 2 || buffer.length < gapless) {
    return [Math.min(declared.start_s, total), Math.min(declared.end_s, total)];
  }
  const lead = loopBounds(buffer)[0];
  const start = Math.min(lead + declared.start_s, total);
  return [start, Math.min(start + (declared.end_s - declared.start_s), total)];
}

/** A context at the bed's own rate when the browser allows it, else its default. */
function browserContext(): BedContext | null {
  const w = typeof window !== "undefined" ? (window as unknown as Record<string, unknown>) : null;
  const Ctx = (w?.AudioContext ?? w?.webkitAudioContext) as (new (opts?: { sampleRate?: number }) => BedContext) | undefined;
  if (!Ctx) return null;
  try {
    return new Ctx({ sampleRate: BED_RATE });
  } catch {
    try {
      return new Ctx();
    } catch {
      return null;
    }
  }
}

/** Start the bed at `url`; null when this browser cannot play one. */
export function startBed(url: string, deps: BedDeps = {}): TourBed | null {
  const ctx = (deps.context ?? browserContext)();
  if (!ctx) return null;
  const load = deps.fetch ?? ((u: string) => fetch(u, { cache: "no-cache" }));
  const later = deps.setTimeout ?? ((fn: () => void, ms: number) => setTimeout(fn, ms));
  const gain = ctx.createGain();
  gain.gain.value = 0;
  gain.connect(ctx.destination);
  let source: BedSource | null = null;
  let over = false;
  let paused = false;
  let target = 1;

  const ramp = (to: number, ms: number) => {
    const t = ctx.currentTime;
    const p = gain.gain;
    p.cancelScheduledValues(t);
    p.setValueAtTime(p.value, t);
    p.linearRampToValueAtTime(to, t + ms / 1000);
  };
  const end = () => {
    try {
      source?.stop();
    } catch {
      /* never started */
    }
    source = null;
    void ctx.close().catch(() => undefined);
  };

  // Created in the click that started the tour, so the browser lets it play;
  // a context that still starts suspended is asked once more.
  if (ctx.state === "suspended") void ctx.resume().catch(() => undefined);

  void load(url)
    .then((res) => (res.ok ? res.arrayBuffer() : Promise.reject(new Error("no bed"))))
    .then((data) => ctx.decodeAudioData(data))
    .then((buffer) => {
      if (over) return;
      const [from, to] = bedLoopPoints(buffer, deps.loop);
      const s = ctx.createBufferSource();
      s.buffer = buffer;
      s.loop = true;
      s.loopStart = from;
      s.loopEnd = to;
      s.connect(gain);
      s.start(0, from);
      source = s;
      gain.gain.setValueAtTime(0, ctx.currentTime);
      ramp(target, BED_FADE_IN_MS);
      if (paused) void ctx.suspend().catch(() => undefined);
    })
    .catch(() => {
      // No bed (a 404, a decode error): the tour runs without it.
      if (!over) {
        over = true;
        end();
      }
    });

  return {
    pause() {
      if (over || paused) return;
      paused = true;
      void ctx.suspend().catch(() => undefined);
    },
    resume() {
      if (over || !paused) return;
      paused = false;
      void ctx.resume().catch(() => undefined);
    },
    level(g) {
      const next = Math.min(1, Math.max(0, Number.isFinite(g) ? g : 1));
      if (over || next === target) return;
      target = next;
      if (source) ramp(target, BED_LEVEL_MS);
    },
    fadeOut() {
      if (over) return;
      over = true;
      if (!source || paused) {
        end();
        return;
      }
      ramp(0, BED_FADE_OUT_MS);
      later(end, BED_FADE_OUT_MS + 50);
    },
    stop() {
      if (over) return;
      over = true;
      if (!source || paused) {
        end();
        return;
      }
      ramp(0, BED_STOP_MS);
      later(end, BED_STOP_MS + 20);
    },
  };
}
