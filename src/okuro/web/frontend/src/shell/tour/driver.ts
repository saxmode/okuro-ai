// SPDX-License-Identifier: Apache-2.0
/**
 * THE TOUR'S HANDS IN THE APP — the real driver behind the player
 * (shell/tour/player.ts). It moves okuro the way the chat companion does,
 * through the SAME entry point the MCP events reach: `copresence.handle` with
 * a `ui_point` / `ui_walk` event — REACH (open the page, reveal, scroll), the
 * curved flights and the landing are copresence.ts / CopresenceLayer's, never
 * a fork. Scripted: no model, no tokens.
 *
 *   speak / choice   okuro stays home (the side panel, or the chat's stage)
 *   home             okuro is home in the side panel (the player moved it there)
 *   point            the step's page (route), then okuro shows the target
 *   walk             the step's page, then okuro walks its parts (ui_walk)
 *   open_page        the step's page; okuro shows the target when there is one
 *                    (a `page:` target lands on the page's title)
 *   open_panel       okuro shows the target when there is one (the player has
 *                    sent it into the chat: `toChat`)
 * A CUE (`cue`) moves okuro the same way, without a route of its own: a walk
 * cue naming a page opens it first. Whatever okuro was still doing for the
 * last cue or step is dropped (copresence.recall) before it goes.
 *
 * WHERE OKURO LIVES DURING THE TOUR (owner feedback 2026-11-17): HOME IN THE
 * SIDE PANEL first — co-presence's `side` home, so okuro flies out from the
 * sidebar's blob and back to it while the chat panel stays as it was. `toChat`
 * opens the panel and, once its stage shows, moves okuro's home there (as v1
 * did at the start). `home` moves it back.
 *
 * THE STAGE FOR THE TOUR: `tourCopresence` below, one isolated piece.
 *
 * AUDIO: one <audio> element for the whole tour (a later play() is allowed
 * once the user clicked "Show okuro"). A missing file (404), a decode error or
 * a refused play() is a FAIL — the player then times the caption. Its first
 * `playing` is the START of the narration clock (the cues), with the clip's
 * length from its metadata. The BED is shell/tour/bed.ts (Web Audio).
 */
import { copresence, targetElement, type CoEvent } from "../chat/copresence";
import { manualRoute } from "../chat/manual";
import { loadCopresence } from "../chat/panel-state";
import { startBed } from "./bed";
import type { TourAudio, TourDriver } from "./player";
import type { PlayStep, TourCue } from "./script";

/** A walk waits this long after opening a page, so it walks the new page's parts. */
export const WALK_SETTLE_MS = 900;
/** The panel gets this long to open and show okuro's stage. */
export const PANEL_WAIT_MS = 3000;
/** A control in the corner gets this long to show once the tour opened the corner. */
export const CORNER_WAIT_MS = 1000;
/** Targets that live in the bottom-right corner panel (its fold hides them). */
export const CORNER_PREFIX = "ui:corner.";
const POLL_MS = 50;

const stageShown = () => !!document.querySelector("[data-okuro-stage]");

/**
 * "OKURO ON THE PAGE" FOR THE TOUR'S OWN RUN — owner-confirmed 2026-11-17
 * (it was the recommended default; kept as one isolated piece). The switch is off by default,
 * and while it is off okuro never leaves the panel — a tour could not show
 * anything. So the tour switches co-presence on when it starts and puts the
 * viewer's own setting back when it ends or is closed (the panel shows the
 * stage while a tour plays either way, ChatPanel.tsx). The viewer's stored
 * switch (panel-state.ts) is never written. To drop the rule: make `take` a
 * no-op — nothing else depends on it.
 */
export const tourCopresence = {
  take(): void {
    copresence.setEnabled(true);
  },
  giveBack(): void {
    copresence.setEnabled(loadCopresence());
  },
};

/** The bottom-right corner panel, as the frame holds it (Frame.tsx `cornerOpen`). */
export interface TourCorner {
  isOpen(): boolean;
  setOpen(open: boolean): void;
}

/**
 * THE CORNER FOR THE TOUR'S OWN RUN — the same pattern as `tourCopresence`
 * (coordinator 2026-11-17). Controls in the corner panel (`ui:corner.*`: search,
 * a new task, health, the tour) sit in its fold, hidden while the user keeps the
 * corner collapsed, so okuro could not show them. Before a step or cue aims at
 * one, the tour opens the corner if it is collapsed; when the tour ends or is
 * closed it puts the corner back the way the user had it. Opening the chat
 * panel (`toChat`) reveals the corner through the same hand, because a
 * collapsed corner hides the panel too. The tour remembers only what IT changed:
 * a corner the user had open is never touched.
 */
export function tourCorner(corner: TourCorner | undefined) {
  /** The user's state before the tour opened the corner; null = untouched. */
  let was: boolean | null = null;
  return {
    /** Open it for the tour; true when it was collapsed (its controls are still folding in). */
    take(): boolean {
      if (!corner || corner.isOpen()) return false;
      if (was === null) was = false;
      corner.setOpen(true);
      return true;
    },
    giveBack(): void {
      if (corner && was !== null) corner.setOpen(was);
      was = null;
    },
  };
}

export function browserDriver(opts: { openPanel(): void; corner?: TourCorner }): TourDriver {
  const corner = tourCorner(opts.corner);
  let settle: ReturnType<typeof setTimeout> | null = null;
  /** `toChat` waiting for the panel's stage (cancelled by `home` and `end`). */
  let toChatWait: ReturnType<typeof setTimeout> | null = null;
  let el: HTMLAudioElement | null = null;
  let playing = 0;

  const send = (event: CoEvent) => {
    copresence.arm();
    copresence.handle(event);
  };
  const show = (target: string | null) => {
    if (!target) return;
    // A corner control: open the corner first and let the control fold in.
    if (target.startsWith(CORNER_PREFIX) && corner.take()) {
      const t0 = Date.now();
      const tick = () => {
        settle = null;
        if (targetElement(target) || Date.now() - t0 >= CORNER_WAIT_MS) send({ type: "ui_point", target });
        else settle = setTimeout(tick, POLL_MS);
      };
      settle = setTimeout(tick, POLL_MS);
      return;
    }
    send({ type: "ui_point", target });
  };
  /** Walk the page — after opening `route` and letting it render, when okuro moved. */
  const walk = (route: string | null) => {
    const before = location.pathname + location.search;
    const moved = !!route && route !== before && copresence.navigate(route);
    // The page okuro just opened must have rendered its parts first.
    if (moved) settle = setTimeout(() => send({ type: "ui_walk" }), WALK_SETTLE_MS);
    else send({ type: "ui_walk" });
  };
  const stopWaiting = () => {
    if (toChatWait) clearTimeout(toChatWait);
    toChatWait = null;
  };
  const stopSettle = () => {
    if (settle) clearTimeout(settle);
    settle = null;
  };

  return {
    begin() {
      tourCopresence.take();
      copresence.arm();
    },
    end() {
      stopSettle();
      stopWaiting();
      if (el) {
        el.pause();
        el.removeAttribute("src");
      }
      copresence.recall();
      copresence.setSide(false);
      tourCopresence.giveBack();
      corner.giveBack();
    },
    home() {
      // HOME IS THE SIDE PANEL: never opens the chat; okuro flies out from
      // the sidebar's blob and back to it, the panel open or not.
      stopWaiting();
      copresence.setSide(true);
      return Promise.resolve(true);
    },
    toChat() {
      stopWaiting();
      const opened = !copresence.get().open;
      corner.take(); // a collapsed corner hides the chat panel too
      opts.openPanel();
      // okuro's home stays the side panel until the chat's stage is THERE,
      // then it flies in — never into a panel still sliding in.
      const t0 = Date.now();
      const tick = () => {
        toChatWait = null;
        const s = copresence.get();
        if (s.enabled && s.open && stageShown()) {
          copresence.setSide(false);
          // Opening the panel puts the caret in its composer (ChatPanel's
          // open focus) — and keys typed into a field are never the tour's
          // (TourHost). The tour opened it, not the user: give the keys back
          // to the tour (Space, →, Esc); a click into the composer still types.
          const a = document.activeElement;
          if (opened && a instanceof HTMLElement && a.closest('[data-testid="chat-panel"]')) a.blur();
        } else if (Date.now() - t0 <= PANEL_WAIT_MS) toChatWait = setTimeout(tick, POLL_MS);
        // A panel that never showed: okuro stays home in the side panel.
      };
      tick();
    },
    act(step: PlayStep) {
      if (step.action === "walk") {
        walk(step.route);
        return;
      }
      const before = location.pathname + location.search;
      if (step.route && step.route !== before) copresence.navigate(step.route);
      switch (step.action) {
        case "point":
        case "open_page":
        case "open_panel":
          show(step.target);
          break;
        default:
          break; // speak, choice, home: okuro stays home
      }
    },
    cue(cue: TourCue) {
      // A cue never waits: what the last one queued (a walk's parts, a show
      // waiting for its click) is dropped and okuro goes straight on.
      stopSettle();
      copresence.recall();
      if (cue.action === "walk") walk(cue.target ? manualRoute(cue.target) : null);
      else show(cue.target);
    },
    recall() {
      stopSettle();
      copresence.recall();
    },
    bed(url, loop) {
      return startBed(url, { loop });
    },
    play(url, on): TourAudio | null {
      if (typeof Audio === "undefined") return null;
      el ??= new Audio();
      const a = el;
      const mine = ++playing;
      let done = false;
      let started = false;
      const finish = (ok: boolean) => {
        if (done || mine !== playing) return;
        done = true;
        a.removeEventListener("ended", ended);
        a.removeEventListener("error", failed);
        a.removeEventListener("playing", began);
        if (ok) on.end();
        else on.fail();
      };
      const ended = () => finish(true);
      const failed = () => finish(false);
      // The narration clock starts when the words do — once (a resume plays again).
      const began = () => {
        if (started || done || mine !== playing) return;
        started = true;
        const d = a.duration;
        on.start(Number.isFinite(d) && d > 0 ? Math.round(d * 1000) : null);
      };
      a.addEventListener("ended", ended);
      a.addEventListener("error", failed);
      a.addEventListener("playing", began);
      a.src = url;
      try {
        const p = a.play();
        if (p && typeof p.catch === "function") p.catch(failed);
      } catch {
        failed();
      }
      return {
        pause: () => a.pause(),
        resume: () => {
          try {
            const p = a.play();
            if (p && typeof p.catch === "function") p.catch(failed);
          } catch {
            failed();
          }
        },
        stop: () => {
          if (mine !== playing) return;
          done = true;
          a.removeEventListener("ended", ended);
          a.removeEventListener("error", failed);
          a.removeEventListener("playing", began);
          a.pause();
        },
      };
    },
  };
}
