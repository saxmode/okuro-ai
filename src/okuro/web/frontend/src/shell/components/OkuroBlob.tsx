// SPDX-License-Identifier: Apache-2.0
/**
 * OKURO'S BODY — the look of the one blob, whatever it is doing. The REAL
 * blob: the same `PulseEngine` the sidebar draws with, on its own canvas, at
 * `size` px; CopresenceLayer flies and scales it (motion lives there, the look
 * lives here).
 *
 * IT IS OKURO'S WHOLE ACTIVITY, NOT ONLY THIS CHAT'S. The sidebar blob shows
 * every agent at work (size = the shell's pulse intensity, `PulseData.tsx`);
 * while okuro lives in the chat the sidebar engine is gone, so this engine
 * takes the same feed (`useShellPulse`: activity, roles, the call stream —
 * the provider's one subscription, never a second). The chat's mood COMPOSES
 * with it: its energy is a FLOOR (`setActivityFloor`), the system level rules
 * above it — max(system, mood) — so other agents working make okuro visibly
 * busy even while this chat is idle, and this chat working shows even when
 * nothing else runs. Every mood keeps its tempo and envelope.
 *
 * THE VOCABULARY IS THE ENGINE'S OWN. Two engine controls carry a state —
 * ENERGY (the floor: size, how star-shaped the outline is, glow strength) and
 * TEMPO (`setTempo`: how fast the outline moves). Colour is okuro's accent in
 * every state — one blob, one identity — and the body adds an envelope only
 * where the engine has no word for it (okuro-blob.css):
 *
 *   state   where      energy  tempo  envelope              reads as
 *   idle    home       0       1.0    —                     the sidebar at rest
 *   ask     page/home  0.20    0.3    warning ring          holding its breath for you
 *   read    page       0.30    0.5    —                     small, slow, taking it in
 *   listen  home       0.40    0.8    leans in (scale)      attending to you
 *   show    page       0.55    1.0    grows/shrinks         "here" — pointing
 *   work    home       0.60    1.3    an orbiting arc       busy — a turn in flight
 *   answer  home       0.70    1.6    —                     lively, speaking
 *   write   page       0.95    2.2    —                     big, spiky, quick — making
 *
 * Energy is a ladder (no two states share a rung), so the still poses differ
 * too. Home states are seen at 120 px in the stage (48 px in the phone's
 * peek), page states at ~46 px on the page; within each group the energy gap
 * is at least 0.25 or an envelope. Home `ask` is a question the chat's dock
 * holds while okuro waits in the stage.
 *
 * IT ALWAYS MOVES WHILE IT CAN BE SEEN — owner rule, twice: "if the blob is
 * in the chat panel it must move". Idle is not a frozen frame: it is the
 * sidebar blob at rest, calm breathing at the sidebar's own tempo and level
 * (rung 0, so the system's activity alone sets it). The loop pauses ONLY while
 * the page is hidden (a background tab) and resumes when it is shown. The
 * cost is the sidebar's: one engine runs at a time — the sidebar's is
 * destroyed while okuro lives in the chat (Blob.tsx `useOkuroAway`).
 *
 * REDUCED MOTION never runs the loop: the engine draws ONE still frame per
 * state (`drawStill`, at the composed level) and the envelopes hold still
 * (okuro-blob.css).
 */
import { useEffect, useRef, useState } from "react";
import { PulseEngine } from "@/lib/pulse-engine";
import type { CoState } from "../chat/copresence";
import { useShellPulse } from "./PulseData";
import "../styles/okuro-blob.css";

export interface BlobLook {
  /** Engine activity, 0..1: size, outline deformation, glow. */
  energy: number;
  /** Engine tempo: how fast the outline moves (1 = as authored). */
  tempo: number;
}

/** The table in the header, as data. */
export const BLOB_LOOK: Readonly<Record<CoState, BlobLook>> = {
  idle: { energy: 0, tempo: 1 },
  ask: { energy: 0.2, tempo: 0.3 },
  read: { energy: 0.3, tempo: 0.5 },
  listen: { energy: 0.4, tempo: 0.8 },
  show: { energy: 0.55, tempo: 1 },
  work: { energy: 0.6, tempo: 1.3 },
  answer: { energy: 0.7, tempo: 1.6 },
  write: { energy: 0.95, tempo: 2.2 },
};

/** The engine controls the loop policy drives — the whole of it, for tests. */
export type RestEngine = Pick<PulseEngine, "pause" | "resume" | "setTempo" | "setActivityFloor">;

/** The level a still pose is drawn at: the mood's rung, or the system's if higher. */
function composedLevel(state: CoState, systemIntensity: number): number {
  return Math.max(BLOB_LOOK[state].energy, systemIntensity);
}

/**
 * WHEN THE LOOP RUNS: whenever the blob can be seen (see the header). It
 * never pauses for idleness; it pauses only while the page is hidden and
 * resumes when the page is shown. `enter` is every state change: the mood's
 * rung (a floor under the system's level) and its tempo.
 */
export class BlobRest {
  private hidden = false;

  constructor(
    private readonly engine: RestEngine,
    private readonly onPaused: (paused: boolean) => void = () => {},
  ) {}

  enter(state: CoState): void {
    const look = BLOB_LOOK[state];
    this.engine.setActivityFloor(look.energy);
    this.engine.setTempo(look.tempo);
    this.apply();
  }

  setHidden(hidden: boolean): void {
    if (hidden === this.hidden) return;
    this.hidden = hidden;
    this.apply();
  }

  dispose(): void {}

  private apply(): void {
    if (this.hidden) this.engine.pause();
    else this.engine.resume();
    this.onPaused(this.hidden);
  }
}

export function OkuroBlob({ state, animate, size }: { state: CoState; animate: boolean; size: number }) {
  const bodyRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const engineRef = useRef<PulseEngine | null>(null);
  const restRef = useRef<BlobRest | null>(null);
  const stateRef = useRef(state);
  // No 2D canvas (a locked-down browser, jsdom): the still accent dot stands in.
  const [noCanvas, setNoCanvas] = useState(false);
  // OKURO'S WHOLE ACTIVITY (see the header): the sidebar's feed, read from the
  // shell's one subscription. The latest reading also seeds a new engine.
  const pulse = useShellPulse();
  const pulseRef = useRef(pulse);
  useEffect(() => {
    pulseRef.current = pulse;
  });
  const intensity = pulse.activity?.intensity ?? 0;

  // One engine per mount (and per reduced-motion flip); it lives as long as the blob.
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || noCanvas) return undefined;
    let engine: PulseEngine;
    try {
      engine = new PulseEngine({ canvas, transparent: true });
    } catch {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- one-way fallback, once
      setNoCanvas(true);
      return undefined;
    }
    engine.sizeImmediate();
    engineRef.current = engine;
    const now = pulseRef.current;
    if (now.activity) engine.updateActivity(now.activity);
    engine.updateActiveRoles(now.activeRoles, now.isActive);
    if (!animate) {
      // The still pose is drawn by the effect below (it follows the system too).
      return () => {
        engineRef.current = null;
        engine.destroy();
      };
    }
    if (now.activityStream.length) engine.processActivityStream(now.activityStream);
    engine.start();
    const rest = new BlobRest(engine, (paused) => bodyRef.current?.toggleAttribute("data-paused", paused));
    restRef.current = rest;
    rest.enter(stateRef.current);
    const onVisibility = () => rest.setHidden(document.visibilityState === "hidden");
    onVisibility();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      rest.dispose();
      restRef.current = null;
      engineRef.current = null;
      engine.destroy();
    };
  }, [animate, noCanvas]);

  // Every state change: the new look, and the loop wakes.
  useEffect(() => {
    if (stateRef.current === state) return;
    stateRef.current = state;
    if (animate) restRef.current?.enter(state);
  }, [state, animate]);

  // Reduced motion: one still pose, at the mood's rung or the system's level.
  const still = animate ? null : composedLevel(state, intensity);
  useEffect(() => {
    if (still !== null) engineRef.current?.drawStill(still);
  }, [still, noCanvas]);

  // THE SIDEBAR'S THREE PUSHES (Blob.tsx), each on its own dependency — they
  // arrive at different rates.
  useEffect(() => {
    if (pulse.activity) engineRef.current?.updateActivity(pulse.activity);
  }, [pulse.activity]);
  useEffect(() => {
    engineRef.current?.updateActiveRoles(pulse.activeRoles, pulse.isActive);
  }, [pulse.activeRoles, pulse.isActive]);
  useEffect(() => {
    if (pulse.activityStream.length) engineRef.current?.processActivityStream(pulse.activityStream);
  }, [pulse.activityStream]);

  return (
    <div ref={bodyRef} className="co-agent-body" data-state={state}>
      {noCanvas ? (
        <span className="co-dot" aria-hidden />
      ) : (
        <div className="co-blob" style={{ width: size, height: size }}>
          <canvas ref={canvasRef} aria-hidden />
        </div>
      )}
    </div>
  );
}
