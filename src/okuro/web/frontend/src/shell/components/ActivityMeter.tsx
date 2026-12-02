// SPDX-License-Identifier: Apache-2.0
/**
 * THE PANEL'S ACTIVITY METER — `23 C · 5 A` and a bar per bucket.
 *
 * ===========================================================================
 * WHERE THIS COMES FROM, AND WHY IT IS A RESTORATION RATHER THAN AN INVENTION
 * ===========================================================================
 * The standalone shell prototype
 * (`projects/okuro-ui-redesign-prototype/index.html:26`, outside this repo)
 * ends the panel with one element the shell never built:
 *
 *     <div class="weather">23 C · 5 A <i aria-hidden="true"></i></div>
 *     .weather i { width:112px; height:18px;
 *       background: repeating-linear-gradient(90deg, fg 0 2px, transparent 2px 5px);
 *       clip-path: polygon(0 75%, 6% 50%, 10% 88%, 15% 22%, …) }
 *
 * The owner confirmed 2026-09-16 that `C` and `A` are the OLD PULSE PANEL'S
 * `CALLS` and `AGENTS` stat pair — the row `pulse-canvas.tsx:518-519` rendered
 * and the cutover dropped. So this is that stat pair, in the shape the redesign
 * gives it. The p1 confirmation mockup already lacked the strip, which means it
 * was never built rather than broken later.
 *
 * ===========================================================================
 * THE PROTOTYPE'S BARS ARE A PICTURE; THESE ARE THE DATA
 * ===========================================================================
 * `clip-path` with nineteen hand-written vertices is a mock — the same nineteen
 * spikes at every activity level, forever. The owner asked for the bar ANIMATION,
 * so the bars carry a real reading:
 *
 *   60 buckets x 150ms = the 9s the strip spans. Newest on the RIGHT, so it
 *   reads the way a timeline does. It was 24 x 2.5s, then 60 x 1s, then
 *   60 x 500ms; the constants below carry why the step is 150ms (owner,
 *   2026-09-23) and why the COUNT, not the span, is what had to stay fixed.
 *
 * WHAT IS KEPT FROM THE PROTOTYPE is the GRAMMAR, because that is the design:
 * 2px bar, 3px gap, 18px tall — exactly its `0 2px, transparent 2px 5px` pitch.
 * 24 bars at that pitch is 117px against its 112px, i.e. the same strip, now
 * with a bucket count that means something.
 *
 * ===========================================================================
 * THREE THINGS THIS DELIBERATELY DOES NOT DO
 * ===========================================================================
 * ITEMS 1 AND 2 NO LONGER HOLD — the owner reversed both on 2026-09-19 (*"the
 * meter moves the bar and lets it grow again … the idea is only move"*). The
 * meter now owns a timer and normalises against a fixed ceiling, and the two
 * comments at `samples` and `bars` below carry the reasoning. They are kept
 * here because a reader who meets the ring needs to know these were arguments
 * that LOST, not oversights. Item 3 stands unchanged.
 *
 * 1. NO TIMER OF ITS OWN. The heights are a pure function of `activityStream`,
 *    which the hook already prunes every 2s. A second interval here would be a
 *    second clock disagreeing with the first about what "the last minute" is.
 *
 * 2. NO NORMALISATION AGAINST A FIXED CEILING. The tallest bucket in the window
 *    is full height, so the shape reads at one call a minute and at two hundred.
 *    An absolute ceiling would make every ordinary minute a flat line — which is
 *    the same "authored for one magnitude" mistake the engine's geometry just
 *    had.
 *
 * 3. NO FAKE ZERO. `activity === undefined` means no source has answered yet,
 *    and the numbers render as em-dashes — the contract `usePulseData` states
 *    at its return (*"so PulseCanvas can render em-dashes for 'no data' rather
 *    than a fake zero"*). An empty bar row is a real quiet minute; a dash is
 *    "we do not know".
 */

import { useEffect, useRef, useState } from "react";
import { useShellPulse } from "./PulseData";

/* THE COLUMN COUNT IS THE FIXED SIDE OF THIS, NOT THE TIME SPAN — and that is
   a geometry constraint, not a preference. The strip is one flex row whose bars
   are `flex:1 1 0` with `min-width:1px` and a 1px gap (`shell.css`), so the
   count decides the bar width: at ~236px, sixty bars are ~2.9px each and one
   hundred and twenty would be under the 1px floor, i.e. the row would overflow
   its own box. So when the owner asked for a 500ms step (2026-09-19) the choice
   was between halving the bar width and halving the span, and he took the span:
   sixty columns, thirty seconds.

   WHAT THIS REPLACES: one column per second across a full minute, which came
   from *"the agent activity monitor needs to jump one line to the left per
   second. like nvtop or btop"* — the STEPPING is what that ruling was about,
   and it survives; only its rate moved. Before that it was 24 buckets of 2.5s,
   which could not step once a second whatever drove it.

   NOTE THE NUMBERS ABOVE THE STRIP STILL SPAN A MINUTE. `activity.calls` comes
   from the hook's own `CALL_WINDOW_MS = 60_000` and is untouched by this; the
   strip is the only thing that now shows thirty seconds. The `aria-label` names
   the numbers, and the bars are `aria-hidden`, so the two spans do not collide
   in what a screen reader is told. */
export const BUCKET_MS = 150;
const BUCKETS = 60; // x BUCKET_MS = the 9s the strip spans, end to end
/* 2026-09-23 — THE STRIP GRAPHS A RATE, NOT A LEVEL. It sampled `activity.live`,
   the connected-agent count: a level that sits still for minutes, so its honest
   graph is a flat line and no drawing trick makes a flat line travel. An
   every-second-column mask was tried first and failed for a reason of its own:
   a period-2 pattern stepped by one column is shifted by half its period, which
   reads as left and right equally (wagon-wheel), so a full strip appeared to
   jump rightward. btop, nvtop and Activity Monitor all graph RATES; so does this.

   THE RATE is tool calls per second, counted on ARRIVAL in this browser (the
   entry's own `ts` is the server's clock, and a remote client's clock is not),
   smoothed with an exponential average of time constant `RATE_TAU_MS` so a
   single call is a visible hump that decays over ~2s instead of a 1-column
   spike. `RATE_CEILING` calls/s is a full column; one lone call peaks near 3 of
   5 squares. Below `RATE_FLOOR` the column is empty, which is what ends the
   hump's tail rather than leaving a one-square smear. */
const RATE_TAU_MS = 1000;
const RATE_CEILING = 2;
const RATE_FLOOR = 0.1;
const ALPHA = 1 - Math.exp(-BUCKET_MS / RATE_TAU_MS);
/* THE LEVEL UNDER THE SPIKES — owner, 2026-09-23: *"the numbers say: 4 agents
   are working, and the bar says: nothing happens."* The call feed then only saw
   okuro MCP calls (an agent's Bash/Read/Edit never reached it; the server's
   live tail in `okuro.trace.live` fixed that the same day), so a rate alone
   read empty while agents plainly worked. The level stays: an agent thinking
   between calls is working too. Each column therefore also
   records the live-agent count at its tick, one square per agent up to 5, in
   half ink; the call rate is drawn over it in full ink. The strip can no longer
   contradict the `A` number, and calls still travel through it. A scrolling
   gridline was tried and dropped: with spikes moving it was only noise. */
const AGENT_CEILING = 5;

export function ActivityMeter() {
  const { activity, callSeq } = useShellPulse();

  /* ARRIVALS ARE A COUNTER DIFF. `callSeq` counts every tool call the pulse
     counts — since 2026-09-23 that is the server's live tail of every agent
     CLI's own log, not only okuro's MCP calls. `activityStream` is the capped
     preview list and does not carry the tail's events, so it is not diffed. */
  const pendingRef = useRef(0);
  const seenSeqRef = useRef<number | null>(null);
  useEffect(() => {
    if (seenSeqRef.current !== null) pendingRef.current += Math.max(0, callSeq - seenSeqRef.current);
    seenSeqRef.current = callSeq;
  }, [callSeq]);

  /* THE STRIP IS STILL A RING, AND THAT IS WHY IT ONLY MOVES: each tick writes
     one column and drops the oldest, and a written column is never touched
     again (the owner's *"the idea is only move"*, 2026-09-19). */
  const [ring, setRing] = useState(() => ({
    samples: new Array<number>(BUCKETS).fill(0),
    levels: new Array<number>(BUCKETS).fill(0),
  }));
  const liveRef = useRef(0);
  liveRef.current = activity?.live ?? 0;
  const rateRef = useRef(0);

  useEffect(() => {
    const id = window.setInterval(() => {
      const arrived = pendingRef.current;
      pendingRef.current = 0;
      rateRef.current += ALPHA * (arrived / (BUCKET_MS / 1000) - rateRef.current);
      const r = rateRef.current;
      setRing((prev) => ({
        samples: [...prev.samples.slice(1), r < RATE_FLOOR ? 0 : Math.min(1, r / RATE_CEILING)],
        levels: [...prev.levels.slice(1), Math.min(1, liveRef.current / AGENT_CEILING)],
      }));
    }, BUCKET_MS);
    return () => window.clearInterval(id);
  }, []);

  const bars = ring.samples;
  const levels = ring.levels;

  const calls = activity ? String(activity.calls) : "—";
  const agents = activity ? String(activity.live) : "—";

  return (
    <div
      className="sb-meter"
      /* ONE LABEL FOR THE WHOLE THING. The bars are the same reading drawn
         twice, so they stay `aria-hidden` and the text carries the meaning —
         the prototype's own `aria-hidden` on its `<i>`, kept. */
      aria-label={`${calls} tool calls and ${agents} live agents in the last minute`}
    >
      <span className="sb-meter-n">
        {calls}
        <i>C</i>
        <em>·</em>
        {agents}
        <i>A</i>
      </span>
      <span className="sb-meter-bars" aria-hidden="true">
        {bars.map((v, i) => (
          <b key={i} style={{ ["--v" as string]: v, ["--l" as string]: levels[i] }} />
        ))}
      </span>
    </div>
  );
}
