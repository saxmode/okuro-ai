// SPDX-License-Identifier: Apache-2.0
/**
 * THE GUIDED TOUR'S SCRIPT — what the player plays, as data (owner spec
 * 2026-11-17, memory cbcd9d30). Pure: no DOM, no timers, no network.
 *
 * THE SHAPE IS FIXED (the storyboard is written to it; never rename a field).
 * Schema v2 (owner feedback 2026-11-17, memory 5e7c7a5a) adds the top-level
 * `bed`, the step action `home` and a step's `cues`; a v1 script (no bed, no
 * cues) is still a script:
 *
 *   {"version": "3.3.0", "bed": "audio/bed/drone.mp3",
 *    "tours": [{"id": "intro|overview|full|whatsnew", "title": "…",
 *               "steps": [{"id": "ov-01", "min_edition": "air|advanced|pro",
 *                          "air_text": null | "…", "route": "/…" | null,
 *                          "action": "speak|point|walk|open_page|open_panel|choice|home",
 *                          "target": "ui:…" | "page:…" | null, "text": "…",
 *                          "audio": "audio/<tour>/<step-id>.mp3",
 *                          "est_seconds": N,
 *                          "cues": [{"phrase": "…", "target": "ui:…" | "page:…",
 *                                    "action": "point|walk|open_page|open_panel",
 *                                    "at_ms": N | null}]}]}]}
 *
 * CUES — WHAT OKURO TALKS ABOUT IS SHOWN. A step's cues fire while its words
 * play, each at its `at_ms` (from the start of the step's narration); a null
 * `at_ms` is estimated from where its `phrase` sits in `text` (`cueTimes`).
 * An air variant is speech only: it carries no cues.
 *
 * THE BED. `bed` names the brand drone (audio/bed/drone.mp3) the player loops
 * under the whole tour; its level is mixed into the file. `bed_loop`
 * ({"start_s", "end_s"}, from the bed's exact sample counts) is where the loop
 * runs in the decoded file — the true loop, without the encoder's padding
 * (shell/tour/bed.ts). A step MAY carry `bed_gain` (0..1, not part of the
 * storyboard's schema; absent = unity) when the bed must sit lower under it.
 *
 * ONE ASSET FOLDER, ONE URL BASE. The script and its audio live together in
 * the Python package, src/okuro/web/onboarding/ (owner 2026-11-17: tours.json
 * + audio/<tour>/<step-id>.mp3), served at `/tour/` — NOT under /api/,
 * because an <audio src> cannot carry the bearer, and not under /onboarding/,
 * which is the setup wizard's address. `audio` is relative to that folder.
 * Swapping the content is a file drop, never a code change.
 *
 * TOLERANT. A script written by hand (or by another agent) must not take the
 * app down: a malformed step is dropped, an unknown action reads as `speak`,
 * an unknown `min_edition` reads as `pro` (the server's own rule for an
 * unknown edition, ai_models/edition.py), a missing `est_seconds` is
 * estimated from the words.
 *
 * TIERS (`stepsFor`; the storyboard's air rule, 2026-11-17 — the script has
 * no field for it). A step whose `min_edition` is above the install's is
 * either SUBSTITUTED — its `air_text`, as speech only: no route, no target,
 * no blob motion (the feature it points at is not on this install) — or
 * SKIPPED when it has no `air_text`. A substituted step's audio is
 * `<id>-air.mp3` beside the step's own (`audio/full/fu-27-air.mp3`); absent,
 * its caption shows for its seconds.
 *
 * THE DISMISS LINE. A step whose id ends in `-99` (the intro's `in-99`: "No
 * problem. The tour waits in the corner…") is never played in order: it is
 * what okuro says when someone CLOSES a running tour (`dismissLine`).
 */

/**
 * THE PLAYER GENERATION THIS BUNDLE IS — and the one a script may ask for
 * (its top-level `player`; absent = 1, the v1 player). The script and its
 * audio are served from the Python package and change the moment a merge
 * lands; the bundle playing them changes only when the page reloads. A
 * long-lived window can therefore hold an OLDER player than the script —
 * measured 2026-11-18 (memory cb791dd1): the owner's app window kept the v1
 * bundle and played the v2.1 script with it (the panel opened at the start, no
 * drone). A script that needs a newer player than this is never played here:
 * the page reloads instead (TourHost, the app's one reload budget). Bump this
 * when the script's shape needs the new player, and set the script's `player`.
 */
export const TOUR_PLAYER = 2;

export const EDITIONS = ["air", "advanced", "pro"] as const;
export type Edition = (typeof EDITIONS)[number];

export const ACTIONS = ["speak", "point", "walk", "open_page", "open_panel", "choice", "home"] as const;
export type TourAction = (typeof ACTIONS)[number];

/** What a cue may do — the step actions that move okuro, never one that
 *  waits (a cue never waits for a click). */
export const CUE_ACTIONS = ["point", "walk", "open_page", "open_panel"] as const;
export type CueAction = (typeof CUE_ACTIONS)[number];

/** One thing okuro shows while a step's words play. */
export interface TourCue {
  /** The words it belongs to (they place a cue whose `at_ms` is null). */
  phrase: string;
  /** `ui:…` / `page:…`; null only for a walk of the page or the panel opening. */
  target: string | null;
  action: CueAction;
  /** From the start of the step's narration; null = estimated from `phrase`. */
  at_ms: number | null;
}

/** The tours the player knows by role. */
export const TOUR_IDS = ["intro", "overview", "full", "whatsnew"] as const;
export type TourId = (typeof TOUR_IDS)[number];

/** Where the script and its audio are served (src/okuro/web/tour_page.py). */
export const TOUR_BASE = "/tour/";
/** The script's file name inside the base. */
export const SCRIPT_FILE = "tours.json";

export interface TourStep {
  id: string;
  min_edition: Edition;
  air_text: string | null;
  route: string | null;
  action: TourAction;
  target: string | null;
  text: string;
  audio: string | null;
  est_seconds: number;
  /** In script order; [] for a v1 step. */
  cues: TourCue[];
  /** The bed's level under this step (0..1); null = unity. */
  bed_gain: number | null;
}

export interface Tour {
  id: string;
  title: string;
  steps: TourStep[];
}

/** Where the bed's loop runs in the decoded file, in seconds (shell/tour/bed.ts). */
export interface BedLoop {
  start_s: number;
  end_s: number;
}

export interface TourScript {
  version: string;
  /** The player generation the script needs (TOUR_PLAYER); 1 when absent. */
  player: number;
  /** The drone under the tour, relative to the base; null = none (a v1 script). */
  bed: string | null;
  /** The bed's true loop; null = none given (the player finds the audible ends). */
  bedLoop: BedLoop | null;
  tours: Tour[];
}

/** One step as THIS install plays it (after the edition filter). */
export interface PlayStep {
  id: string;
  action: TourAction;
  route: string | null;
  target: string | null;
  text: string;
  /** Relative to the base; null = no audio (the caption is timed). */
  audio: string | null;
  /** How long the caption stays when there is no audio (or it fails). */
  seconds: number;
  /** Said with its `air_text` because the install's edition is below the step's. */
  substituted: boolean;
  /** What okuro shows while the words play ([] for an air variant). */
  cues: TourCue[];
  /** The bed's level under the step (0..1); null = unity. */
  bedGain: number | null;
}

/** A step lasts at least this long without audio, whatever the script says. */
export const MIN_SECONDS = 2;
/** Reading speed for a step with no usable `est_seconds` (words per second). */
const WORDS_PER_SECOND = 2.6;

const str = (v: unknown): string | null => (typeof v === "string" && v.trim() ? v.trim() : null);

/** Seconds for `text` when the script gives none. */
export function estimateSeconds(text: string): number {
  const words = text.split(/\s+/).filter(Boolean).length;
  return Math.max(MIN_SECONDS, Math.ceil(words / WORDS_PER_SECOND));
}

/** A cue as written, or null when it could not show anything: an unknown
 *  action reads as `point`; a point / open_page without a target is dropped. */
function parseCue(raw: unknown): TourCue | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const target = str(r.target);
  const action = (CUE_ACTIONS as readonly string[]).includes(String(r.action)) ? (r.action as CueAction) : "point";
  if (!target && (action === "point" || action === "open_page")) return null;
  const at = r.at_ms === null || r.at_ms === undefined ? NaN : Number(r.at_ms);
  return { phrase: str(r.phrase) ?? "", target, action, at_ms: Number.isFinite(at) && at >= 0 ? at : null };
}

function parseStep(raw: unknown): TourStep | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const id = str(r.id);
  const text = str(r.text);
  if (!id || !text) return null;
  const action = (ACTIONS as readonly string[]).includes(String(r.action)) ? (r.action as TourAction) : "speak";
  const edition = (EDITIONS as readonly string[]).includes(String(r.min_edition)) ? (r.min_edition as Edition) : "pro";
  const est = Number(r.est_seconds);
  const gain = r.bed_gain === null || r.bed_gain === undefined ? NaN : Number(r.bed_gain);
  return {
    id,
    min_edition: edition,
    air_text: str(r.air_text),
    route: str(r.route),
    action,
    target: str(r.target),
    text,
    audio: str(r.audio),
    est_seconds: Number.isFinite(est) && est > 0 ? est : estimateSeconds(text),
    cues: Array.isArray(r.cues) ? r.cues.map(parseCue).filter((c): c is TourCue => c !== null) : [],
    bed_gain: Number.isFinite(gain) ? Math.min(1, Math.max(0, gain)) : null,
  };
}

/** The script, or null when it is not one (no version, no tours). */
export function parseScript(raw: unknown): TourScript | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const version = str(r.version);
  if (!version || !Array.isArray(r.tours)) return null;
  const tours: Tour[] = [];
  for (const t of r.tours) {
    if (!t || typeof t !== "object") continue;
    const tr = t as Record<string, unknown>;
    const id = str(tr.id);
    if (!id || !Array.isArray(tr.steps)) continue;
    const steps = tr.steps.map(parseStep).filter((s): s is TourStep => s !== null);
    if (steps.length) tours.push({ id, title: str(tr.title) ?? id, steps });
  }
  const player = Number(r.player);
  return tours.length
    ? { version, player: Number.isInteger(player) && player >= 1 ? player : 1, bed: str(r.bed), bedLoop: parseBedLoop(r.bed_loop), tours }
    : null;
}

/** `bed_loop` as written, or null when it is not a loop (0 <= start < end). */
function parseBedLoop(raw: unknown): BedLoop | null {
  if (!raw || typeof raw !== "object") return null;
  const r = raw as Record<string, unknown>;
  const start = Number(r.start_s ?? 0);
  const end = Number(r.end_s);
  return Number.isFinite(start) && Number.isFinite(end) && start >= 0 && end > start ? { start_s: start, end_s: end } : null;
}

/** The script needs a newer player than this bundle has: this page is stale. */
export function needsNewerPlayer(script: TourScript | null, player: number = TOUR_PLAYER): boolean {
  return !!script && script.player > player;
}

export function tourOf(script: TourScript | null, id: string): Tour | null {
  return script?.tours.find((t) => t.id === id) ?? null;
}

const rank = (e: string): number => {
  const i = (EDITIONS as readonly string[]).indexOf(e);
  return i < 0 ? EDITIONS.length - 1 : i;
};

/** The install's edition as the player reads it: an unknown or missing
 *  one is `air` — a tour never promises what an install may not have. */
export function editionOf(raw: unknown): Edition {
  const e = String(raw ?? "").toLowerCase();
  return (EDITIONS as readonly string[]).includes(e) ? (e as Edition) : "air";
}

/** `audio/full/fu-27.mp3` → `audio/full/fu-27-air.mp3` (the storyboard's air rule). */
export function airAudio(audio: string | null): string | null {
  if (!audio) return null;
  return /\.mp3$/i.test(audio) ? audio.replace(/\.mp3$/i, "-air.mp3") : `${audio}-air`;
}

/** The suffix of a dismiss line's id (`in-99`). */
export const DISMISS_SUFFIX = "-99";
export const isDismissLine = (step: Pick<TourStep, "id">): boolean => step.id.endsWith(DISMISS_SUFFIX);

/** One step as this install plays it, or null (above its edition, no air_text). */
function playStep(s: TourStep, edition: Edition): PlayStep | null {
  if (rank(s.min_edition) <= rank(edition)) {
    return {
      id: s.id, action: s.action, route: s.route, target: s.target, text: s.text,
      audio: s.audio, seconds: Math.max(MIN_SECONDS, s.est_seconds), substituted: false,
      cues: s.cues, bedGain: s.bed_gain,
    };
  }
  if (!s.air_text) return null;
  // Speech only — no motion, no cues. A choice stays a choice (its buttons
  // are the tour's, not a feature); `home` stays home.
  const action: TourAction = s.action === "choice" || s.action === "home" ? s.action : "speak";
  return {
    id: s.id, action, route: null, target: null, text: s.air_text,
    audio: airAudio(s.audio), seconds: Math.max(MIN_SECONDS, estimateSeconds(s.air_text)),
    substituted: true, cues: [], bedGain: s.bed_gain,
  };
}

/**
 * WHEN EACH CUE FIRES, in ms from the start of the step's narration, in the
 * order they fire. `durationMs` is the clip's length (its metadata), else the
 * step's seconds. A cue's `at_ms` wins; a null one is ESTIMATED: the phrase's
 * character offset in the spoken text over the text's length, times the
 * duration. Phrases are looked up in script order, each after the last one
 * found, so a word said twice cues where each cue says. A phrase the text does
 * not hold (and no `at_ms`) fires at the start: the thing is still shown.
 * Every time is clamped into the clip.
 */
export function cueTimes(step: Pick<PlayStep, "text" | "cues">, durationMs: number): { cue: TourCue; ms: number }[] {
  const text = step.text.toLowerCase();
  const span = Math.max(0, durationMs);
  let from = 0;
  const out = step.cues.map((cue, order) => {
    let ms = cue.at_ms;
    const phrase = cue.phrase.toLowerCase();
    let at = phrase ? text.indexOf(phrase, from) : -1;
    if (at < 0 && phrase) at = text.indexOf(phrase);
    if (at >= 0) from = at + phrase.length;
    if (ms === null) ms = at >= 0 && text.length ? (at / text.length) * span : 0;
    return { cue, ms: Math.min(Math.max(0, Math.round(ms)), span), order };
  });
  out.sort((a, b) => a.ms - b.ms || a.order - b.order);
  return out.map(({ cue, ms }) => ({ cue, ms }));
}

/** The steps of `tour` this install plays, in order (see TIERS above). */
export function stepsFor(tour: Tour, edition: Edition): PlayStep[] {
  const out: PlayStep[] = [];
  for (const s of tour.steps) {
    if (isDismissLine(s)) continue;
    const p = playStep(s, edition);
    if (p) out.push(p);
  }
  return out;
}

/** What okuro says when a running tour is closed: the intro's `-99` step
 *  (else any tour's), as this install plays it; null when the script has none. */
export function dismissLine(script: TourScript | null, edition: Edition): PlayStep | null {
  if (!script) return null;
  const tours = [...script.tours].sort((a, b) => Number(b.id === "intro") - Number(a.id === "intro"));
  for (const t of tours) {
    const s = t.steps.find(isDismissLine);
    const p = s ? playStep(s, edition) : null;
    if (p) return p;
  }
  return null;
}

/** `a` is a newer dotted version than `b` (`3.10.0` > `3.9.2`). */
export function newer(a: string, b: string): boolean {
  const pa = a.split(/[.+-]/).map((x) => parseInt(x, 10));
  const pb = b.split(/[.+-]/).map((x) => parseInt(x, 10));
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const x = Number.isFinite(pa[i]) ? pa[i]! : 0;
    const y = Number.isFinite(pb[i]) ? pb[i]! : 0;
    if (x !== y) return x > y;
  }
  return false;
}

/** What the first open of this version offers. */
export interface Opening {
  /** welcome: a fresh install; whatsnew: an install that saw an older tour. */
  kind: "welcome" | "whatsnew";
  /** The tour "Show okuro" starts. */
  tour: TourId;
  version: string;
}

/**
 * THE UPGRADER / FRESH DECISION, from two server-side facts (so every
 * window agrees):
 *   `lastSeen`  the tour version this install was last OFFERED
 *               (config.yaml `tour.last_seen_version`) — the "already
 *               offered" memory;
 *   `previous`  an older okuro that ran on this install, read from its
 *               migration ledger (every applied migration row records the
 *               version that applied it — web/tour_page.py
 *               `previous_version`); null = only this version ever ran.
 *
 *   offered this version (or a newer one)    → nothing: once per version, and
 *                                              a downgrade never replays an
 *                                              old "what's new"
 *   offered an older one, or an older okuro
 *   ran here (3.1.1 → 3.3.0: never offered)  → an upgrader: what's new
 *   neither                                  → a fresh install: the intro
 *                                              (which ends in the choice)
 * A script without the tour a case needs offers nothing.
 */
export function opening(script: TourScript | null, lastSeen: string | null, previous: string | null = null): Opening | null {
  if (!script) return null;
  const seen = str(lastSeen);
  if (seen && !newer(script.version, seen)) return null;
  if (seen || str(previous)) {
    return tourOf(script, "whatsnew") ? { kind: "whatsnew", tour: "whatsnew", version: script.version } : null;
  }
  if (tourOf(script, "intro")) return { kind: "welcome", tour: "intro", version: script.version };
  if (tourOf(script, "overview")) return { kind: "welcome", tour: "overview", version: script.version };
  return null;
}

/** The audio's URL under the base, or null. */
export function audioUrl(base: string, audio: string | null): string | null {
  if (!audio) return null;
  if (/^[a-z]+:|^\//i.test(audio)) return null; // the script names files in the folder only
  const b = base.endsWith("/") ? base : `${base}/`;
  return `${b}${audio.replace(/^\.\//, "")}`;
}
