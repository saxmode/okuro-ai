// SPDX-License-Identifier: Apache-2.0
/**
 * THE TOUR'S HOST — the first open of a version, the splash, the keys (owner
 * spec 2026-11-17, memory cbcd9d30). Mounted once by `Frame` inside the chat
 * panel's provider, so it can open the panel; the player is shell/tour/player.ts.
 *
 * FIRST OPEN. Once onboarding is complete (never over the wizard, and the
 * shell paints optimistically while that is still loading — app.tsx
 * OnboardingGate), the host reads the server's tour state (the version last
 * offered, an older okuro that ran here — from the install's migration
 * ledger —, the edition) and the script, and decides (script.ts `opening`):
 *   fresh install  → "Welcome to okuro"            → the intro, ending in the choice
 *   upgrader       → "Here's what's new in <ver>"  → the whatsnew tour
 * It records the offer at once (POST /api/tour/seen), so no window offers
 * this version again — whether the user follows it, closes it or reloads.
 *
 * THE SPLASH. okuro's own blob (OkuroBlob — the PulseEngine the sidebar and
 * the stage draw; never a new character) in the middle; it grows in, then
 * "Show okuro" rises. That click starts the tour AT OKURO'S HOME, the blob in
 * the left side panel (owner feedback 2026-11-17): the chat panel is not
 * opened; the intro, the choice and the side panel's own steps play there,
 * their card (TourCard place="side") beside the blob. A later `open_panel`
 * step flies okuro into the chat panel's stage, where the card moves with it
 * (shell/tour/player.ts, driver.ts). "Not now" (or Esc) closes it; the corner
 * keeps a "Show okuro" entry (Corner.tsx).
 *
 * KEYS while a tour plays: Space pause / resume, → next, Esc stop — never
 * while the user is typing (an input, a textarea, an editable).
 */
import { useEffect, useRef } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { autoReload } from "@/lib/auto-reload";
import { useChatPanel } from "../chat/panel-context";
import { pageEdition } from "../ia";
import { tourApi } from "../tour/api";
import { browserDriver } from "../tour/driver";
import { tour, useTour } from "../tour/player";
import { editionOf, needsNewerPlayer, opening, TOUR_BASE } from "../tour/script";
import { OkuroBlob } from "./OkuroBlob";
import { TourCard } from "./TourCard";
import "../styles/tour.css";

/** The size the splash draws okuro at (px). */
export const SPLASH_BLOB = 200;

/** True when the key belongs to what the user is typing in. */
function typing(target: EventTarget | null): boolean {
  const el = target instanceof HTMLElement ? target : null;
  if (!el) return false;
  return el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || !!el.closest("[contenteditable=true]");
}

export function TourHost({
  revealCorner,
  corner,
}: {
  revealCorner?: () => void;
  /** The bottom-right corner panel (Frame's `cornerOpen`): the tour opens it
   *  for a `ui:corner.*` step or cue and gives it back (driver.ts tourCorner). */
  corner?: { open: boolean; setOpen(open: boolean): void };
}) {
  const chat = useChatPanel();
  const view = useTour();
  const chatRef = useRef(chat);
  const revealRef = useRef(revealCorner);
  const cornerRef = useRef(corner);
  useEffect(() => {
    chatRef.current = chat;
    revealRef.current = revealCorner;
    cornerRef.current = corner;
  });

  // The same query (and cache) as app.tsx's OnboardingGate.
  const onboarding = useQuery({
    queryKey: ["onboarding", "state"],
    queryFn: async () => api<{ completed?: boolean }>("/api/onboarding/state"),
    staleTime: 60_000,
    retry: 1,
  });
  const ready = onboarding.data?.completed === true;
  const state = useQuery({ queryKey: ["tour", "state"], queryFn: tourApi.state, enabled: ready, retry: false, staleTime: Infinity });
  const base = state.data?.base || TOUR_BASE;
  const script = useQuery({
    queryKey: ["tour", "script", base],
    queryFn: () => tourApi.script(base),
    enabled: state.isSuccess,
    retry: false,
    staleTime: Infinity,
  });

  // The player's hands: open the panel (revealing a collapsed corner first).
  // Only when it is closed: every open asks the composer to take focus
  // (ChatPanel's open nonce), and keys typed into it are not the tour's.
  useEffect(() => {
    tour.setDriver(
      browserDriver({
        openPanel: () => {
          revealRef.current?.();
          if (!chatRef.current?.open) chatRef.current?.setOpen(true);
        },
        corner: {
          // No corner handed over (a host without one): it counts as open, so it is never touched.
          isOpen: () => cornerRef.current?.open ?? true,
          setOpen: (open) => cornerRef.current?.setOpen(open),
        },
      }),
    );
    // A HARD CLOSE — the host going away, the page being left — stops the
    // tour at once: no goodbye line, the drone cut, not faded.
    const gone = () => tour.close();
    window.addEventListener("pagehide", gone);
    return () => {
      window.removeEventListener("pagehide", gone);
      tour.close();
      tour.setDriver(null);
    };
  }, []);

  // A SCRIPT NEWER THAN THIS BUNDLE'S PLAYER (script.ts TOUR_PLAYER): the
  // page is stale — the server took a merge this window never reloaded for.
  // It reloads (the app's one budget, lib/auto-reload.ts) and plays nothing
  // meanwhile: no splash, no corner entry, no offer recorded.
  const stale = script.isSuccess && needsNewerPlayer(script.data ?? null);
  useEffect(() => {
    if (stale) autoReload();
  }, [stale]);

  // The script and the edition (the server's answer; the page's meta before it).
  useEffect(() => {
    if (!script.isSuccess) return;
    tour.load({ script: stale ? null : script.data, edition: editionOf(state.data?.edition || pageEdition()), base });
  }, [script.isSuccess, script.data, state.data?.edition, base, stale]);

  // FIRST OPEN OF THIS VERSION: offer once, and record the offer server-side.
  const offered = useRef(false);
  useEffect(() => {
    if (offered.current || !script.isSuccess || !state.data || stale) return;
    offered.current = true;
    const o = opening(script.data, state.data.last_seen, state.data.previous_version ?? null);
    if (!o) return;
    tour.offer(o);
    void tourApi.seen(o.version).catch(() => undefined);
  }, [script.isSuccess, script.data, state.data, stale]);

  // KEYS while a tour plays (and Esc on the splash).
  const live = view.phase !== "idle";
  useEffect(() => {
    if (!live) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.metaKey || e.ctrlKey || e.altKey || typing(e.target)) return;
      const phase = tour.get().phase;
      if (e.key === "Escape") {
        e.preventDefault();
        tour.stop();
      } else if (phase === "playing" && (e.key === " " || e.code === "Space")) {
        e.preventDefault();
        tour.togglePause();
      } else if (phase === "playing" && e.key === "ArrowRight") {
        e.preventDefault();
        tour.next();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [live]);

  // THE TOUR AT OKURO'S HOME: its card beside the side panel's blob.
  if ((view.phase === "starting" || view.phase === "playing") && view.stage === "side") return <TourCard place="side" />;
  if (view.phase !== "splash" || !view.opening) return null;
  return <TourSplash kind={view.opening.kind} version={view.opening.version} />;
}

/** The full-screen welcome: okuro grows in, then "Show okuro". */
export function TourSplash({ kind, version }: { kind: "welcome" | "whatsnew"; version: string }) {
  const title = kind === "whatsnew" ? `Here's what's new in ${version}` : "Welcome to okuro";
  return (
    <div className="tour-splash" role="dialog" aria-modal="true" aria-label={title} data-testid="tour-splash" data-okuro-skip>
      <div className="tour-splash-blob" style={{ width: SPLASH_BLOB, height: SPLASH_BLOB }} aria-hidden>
        <OkuroBlob state="listen" animate={!matchesReducedMotion()} size={SPLASH_BLOB} />
      </div>
      <h1 className="tour-splash-title">{title}</h1>
      <Button
        size="lg"
        className="tour-splash-go"
        autoFocus
        data-testid="tour-splash-go"
        onClick={() => void tour.begin()}
      >
        Show okuro
      </Button>
      <button type="button" className="tour-splash-close" data-testid="tour-splash-close" onClick={() => tour.stop()}>
        Not now
      </button>
    </div>
  );
}

function matchesReducedMotion(): boolean {
  return typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}
