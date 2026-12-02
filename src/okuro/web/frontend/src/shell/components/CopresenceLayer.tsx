// SPDX-License-Identifier: Apache-2.0
/**
 * THE CO-PRESENCE LAYER — SPIKE. okuro's ONE blob, over everything, flown
 * between its home in the chat (the panel's `[data-okuro-stage]`), the page,
 * and the sidebar it came from. shell/chat/copresence.ts says WHERE; this file
 * says HOW it gets there.
 *
 * MOTION (owner 2026-11-05: "more natural, curved instead of straight").
 * Every trip is a quadratic Bézier bowed upward, sampled into Web Animations
 * keyframes on an ease-in-out clock, with a small lift (scale) mid-flight —
 * anticipation and arc, the two animation principles straight lines lack.
 * A trip that is interrupted continues from where the blob IS (commitStyles),
 * never from where it was going.
 *
 * THE PAGE FOLLOWS OKURO. Before landing on a target that is not fully in
 * view, the target is scrolled to the centre and the flight starts once the
 * scroll has settled (a long smooth scroll — a log 8,500 px down — takes
 * ~1.1 s, so the wait allows SCROLL_MAX_MS).
 *
 * LANDED. When the blob is beside its target the layer tells the store
 * (`copresence.landed(trip)`): the step's dwell counts from THEN, so every
 * part gets its full time beside okuro however long the trip took.
 *
 * SHOWING. On `show` the blob sits beside the control and pulses (CSS, inner
 * element) until the next pointerdown anywhere — then copresence.dismiss()
 * sends it home.
 *
 * WRITING sits inside the editor, beside the end of the text (the editor's
 * `spot`, re-read by the follow loop as the text grows). ASKING shows Allow /
 * Not now beside the tag; only those buttons take the pointer.
 *
 * A target is found with `locate` — the store has already revealed it or
 * opened its page before it set `at` (copresence.ts, REACH). A node on a
 * canvas is never scrolled: its canvas panned to it in REACH.
 *
 * WHERE OKURO LOOKS (owner pick 2026-11-07, option C "Scan" —
 * docs/research/okuro-reading-highlight-2026-11-07): when okuro LANDS beside
 * a section, one beam of its light sweeps across it, left to right, once;
 * then a faint wash stays while okuro is there and fades when it leaves. The
 * layer draws it — a fixed box (`.co-scan`) that follows the target's rect
 * every frame, clipped to what its scrollers show, with the target's corner
 * radius — and never writes a style on the page's own elements (rows, cards
 * and steps have their own ::before/::after and layouts); the target only
 * wears `data-okuro-here`. The beam is keyed by the trip that landed: a
 * follow step never sweeps again, the next visit does. Writing in an editor
 * is a wash only (no sweep while text streams); an ask is in the warning
 * colour; words pointed at in a note keep their own highlight, no box. Less
 * motion: the wash only. Less transparency: an opaque border, no wash.
 *
 * THE REAL BLOB, ONE ENGINE. `PulseEngine` drawn at BIG size and scaled with
 * the transform, so a trip never re-creates the engine. The sidebar's own
 * engine is destroyed while okuro is in the chat (Blob.tsx, useOkuroAway), so
 * two blobs never draw at once.
 *
 * HOME IN THE SIDE PANEL (`side`, a scripted tour's first stage — owner
 * feedback 2026-11-17): home is the sidebar's blob (the phone's: the bottom
 * bar's), the layer flies okuro from there and back while the chat panel stays
 * as it was, and the sidebar's own engine steps aside meanwhile. When the
 * tour moves okuro into the chat, home becomes the stage and it flies there.
 *
 * THE PHONE (`phone`, shell/chat/peek.ts). The chat is a full-screen sheet, so
 * while okuro is out it lowers to a peek: home is the peek's spot then, the
 * stage (where it rests) otherwise, and the door it leaves by and returns to
 * is the bottom bar's blob — the phone has no sidebar. Landing in the peek
 * tells the peek (`landed`), which raises the sheet unless the page was
 * touched. Above the sheet (z 9), so it is drawn over the chat it lives in.
 */
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { OkuroBlob } from "./OkuroBlob";
import { onCanvas } from "../chat/canvas";
import { aimAt, clipBand, copresence, locate, spotOf, type CoState } from "../chat/copresence";
import { GuideCard } from "./GuideCard";
import { phonePeek, usePhonePeek } from "../chat/peek";
import { quoteRect } from "../chat/quote";
import { tagSpot } from "../chat/tag-spot";

/** Canvas size; every other size is this one scaled. */
const BIG = 120;
const SMALL = 46;
const REDUCED = "(prefers-reduced-motion: reduce)";
const OPAQUE = "(prefers-reduced-transparency: reduce)";
const TAG: Record<CoState, string> = {
  idle: "okuro", listen: "okuro", answer: "okuro", work: "okuro", read: "reading", write: "writing", ask: "asking you", show: "here",
};

/** Centre + diameter. */
interface Pt {
  x: number;
  y: number;
  size: number;
}

const tf = (p: Pt) => `translate(${p.x - p.size / 2}px, ${p.y - p.size / 2}px) scale(${p.size / BIG})`;
const ease = (t: number) => (t < 0.5 ? 4 * t * t * t : 1 - (-2 * t + 2) ** 3 / 2);

function rectOf(selector: string): DOMRect | null {
  const el = document.querySelector(selector);
  if (!el) return null;
  const r = el.getBoundingClientRect();
  return r.width || r.height ? r : null;
}

/** Home: the stage in the chat; before it exists, the bottom right. */
function homePt(): Pt {
  const r = rectOf("[data-okuro-stage]");
  if (r) return { x: r.left + r.width / 2, y: r.top + r.height * 0.42, size: Math.min(BIG, r.height * 0.62) };
  return { x: window.innerWidth - 80, y: window.innerHeight - 120, size: SMALL };
}

function sidebarPt(): Pt | null {
  const r = rectOf(".sb-blob");
  if (!r) return null;
  return { x: r.left + r.width / 2, y: r.top + r.height / 2, size: Math.min(r.width, r.height) * 0.62 };
}

/** Home in the side panel for a tour (`side`): the sidebar's blob — the
 *  phone's door, the bottom bar's — else the chat's home. */
function sideHomePt(phone: boolean): Pt {
  return (phone ? barPt() : sidebarPt()) ?? homePt();
}

/** The vertical offset a box is translated by right now (a sheet mid-slide). */
function slideOf(el: Element | null): number {
  if (!el || typeof DOMMatrix !== "function") return 0;
  const t = getComputedStyle(el).transform;
  return t && t !== "none" ? new DOMMatrix(t).f : 0;
}

/**
 * HOME ON THE PHONE (shell/chat/peek.ts): the peek's spot while the sheet is
 * down, else the stage — where it RESTS, since the sheet is often still
 * rising (its resting top is 0), so the blob flies there with the sheet
 * instead of waiting for it.
 */
function phoneHomePt(lowered: boolean): Pt {
  const spot = lowered ? rectOf("[data-okuro-peek]") : null;
  if (spot) return { x: spot.left + spot.width / 2, y: spot.top + spot.height / 2, size: Math.min(spot.width, spot.height) * 0.9 };
  const stage = document.querySelector<HTMLElement>("[data-okuro-stage]");
  const r = stage?.getBoundingClientRect();
  if (stage && r && (r.width || r.height)) {
    const lift = stage.closest(".chat-panel")?.getBoundingClientRect().top ?? 0;
    return { x: r.left + r.width / 2, y: r.top - lift + r.height * 0.42, size: Math.min(BIG, r.height * 0.62) };
  }
  return homePt();
}

/** The phone has no sidebar: okuro's door is the blob in the bottom bar —
 *  where it RESTS (the bar may be sliding back in from under the peek). */
function barPt(): Pt | null {
  const el = document.querySelector(".ph-tabs .ph-blob .sb-blob");
  if (!el) return sidebarPt();
  const r = el.getBoundingClientRect();
  if (!(r.width || r.height)) return null;
  const y = r.top - slideOf(el.closest(".ph-foot"));
  return { x: r.left + r.width / 2, y: y + r.height / 2, size: Math.min(r.width, r.height) * 0.62 };
}

const clamp = (v: number, lo: number, hi: number) => Math.min(Math.max(v, lo), Math.max(lo, hi));

/** Where the blob sits at a target: beside a control, on the edge of a row,
 *  in an editor beside the end of the text being written. */
function targetPt(key: string, el: HTMLElement, state: CoState): Pt {
  const r = el.getBoundingClientRect();
  const size = state === "show" ? SMALL * 1.1 : SMALL;
  const spot = spotOf(el);
  if (spot) {
    // Inside the editor's visible part, so a long draft never sends it off screen.
    const top = Math.max(r.top, 0);
    const bottom = Math.min(r.bottom, window.innerHeight);
    const left = Math.max(r.left, 0);
    const right = Math.min(r.right, window.innerWidth);
    return {
      x: clamp(spot.right + size * 0.62, left + size / 2, right - size / 2),
      y: clamp(spot.top + spot.height / 2, top + size / 2, bottom - size / 2),
      size,
    };
  }
  if (key.startsWith("ui:")) {
    const right = r.right + size * 0.62;
    const x = right + size / 2 < window.innerWidth ? right : r.left - size * 0.62;
    return { x, y: r.top + r.height / 2, size };
  }
  // A ROW: beside it, never on it — on the row the blob covered its mark pill
  // and age (measured 2026-11-05). Right of the row while that stays on the
  // page (left of the panel), else left of it, else just inside its start.
  const pageRight = window.innerWidth - (parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--sh-right-edge")) || 0);
  const gap = size * 0.55;
  const x = r.right + gap + size / 2 <= pageRight ? r.right + gap
    : r.left - gap - size / 2 >= 0 ? r.left - gap
    : r.left + size / 2;
  return { x, y: r.top + r.height / 2, size };
}

/** Fully in view — or, for a tall editor, enough of it to write beside: 64 px inside the window's
 *  top and bottom AND inside every box that clips it (`clipBand`) — a row under its list's clip edge
 *  is not in view, however much of the window is left. */
function inView(el: HTMLElement): boolean {
  const r = el.getBoundingClientRect();
  const band = clipBand(el);
  const top = Math.max(64, band.top);
  const bottom = Math.min(window.innerHeight - 64, band.bottom);
  if (spotOf(el)) return r.bottom > top && r.top < bottom;
  return r.top >= top && r.bottom <= bottom;
}

/** Wait until a smooth scroll (or the panel's slide) has settled: the same
 *  rect for `frames` frames and, with `onScreen`, fully inside the window. */
function settle(el: HTMLElement, frames = 4, onScreen = false, maxMs = 900): Promise<void> {
  return new Promise((resolve) => {
    let last = "";
    let same = 0;
    const t0 = performance.now();
    const tick = () => {
      const r = el.getBoundingClientRect();
      const k = `${Math.round(r.top)}:${Math.round(r.left)}`;
      same = k === last ? same + 1 : 0;
      last = k;
      const placed = !onScreen || (r.right <= window.innerWidth + 0.5 && r.left >= 0);
      if ((placed && same >= frames) || performance.now() - t0 > maxMs) resolve();
      else requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  });
}

/** A smooth scroll to a far target is waited for this long at most. */
const SCROLL_MAX_MS = 1800;

/**
 * The part of [top, bottom] where `el` itself is ON TOP at column `x`: a
 * sticky header over a row's top, a footer over its bottom (measured
 * 2026-11-07: the task page's pipeline header covered a card's top 27 px and
 * the wash drew over it — a ring painted on the element was covered for
 * free; a box above the page is not). Hit-testing skips okuro's own layers
 * (pointer-events: none). The covered bands are taken to be one at each end:
 * a few probes find each edge. Null: covered wherever probed.
 */
function uncovered(el: HTMLElement, x: number, top: number, bottom: number): [number, number] | null {
  if (typeof document.elementFromPoint !== "function" || bottom - top < 4) return [top, bottom];
  const mine = (y: number) => {
    const hit = document.elementFromPoint(x, y);
    return !hit || el.contains(hit) || hit.contains(el);
  };
  let t = top + 1;
  let b = bottom - 1;
  if (!mine(t)) {
    let hi = b;
    if (!mine(hi)) {
      hi = (t + b) / 2;
      if (!mine(hi)) return null;
    }
    let lo = t;
    while (hi - lo > 1) {
      const m = (lo + hi) / 2;
      if (mine(m)) hi = m;
      else lo = m;
    }
    t = hi;
  }
  if (!mine(b)) {
    let lo = t;
    let hi = b;
    while (hi - lo > 1) {
      const m = (lo + hi) / 2;
      if (mine(m)) lo = m;
      else hi = m;
    }
    b = lo;
  }
  return [Math.floor(t), Math.ceil(b) + 1];
}

/** The ancestors that clip `el` (overflow other than visible). Read once a
 *  target; a frame then reads their rects only. */
function clippersOf(el: HTMLElement): HTMLElement[] {
  const out: HTMLElement[] = [];
  for (let p = el.parentElement; p && p !== document.body; p = p.parentElement) {
    const o = getComputedStyle(p);
    if (o.overflowX !== "visible" || o.overflowY !== "visible") out.push(p);
  }
  return out;
}

/** The part of `el` its scrollers and the window show: a row half under a
 *  log's edge is washed where it is seen, never over what covers the rest. */
function shownRect(el: HTMLElement, clippers: readonly HTMLElement[]): { left: number; top: number; right: number; bottom: number } {
  const r = el.getBoundingClientRect();
  let left = Math.max(r.left, 0);
  let top = Math.max(r.top, 0);
  let right = Math.min(r.right, window.innerWidth);
  let bottom = Math.min(r.bottom, window.innerHeight);
  for (const p of clippers) {
    const c = p.getBoundingClientRect();
    left = Math.max(left, c.left);
    top = Math.max(top, c.top);
    right = Math.min(right, c.right);
    bottom = Math.min(bottom, c.bottom);
  }
  return { left, top, right, bottom };
}

export function CopresenceLayer({ phone = false }: { phone?: boolean } = {}) {
  const s = useSyncExternalStore(copresence.subscribe, copresence.get);
  // okuro is the layer's while it lives in the chat — or home in the side
  // panel for a tour (`side`, which wins over the chat for where home is).
  const inChat = s.enabled && (s.open || s.side);
  const side = s.side;
  const liveRef = useRef(inChat);
  useEffect(() => {
    liveRef.current = inChat;
  }, [inChat]);
  // THE PHONE (shell/chat/peek.ts): home is the peek while the sheet is down;
  // a sheet the user raised mid-trip covers the page, so okuro comes home to
  // the stage until the trip is over (`held`). The desktop never reads either.
  const peek = usePhonePeek();
  const lowered = phone && peek.lowered;
  const at = phone && peek.held ? null : s.at;
  // A change of home re-runs the trip effect: into the peek, then up with the sheet.
  const homeKey = side ? "side" : !phone ? "" : at !== null ? "out" : lowered ? "peek" : "stage";
  const home = (): Pt => (side ? sideHomePt(phone) : phone ? phoneHomePt(lowered) : homePt());
  const [animate] = useState(() => typeof window.matchMedia !== "function" || !window.matchMedia(REDUCED).matches);
  const [opaque] = useState(() => typeof window.matchMedia === "function" && window.matchMedia(OPAQUE).matches);
  const [mounted, setMounted] = useState(false);
  // WHICH trip has landed, not whether one has: the render that carries a new
  // trip must not show the tag (or an ask's buttons) of the last one for a
  // frame — measured live, the tag read "reading" at the old spot first.
  const [landedTrip, setLandedTrip] = useState(-1);
  const landed = landedTrip === s.trip;
  const elRef = useRef<HTMLDivElement>(null);
  const tagRef = useRef<HTMLDivElement>(null);
  const cur = useRef<Pt | null>(null);
  const anim = useRef<Animation | null>(null);
  const flying = useRef(false);
  /** A trip (wait for scroll/slide + flight) is under way — the follow loop stands down. */
  const tripping = useRef(false);
  const token = useRef(0);
  const hereEl = useRef<HTMLElement | null>(null);
  const scanRef = useRef<HTMLDivElement>(null);

  /** Fly (curved) or step (short, straight) to `to`. Resolves when there. */
  const fly = (to: Pt, curved = true): Promise<void> => {
    const el = elRef.current;
    if (!el) return Promise.resolve();
    if (anim.current) {
      anim.current.commitStyles();
      anim.current.cancel();
      const m = new DOMMatrix(getComputedStyle(el).transform);
      const size = BIG * m.a;
      cur.current = { x: m.e + size / 2, y: m.f + size / 2, size };
    }
    const from = cur.current ?? to;
    cur.current = to;
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const dist = Math.hypot(dx, dy);
    if (!animate || (dist < 1 && Math.abs(to.size - from.size) < 1)) {
      el.style.transform = tf(to);
      return Promise.resolve();
    }
    const duration = curved ? Math.min(1250, 480 + dist * 0.5) : 180;
    // Bow the path UPWARD: the normal of the chord that points to smaller y.
    let nx = -dy / (dist || 1);
    let ny = dx / (dist || 1);
    if (ny > 0) {
      nx = -nx;
      ny = -ny;
    }
    const bow = curved ? Math.min(200, dist * 0.32) : 0;
    const c = { x: (from.x + to.x) / 2 + nx * bow, y: (from.y + to.y) / 2 + ny * bow };
    const frames: Keyframe[] = [];
    const N = curved ? 28 : 2;
    for (let i = 0; i <= N; i++) {
      const t = curved ? ease(i / N) : i / N;
      const u = 1 - t;
      const lift = curved ? 1 + 0.14 * Math.sin(Math.PI * t) : 1;
      frames.push({
        transform: tf({
          x: u * u * from.x + 2 * u * t * c.x + t * t * to.x,
          y: u * u * from.y + 2 * u * t * c.y + t * t * to.y,
          size: (from.size + (to.size - from.size) * t) * lift,
        }),
      });
    }
    flying.current = true;
    const a = el.animate(frames, { duration, easing: "linear", fill: "forwards" });
    anim.current = a;
    return new Promise((resolve) => {
      a.onfinish = () => {
        if (anim.current === a) {
          el.style.transform = tf(to);
          a.cancel();
          anim.current = null;
          flying.current = false;
        }
        resolve();
      };
      a.oncancel = () => resolve();
    });
  };

  const markHere = (el: HTMLElement | null) => {
    if (hereEl.current && hereEl.current !== el) hereEl.current.removeAttribute("data-okuro-here");
    hereEl.current = el;
    el?.setAttribute("data-okuro-here", "");
  };

  // ENTER AND LEAVE THE CHAT: from the sidebar's blob into the stage, and back.
  useEffect(() => {
    if (inChat) {
      // Mounting follows the store, but unmounting must wait for the flight
      // home to the sidebar — so `mounted` is state, set from this effect.
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setMounted(true);
      return undefined;
    }
    if (!mounted) return undefined;
    markHere(null);
    const door = () => (phone ? barPt() : sidebarPt());
    copresence.setReturning(true);
    setLandedTrip(-1);
    // The door can move while okuro flies to it (the sidebar's info line
    // grows in steps; measured: 21 and 63 px jumps at the hand-off), so the
    // flight re-aims: short straight steps until it is there (or 3 tries).
    const run = (async () => {
      const back = door();
      if (!back) return;
      await fly(back);
      for (let i = 0; i < 3; i++) {
        const now = door();
        const c = cur.current;
        if (!now || !c || (Math.hypot(now.x - c.x, now.y - c.y) <= 1.5 && Math.abs(now.size - c.size) <= 1)) break;
        await fly(now, false);
      }
    })();
    void run.then(() => {
      copresence.setReturning(false);
      // Back again meanwhile (a tour took okuro home to the side panel as the
      // chat closed): the layer stays — the trip effect flies it.
      if (liveRef.current) return;
      setMounted(false);
      cur.current = null;
    });
    return undefined;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [inChat]);

  // While it can fly, the store waits for its landings (copresence.ts, dwell).
  useEffect(() => (mounted && inChat ? copresence.attachLayer() : undefined), [mounted, inChat]);

  // EVERY TRIP: home, or out to a target (scrolling it into view first).
  useEffect(() => {
    if (!mounted || !inChat) return undefined;
    const my = ++token.current;
    const el = elRef.current;
    if (!el) return undefined;
    if (!cur.current) {
      const start = (phone ? barPt() : sidebarPt()) ?? home();
      cur.current = start;
      el.style.transform = tf(start);
    }
    const trip = s.trip;
    tripping.current = true;
    const go = async () => {
      // The store has already revealed or opened what it can (REACH). A guide
      // aims at the member of a group, or the control that confirms a pick.
      const target = at ? aimAt(at, s.state) : null;
      if (!target) {
        markHere(null);
        if (side) {
          // Home in the side panel: where the sidebar's blob sits.
          await fly(home());
        } else if (phone) {
          // Home's RESTING spot is known at once (phoneHomePt): no wait.
          await fly(home());
          // Landed in the peek: the sheet may rise now (peek.ts, `landed`).
          if (my === token.current && lowered) phonePeek.send({ type: "landed" });
        } else {
          // The panel may still be sliding in: aim where the stage ENDS UP.
          const stage = document.querySelector<HTMLElement>("[data-okuro-stage]");
          if (stage) await settle(stage, 6, true, 1400);
          if (my !== token.current) return;
          await fly(homePt());
        }
      } else {
        // A node on a canvas is never scrolled to: its canvas has panned to it
        // already (copresence.ts REACH), and a scroll would shift the canvas's
        // overflow-hidden box under its own viewport (shell/chat/canvas.ts).
        if (!inView(target) && !onCanvas(target)) {
          target.scrollIntoView({ block: "center", inline: "nearest", behavior: animate ? "smooth" : "auto" });
          await settle(target, 4, false, SCROLL_MAX_MS);
        } else {
          // A page okuro just opened is still sliding in (measured live: the
          // editor was at x < 0 when the blob set off) — aim where it ENDS UP.
          await settle(target, 4, true);
        }
        if (my !== token.current) return;
        markHere(target);
        await fly(targetPt(at!, target, s.state));
      }
      if (my === token.current) {
        tripping.current = false;
        setLandedTrip(trip);
        // Beside it now: the dwell starts (copresence.ts, STEP_MS).
        copresence.landed(trip);
      }
    };
    void go();
    return undefined;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, inChat, at, s.trip, homeKey]);

  // FOLLOW: the page scrolls, the panel slides, a row appears late — re-read
  // the spot every 200 ms and close small gaps with a short straight step.
  useEffect(() => {
    if (!mounted || !inChat) return undefined;
    const t = window.setInterval(() => {
      if (flying.current || tripping.current || !cur.current) return;
      const target = at ? aimAt(at, s.state) : null;
      const want = target ? targetPt(at!, target, s.state) : home();
      const c = cur.current;
      if (Math.hypot(want.x - c.x, want.y - c.y) > 1.5 || Math.abs(want.size - c.size) > 1) void fly(want, false);
      const tag = tagRef.current;
      if (tag) {
        // Pointing at words in an editor: the tag stays off the highlighted text.
        const row = target
          ? quoteRect(target) ?? (!spotOf(target) && !at!.startsWith("ui:") ? target.getBoundingClientRect() : null)
          : null;
        const p = tagSpot(want, { w: tag.offsetWidth, h: tag.offsetHeight }, row, window.innerWidth);
        tag.style.transform = `translate(${p.x}px, ${p.y}px) translateY(-50%)`;
      }
    }, 200);
    return () => window.clearInterval(t);
    // `fly` is a closure over refs only; re-arming the timer for it would be noise.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mounted, inChat, at, s.state, lowered, side]);

  // WHERE OKURO LOOKS: once landed, the scan box sits on the target's shown
  // rect every frame — a scroll, a re-render (found again by key) or a page
  // sliding in moves it; only the layer's own box is ever styled.
  const scanning = mounted && inChat && at !== null && landed && !s.quote;
  useEffect(() => {
    const box = scanRef.current;
    if (!scanning || !box) return undefined;
    let raf = 0;
    let last = "";
    let radiusOf: HTMLElement | null = null;
    let clippers: HTMLElement[] = [];
    let frames = 0;
    let span: [number, number] | null = null;
    const place = () => {
      const target = locate(at!, s.state) ?? hereEl.current;
      if (target && target !== hereEl.current && target.isConnected) markHere(target);
      if (target) {
        if (radiusOf !== target) {
          radiusOf = target;
          clippers = clippersOf(target);
          box.style.borderRadius = getComputedStyle(target).borderRadius || "0px";
        }
        const v = shownRect(target, clippers);
        const k = `${Math.round(v.left)}:${Math.round(v.top)}:${Math.round(v.right)}:${Math.round(v.bottom)}`;
        // What covers it is read again when it moves, and now and then (a
        // header that slides in over a row that did not move).
        if (k !== last || ++frames % 15 === 0) {
          const moved = k !== last;
          last = k;
          const was = span;
          span = v.right > v.left && v.bottom > v.top ? uncovered(target, (v.left + v.right) / 2, v.top, v.bottom) : null;
          if (moved || span?.[0] !== was?.[0] || span?.[1] !== was?.[1]) {
            const top = span?.[0] ?? v.top;
            const h = span ? Math.max(0, span[1] - span[0]) : 0;
            const w = Math.max(0, v.right - v.left);
            box.style.transform = `translate(${v.left}px, ${top}px)`;
            box.style.width = `${w}px`;
            box.style.height = `${h}px`;
            if (w && h) box.removeAttribute("data-unseen");
            else box.setAttribute("data-unseen", "");
          }
        }
      }
      raf = requestAnimationFrame(place);
    };
    place();
    return () => cancelAnimationFrame(raf);
  }, [scanning, at, s.state, landedTrip]);

  // SHOWING: the next click anywhere sends okuro home — unless a guide runs:
  // then a click is the user's answer (shell/chat/guide.ts).
  useEffect(() => {
    if (s.state !== "show" || !landed || s.guide) return undefined;
    const onDown = () => copresence.dismiss();
    document.addEventListener("pointerdown", onDown, { capture: true, once: true });
    return () => document.removeEventListener("pointerdown", onDown, { capture: true });
  }, [s.state, landed, s.guide]);

  useEffect(() => () => markHere(null), []);

  if (!mounted) return null;
  const out = at !== null;
  const frame = phone ? "phone" : undefined;
  // One sweep a visit: keyed by the trip that landed. Writing is a wash only.
  const sweep = scanning && animate && !opaque && s.state !== "write";
  return (
    <>
      <div
        ref={scanRef}
        className="co-scan"
        data-testid="co-scan"
        data-shown={scanning ? "" : undefined}
        data-tone={s.state === "ask" ? "warning" : undefined}
        data-opaque={opaque ? "" : undefined}
        data-frame={frame}
        data-guide={s.guide ? "" : undefined}
        aria-hidden
      >
        {sweep ? <span key={landedTrip} className="co-scan-beam" data-testid="co-scan-beam" /> : null}
      </div>
      <div
        ref={elRef}
        className="co-agent"
        data-testid="copresence"
        data-state={s.state}
        data-out={out ? "" : undefined}
        data-frame={frame}
        data-guide={s.guide ? "" : undefined}
        aria-hidden
      >
        <OkuroBlob state={s.state} animate={animate} size={BIG} />
      </div>
      <div ref={tagRef} className="co-tagbox" data-shown={out && landed && !s.guide ? "" : undefined} data-frame={frame}>
        {/* ASKING ON THE ITEM IS A WORD, NOT A BAR (element mode, owner 2026-11-27): the tag says
            "asking you"; the answers (Allow · Not now · Details · Change the arguments) are the
            chat Dock's line at the waiting call — one place to answer. */}
        <span className="co-tag" data-state={s.state} aria-hidden>
          {s.state === "show" && s.label ? s.label : TAG[s.state]}
        </span>
      </div>
      {s.guide ? <GuideCard phone={phone} blob={elRef} /> : null}
    </>
  );
}
