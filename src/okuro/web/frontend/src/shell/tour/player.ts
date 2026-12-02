// SPDX-License-Identifier: Apache-2.0
/**
 * THE TOUR PLAYER — the state machine that plays a scripted tour (owner spec
 * 2026-11-17). No LLM, no tokens: every step is DATA from the script
 * (shell/tour/script.ts) and every effect goes through a DRIVER, so this file
 * holds no DOM, no audio element and no co-presence import — the tests drive
 * it with a fake driver and fake timers.
 *
 *   idle ──offer──▶ splash ──begin──▶ starting ──okuro home──▶ playing
 *     ▲                │                                          │
 *     └──── stop ──────┴────────────── stop / last step ──────────┘
 *
 * WHERE THE TOUR PLAYS — its STAGE (owner feedback 2026-11-17, memory
 * 5e7c7a5a). Every tour starts at okuro's HOME, the blob in the left side
 * panel ("usually you'll find me here"): the intro line, the choice and the
 * side panel's own steps play there, the card beside it (stage `side`). The
 * chat panel is never opened at the start. A step whose action is
 * `open_panel` — or a cue that says so — flies okuro into the chat panel's
 * stage (stage `chat`), where it may stay for the rest of the tour; a `home`
 * step brings it back to the side panel. A tour the choice starts keeps the
 * stage it was in; every new tour starts home.
 *
 * A STEP (`enter`): okuro is recalled home, the driver ACTS (opens the step's
 * page, flies to its control, walks the page — the chat companion's own
 * ui_point / ui_walk handling, shell/tour/driver.ts) and the step NARRATES:
 *   - its audio plays; the step ends when the audio ENDS;
 *   - no audio, or the audio fails (missing file, a decode error, autoplay
 *     refused): the caption stays for the step's seconds, counted from the
 *     step's start — the tour works with zero audio files.
 * A CHOICE step narrates the same way, then counts down CHOICE_SECONDS on a
 * visible clock; no click → the default (Overview). Its buttons work from the
 * first moment.
 *
 * CUES — what okuro talks about is shown while it says it. A step's cues run
 * on the NARRATION CLOCK: it starts when the audio actually starts playing
 * (the driver's `start`, which also gives the clip's length), or — no audio,
 * or it failed — at the step's start with the step's seconds as the length.
 * Each cue fires at its time (script.ts `cueTimes`: its `at_ms`, else
 * estimated from its phrase) through the driver's `cue`, the same co-presence
 * handling a step's target gets. A cue never waits for anything: the step
 * moves on when its words end, whatever the cues did. Pause holds the
 * narration clock with the audio; next, stop and the end of the step drop the
 * cues still pending.
 *
 * THE BED (shell/tour/bed.ts): the script's `bed` loops under the whole tour —
 * started with the tour (fading in), held by pause, set to a step's
 * `bed_gain` (unity otherwise), faded out when the tour runs to its end. A
 * tour CLOSED by the user (✕ or Esc) says its goodbye line over the bed, and
 * the bed fades out after it (coordinator 2026-11-17); a second stop during
 * the goodbye, a close before anything played, and a HARD CLOSE of the app
 * (`close`: the host unmounting, the page going away) stop it at once. No bed
 * in the script, or none the browser can play: the tour runs without it.
 *
 * CONTROLS: pause / resume (the audio, the bed and whichever clocks run, kept
 * to the millisecond), next (a choice takes its default), stop (from
 * anywhere, splash included). `start(tour)` from the corner's "Show okuro"
 * entry plays one tour on its own.
 *
 * CLOSING A RUNNING TOUR says the DISMISS LINE first (the script's `-99`
 * step, script.ts `dismissLine`: "No problem. The tour waits in the corner…")
 * — narrated and acted like any step — then ends. A second stop while it
 * plays ends at once; so does closing the splash (the user said "Not now"
 * before anything opened, so nothing opens to say it).
 *
 * TWO CLOCKS, EACH ONE TIMER. The step's clock (the caption's time, or the
 * countdown's tick) and the narration clock (the next cue); pause keeps what
 * was left of each. Every callback carries the step's token, so an audio
 * `ended` — or a cue — from a step the user skipped never touches the next one.
 */
import { useSyncExternalStore } from "react";
import type { TourBed } from "./bed";
import {
  audioUrl,
  cueTimes,
  dismissLine,
  stepsFor,
  TOUR_BASE,
  tourOf,
  type Edition,
  type Opening,
  type PlayStep,
  type BedLoop,
  type TourCue,
  type TourId,
  type TourScript,
} from "./script";

/** The visible countdown on a choice, in seconds (owner spec: three). */
export const CHOICE_SECONDS = 3;
/** The choice's buttons → the tour each starts. No click → DEFAULT_CHOICE. */
export const CHOICES = { details: "full", overview: "overview" } as const satisfies Record<string, TourId>;
export const DEFAULT_CHOICE: TourId = CHOICES.overview;
/** The tours the corner's "Show okuro" entry offers, in its order. */
export const ENTRY_TOURS: readonly TourId[] = ["overview", "full", "whatsnew"];

/** A playing audio file. */
export interface TourAudio {
  pause(): void;
  resume(): void;
  stop(): void;
}

/** What the driver tells the player about a playing file. */
export interface TourAudioEvents {
  /** It really started playing; its length in ms when the file says (else null). */
  start(durationMs: number | null): void;
  end(): void;
  fail(): void;
}

/** Everything the player does to the world. */
export interface TourDriver {
  /** The tour takes okuro (co-presence on for the tour). */
  begin(): void;
  /** …and gives it back as it was. */
  end(): void;
  /** okuro's home for the tour is the side panel's blob (stage `side`);
   *  resolves true once it is there. Never opens the chat panel. */
  home(): Promise<boolean>;
  /** Fly okuro into the chat panel's stage (stage `chat`): the panel opens. */
  toChat(): void;
  /** Move okuro for the step: its page, its control, a walk of the page. */
  act(step: PlayStep): void;
  /** Move okuro for one cue — the same handling a step's target gets. */
  cue(cue: TourCue): void;
  /** okuro home, whatever it was doing on the page. */
  recall(): void;
  /** Play `url`; null when it cannot even start (then the caption is timed). */
  play(url: string, on: TourAudioEvents): TourAudio | null;
  /** Loop the bed at `url` under the tour, between `loop`'s points; null when it cannot. */
  bed(url: string, loop: BedLoop | null): TourBed | null;
}

export type TourPhase = "idle" | "splash" | "starting" | "playing";
/** Where okuro and the tour's card are: home in the side panel, or the chat's stage. */
export type TourStage = "side" | "chat";

export interface TourView {
  phase: TourPhase;
  /** What the splash says (welcome / what's new in <version>). */
  opening: Opening | null;
  tour: string | null;
  title: string | null;
  index: number;
  count: number;
  step: PlayStep | null;
  paused: boolean;
  /** The step is a choice: its buttons show. */
  choosing: boolean;
  /** Seconds left before the choice takes its default; null before it counts. */
  countdown: number | null;
  /** The step's narration: its audio plays, or the caption is timed. */
  voice: "audio" | "caption" | null;
  /** The tours the corner entry can start (the script has them). */
  entries: TourId[];
  edition: Edition;
  /** The tour was closed: okuro says its dismiss line, then the tour ends. */
  closing: boolean;
  /** Where okuro (and the card) is: the side panel, or the chat's stage. */
  stage: TourStage;
}

const IDLE: TourView = {
  phase: "idle", opening: null, tour: null, title: null, index: 0, count: 0, step: null, paused: false,
  choosing: false, countdown: null, voice: null, entries: [], edition: "air", closing: false, stage: "side",
};

export interface TourPlayer {
  get(): TourView;
  subscribe(listener: () => void): () => void;
  /** The script, the install's edition and where the files are served. */
  load(input: { script: TourScript | null; edition: Edition; base?: string }): void;
  setDriver(driver: TourDriver | null): void;
  /** Show the splash for this version's opening. */
  offer(opening: Opening): void;
  /** "Show okuro" on the splash: the opening's tour. */
  begin(): Promise<boolean>;
  /** Play one tour (the corner entry; a choice). False when there is none. */
  start(id: TourId): Promise<boolean>;
  pause(): void;
  resume(): void;
  togglePause(): void;
  /** The next step (a choice takes its default). */
  next(): void;
  /** A choice's button. */
  choose(id: TourId): void;
  /** Close: the splash or the tour, at any time (a running tour says its goodbye). */
  stop(): void;
  /** HARD CLOSE (the app goes away): everything stops at once — no goodbye
   *  line, no fade; the stage is handed back. */
  close(): void;
}

export function createTourPlayer(): TourPlayer {
  let view: TourView = IDLE;
  const listeners = new Set<() => void>();
  let script: TourScript | null = null;
  let edition: Edition = "air";
  let base = TOUR_BASE;
  let driver: TourDriver | null = null;
  let steps: PlayStep[] = [];
  /** The tour owns the stage (driver.begin ran, driver.end not yet). */
  let session = false;
  /** Bumps on every step change and stop: a stale callback does nothing. */
  let token = 0;
  let audio: TourAudio | null = null;
  // THE ONE CLOCK
  let timer: ReturnType<typeof setTimeout> | null = null;
  let due = 0;
  let pending: (() => void) | null = null;
  let left: number | null = null;
  /** When the current step began (its caption's seconds count from here). */
  let stepAt = 0;
  /** The step's narration is over (audio ended, or its caption's time). */
  let narrated = false;
  /** The drone under the tour (null: none in the script, or none playable). */
  let bed: TourBed | null = null;
  // THE NARRATION CLOCK (the step's cues)
  let cues: { cue: TourCue; ms: number }[] = [];
  let cueNext = 0;
  /** Date.now() when the narration clock read 0. */
  let cueZero = 0;
  /** The clock's reading while paused (null: running, or not started). */
  let cueHeld: number | null = null;
  let cueTimer: ReturnType<typeof setTimeout> | null = null;
  /** The current step's cues have started (once a step). */
  let cuesOn = false;

  function emit(patch: Partial<TourView>): void {
    view = { ...view, ...patch };
    for (const l of listeners) l();
  }

  function clearClock(): void {
    if (timer) clearTimeout(timer);
    timer = null;
    pending = null;
    left = null;
  }

  /** Run `fn` in `ms` — or, while paused, keep it for `resume`. */
  function schedule(ms: number, fn: () => void): void {
    clearClock();
    pending = fn;
    if (view.paused) {
      left = ms;
      return;
    }
    due = Date.now() + ms;
    timer = setTimeout(() => {
      timer = null;
      const f = pending;
      pending = null;
      f?.();
    }, ms);
  }

  function silence(): void {
    audio?.stop();
    audio = null;
  }

  /** Drop the step's cues: those still pending never fire. */
  function clearCues(): void {
    if (cueTimer) clearTimeout(cueTimer);
    cueTimer = null;
    cues = [];
    cueNext = 0;
    cueHeld = null;
    cuesOn = false;
  }

  /** The narration clock starts: at `zero` (Date.now() terms), `durationMs` long. */
  function startCues(my: number, durationMs: number, zero: number): void {
    const step = view.step;
    if (my !== token || cuesOn || !step?.cues.length) return;
    cuesOn = true;
    cues = cueTimes(step, durationMs);
    cueNext = 0;
    cueZero = zero;
    if (view.paused) cueHeld = Date.now() - zero;
    else nextCue(my);
  }

  function nextCue(my: number): void {
    if (cueTimer) clearTimeout(cueTimer);
    cueTimer = null;
    const c = cues[cueNext];
    if (my !== token || view.paused || !c) return;
    cueTimer = setTimeout(() => {
      cueTimer = null;
      if (my !== token) return;
      cueNext += 1;
      fire(c.cue);
      nextCue(my);
    }, Math.max(0, c.ms - (Date.now() - cueZero)));
  }

  /** One cue: what it names is shown now; `open_panel` takes okuro to the chat. */
  function fire(cue: TourCue): void {
    if (cue.action === "open_panel") toStage("chat");
    driver?.cue(cue);
  }

  /** okuro's home for the tour (and the card with it) is `stage`. Said again
   *  it is said again: an `open_panel` reopens a panel the user closed. */
  function toStage(stage: TourStage): void {
    if (view.stage !== stage) emit({ stage });
    if (stage === "chat") driver?.toChat();
    else void driver?.home();
  }

  function entriesOf(s: TourScript | null): TourId[] {
    return ENTRY_TOURS.filter((id) => !!tourOf(s, id));
  }

  /** Over: okuro home, the stage handed back, the player idle. The bed fades
   *  out when the tour ran to its END (the goodbye line included); it stops
   *  at once on `stop` (a second close, a hard close). */
  function finish(how: "end" | "stop" = "end"): void {
    token += 1;
    clearClock();
    clearCues();
    silence();
    if (how === "end") bed?.fadeOut();
    else bed?.stop();
    bed = null;
    if (session && driver) {
      driver.recall();
      driver.end();
    }
    session = false;
    steps = [];
    emit({ ...IDLE, entries: entriesOf(script), edition });
  }

  /** The step's narration is over: a choice counts down, any other step ends. */
  function onNarrated(my: number): void {
    if (my !== token || narrated) return;
    narrated = true;
    silence();
    const step = view.step;
    if (step?.action === "choice") countdown(my, CHOICE_SECONDS);
    else enter(view.index + 1);
  }

  function countdown(my: number, n: number): void {
    if (my !== token) return;
    emit({ countdown: n });
    if (n <= 0) {
      player.choose(DEFAULT_CHOICE);
      return;
    }
    schedule(1000, () => countdown(my, n - 1));
  }

  /** No audio (or it failed): the caption's time, from the step's start —
   *  and the cues on the same clock, if the audio never started them. */
  function timedCaption(my: number): void {
    if (my !== token || narrated) return;
    audio = null;
    const step = view.step;
    if (!step) return;
    emit({ voice: "caption" });
    const rest = Math.max(0, step.seconds * 1000 - (Date.now() - stepAt));
    schedule(rest, () => onNarrated(my));
    startCues(my, step.seconds * 1000, stepAt);
  }

  function enter(index: number): void {
    token += 1;
    const my = token;
    clearClock();
    clearCues();
    silence();
    narrated = false;
    const step = steps[index];
    if (!step) {
      finish("end");
      return;
    }
    stepAt = Date.now();
    emit({ index, step, choosing: step.action === "choice", countdown: null, voice: null, paused: false });
    bed?.level(step.bedGain ?? 1);
    driver?.recall();
    if (step.action === "open_panel") toStage("chat");
    else if (step.action === "home") toStage("side");
    driver?.act(step);
    const url = audioUrl(base, step.audio);
    const playing = url && driver
      ? driver.play(url, {
          start: (ms) => startCues(my, ms ?? step.seconds * 1000, Date.now()),
          end: () => onNarrated(my),
          fail: () => timedCaption(my),
        })
      : null;
    if (my !== token) {
      playing?.stop(); // the audio failed synchronously and the step already moved on
      return;
    }
    if (playing && !narrated && view.voice !== "caption") {
      audio = playing;
      emit({ voice: "audio" });
    } else if (!playing) timedCaption(my);
  }

  async function play(id: TourId, opening: Opening | null): Promise<boolean> {
    const tour = tourOf(script, id);
    const list = tour ? stepsFor(tour, edition) : [];
    if (!tour || !list.length || !driver) return false;
    token += 1;
    const my = token;
    clearClock();
    clearCues();
    silence();
    steps = list;
    const fresh = !session;
    emit({
      ...IDLE, phase: "starting", opening, tour: tour.id, title: tour.title, count: list.length,
      entries: entriesOf(script), edition, stage: fresh ? "side" : view.stage,
    });
    if (fresh) {
      // A NEW TOUR STARTS HOME, in the side panel — never in the chat. The bed
      // starts here, inside the click that started the tour (the browser lets
      // audio begin only from a user's gesture).
      session = true;
      driver.begin();
      const bedUrl = audioUrl(base, script?.bed ?? null);
      bed = bedUrl ? driver.bed(bedUrl, script?.bedLoop ?? null) : null;
      const ready = await driver.home();
      if (my !== token) return false; // stopped (or another tour started) meanwhile
      if (!ready) {
        finish("stop");
        return false;
      }
    }
    emit({ phase: "playing" });
    enter(0);
    return true;
  }

  const player: TourPlayer = {
    get: () => view,
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    load(input) {
      script = input.script;
      edition = input.edition;
      if (input.base) base = input.base;
      emit({ entries: entriesOf(script), edition });
    },
    setDriver(d) {
      driver = d;
    },
    offer(opening) {
      if (view.phase !== "idle" || !tourOf(script, opening.tour)) return;
      emit({ phase: "splash", opening });
    },
    begin() {
      const opening = view.opening;
      if (view.phase !== "splash" || !opening) return Promise.resolve(false);
      return play(opening.tour, opening);
    },
    start(id) {
      return play(id, null);
    },
    pause() {
      if (view.phase !== "playing" || view.paused) return;
      audio?.pause();
      bed?.pause();
      if (timer) {
        clearTimeout(timer);
        timer = null;
        left = Math.max(0, due - Date.now());
      }
      if (cuesOn && cueHeld === null) {
        if (cueTimer) clearTimeout(cueTimer);
        cueTimer = null;
        cueHeld = Date.now() - cueZero;
      }
      emit({ paused: true });
    },
    resume() {
      if (!view.paused) return;
      emit({ paused: false });
      audio?.resume();
      bed?.resume();
      if (pending && left !== null) {
        const fn = pending;
        const ms = left;
        schedule(ms, fn);
      }
      if (cueHeld !== null) {
        cueZero = Date.now() - cueHeld;
        cueHeld = null;
        nextCue(token);
      }
    },
    togglePause() {
      if (view.paused) player.resume();
      else player.pause();
    },
    next() {
      if (view.phase !== "playing") return;
      if (view.choosing) {
        player.choose(DEFAULT_CHOICE);
        return;
      }
      enter(view.index + 1);
    },
    choose(id) {
      if (view.phase !== "playing" || !view.choosing) return;
      const tour = tourOf(script, id);
      // A choice the script has no tour for (or none this edition plays) ends it.
      if (!tour || !stepsFor(tour, edition).length) {
        finish("end");
        return;
      }
      void play(id, null);
    },
    stop() {
      if (view.phase === "idle") return;
      // A running tour closes with its dismiss line (once), the bed under it
      // (finish("end") fades it after); anything else ends now.
      const line = view.phase === "playing" && !view.closing ? dismissLine(script, edition) : null;
      if (!line || !driver) {
        finish("stop");
        return;
      }
      steps = [line];
      emit({ closing: true, count: 1, choosing: false, countdown: null });
      enter(0);
    },
    close() {
      if (view.phase === "idle") return;
      finish("stop");
    },
  };
  return player;
}

/** The app's one player (TourHost loads it and sets its driver). */
export const tour = createTourPlayer();

export function useTour(): TourView {
  return useSyncExternalStore(tour.subscribe, tour.get);
}
