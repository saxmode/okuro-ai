// SPDX-License-Identifier: Apache-2.0
/**
 * THE TOUR IN THE CHAT PANEL — the step's words as a caption (subtitles sit
 * low, right above the composer; okuro itself is in the stage at the top),
 * where the tour is, and its controls: pause / resume (Space), next (→),
 * stop (Esc). A CHOICE step adds its two buttons and the visible three-second
 * countdown on the default (Overview). The player is shell/tour/player.ts.
 *
 * okuro never points at these controls (data-okuro-skip): they exist only
 * while a tour plays.
 *
 * TWO PLACES, ONE CARD. In the chat panel (`place="panel"`, ChatPanel.tsx)
 * once the tour has flown okuro into the chat; BESIDE okuro's home in the
 * side panel (`place="side"`, TourHost.tsx) while it plays there (owner
 * feedback 2026-11-17: the tour starts in the side panel, the intro and the
 * choice included). The side card hangs off the sidebar at the height of
 * okuro's blob and follows it (`sideSpot`); the phone docks it above the
 * bottom bar.
 */
import { useEffect, useRef, type CSSProperties } from "react";
import { Pause, Play, SkipForward, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { CHOICE_SECONDS, CHOICES, tour, useTour } from "../tour/player";

/** Gap between the sidebar and the side card, and the window's edge margin (px). */
const GAP = 16;
const EDGE = 8;

interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/**
 * Where the side card sits: right of the sidebar, centred on okuro's blob,
 * inside the window. Null when there is no sidebar (the phone): the card
 * docks above the bottom bar (tour.css).
 */
export function sideSpot(
  sidebar: Box | null,
  blob: Box | null,
  card: { w: number; h: number },
  win: { w: number; h: number },
): { x: number; y: number } | null {
  if (!sidebar || sidebar.right <= sidebar.left) return null;
  const x = Math.min(sidebar.right + GAP, Math.max(EDGE, win.w - card.w - EDGE));
  const cy = blob ? (blob.top + blob.bottom) / 2 : win.h / 2;
  const y = Math.min(Math.max(EDGE, cy - card.h / 2), Math.max(EDGE, win.h - card.h - EDGE));
  return { x: Math.round(x), y: Math.round(y) };
}

const rectOf = (selector: string): Box | null => {
  const r = document.querySelector(selector)?.getBoundingClientRect();
  return r && (r.width || r.height) ? r : null;
};

export function TourCard({ place = "panel" }: { place?: "panel" | "side" }) {
  const v = useTour();
  const ref = useRef<HTMLElement>(null);
  const shown = v.phase === "starting" || v.phase === "playing";
  const side = place === "side" && shown;
  // THE SIDE CARD FOLLOWS OKURO'S HOME: the sidebar's drawers move the blob,
  // the window resizes — re-read every 200 ms, like the co-presence layer.
  useEffect(() => {
    const el = ref.current;
    if (!side || !el) return undefined;
    const put = () => {
      const at = sideSpot(
        rectOf(".sidebar"),
        rectOf(".sb-blob"),
        { w: el.offsetWidth, h: el.offsetHeight },
        { w: window.innerWidth, h: window.innerHeight },
      );
      if (at) {
        el.removeAttribute("data-dock");
        el.style.transform = `translate(${at.x}px, ${at.y}px)`;
      } else {
        el.setAttribute("data-dock", "");
        el.style.transform = "";
      }
    };
    put();
    const t = window.setInterval(put, 200);
    window.addEventListener("resize", put);
    return () => {
      window.clearInterval(t);
      window.removeEventListener("resize", put);
    };
  }, [side]);
  if (!shown) return null;
  const step = v.step;
  const pct = v.count ? Math.round(((v.index + (step ? 1 : 0)) / v.count) * 100) : 0;
  return (
    <section
      ref={ref}
      className="tour-card"
      aria-label={`okuro's tour${v.title ? ` — ${v.title}` : ""}`}
      data-testid="tour-card"
      data-place={place}
      data-paused={v.paused ? "" : undefined}
      data-okuro-skip
    >
      <div className="tour-card-top">
        <span className="tour-card-title">{v.title}</span>
        {v.count && !v.closing ? (
          <span className="tour-card-count" data-testid="tour-card-count">
            {Math.min(v.index + 1, v.count)} / {v.count}
          </span>
        ) : null}
        <div className="tour-card-controls">
          <Button
            size="icon-xs"
            variant="ghost"
            aria-label={v.paused ? "Resume the tour" : "Pause the tour"}
            title={v.paused ? "Resume — Space" : "Pause — Space"}
            disabled={v.phase !== "playing"}
            data-testid="tour-pause"
            onClick={() => tour.togglePause()}
          >
            {v.paused ? <Play aria-hidden /> : <Pause aria-hidden />}
          </Button>
          <Button
            size="icon-xs"
            variant="ghost"
            aria-label="Next step"
            title="Next — →"
            disabled={v.phase !== "playing"}
            data-testid="tour-next"
            onClick={() => tour.next()}
          >
            <SkipForward aria-hidden />
          </Button>
          <Button
            size="icon-xs"
            variant="ghost"
            aria-label="Stop the tour"
            title="Stop — Esc"
            data-testid="tour-stop"
            onClick={() => tour.stop()}
          >
            <X aria-hidden />
          </Button>
        </div>
      </div>
      <p className="tour-card-caption" aria-live="polite" data-voice={v.voice ?? undefined} data-testid="tour-caption">
        {step?.text ?? "…"}
      </p>
      {v.choosing ? (
        <>
          <div className="tour-card-choice" role="group" aria-label="All details or the overview?">
            <Button size="sm" variant="outline" data-testid="tour-choice-full" onClick={() => tour.choose(CHOICES.details)}>
              All details
            </Button>
            <Button size="sm" data-testid="tour-choice-overview" onClick={() => tour.choose(CHOICES.overview)}>
              Overview
              {v.countdown !== null ? (
                <span className="tour-countdown" data-testid="tour-countdown">
                  {" "}· {v.countdown}
                </span>
              ) : null}
            </Button>
          </div>
          {v.countdown !== null ? (
            <div
              className="tour-card-clock"
              aria-hidden
              style={{ ["--tour-clock" as string]: `${CHOICE_SECONDS}s` } as CSSProperties}
            >
              {/* one bar per countdown: it starts when the count does */}
              <span key={`${v.index}`} />
            </div>
          ) : null}
        </>
      ) : v.closing ? null : (
        <div className="tour-card-progress" aria-hidden>
          <span style={{ width: `${pct}%` }} />
        </div>
      )}
    </section>
  );
}
