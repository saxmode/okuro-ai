// SPDX-License-Identifier: Apache-2.0
/**
 * The tour's server side (src/okuro/web/tour_page.py):
 *
 *   GET  /api/tour/state  the tour version this install was last offered
 *                         (config.yaml `tour.last_seen_version` — SERVER-side,
 *                         so every window agrees), its edition, the URL base
 *   POST /api/tour/seen   record that this version was offered
 *   GET  /tour/tours.json the script, from src/okuro/web/onboarding/ (not under
 *                         /api/: no bearer, like its audio at /tour/audio/…)
 */
import { api } from "@/lib/api";
import { parseScript, SCRIPT_FILE, TOUR_BASE, type TourScript } from "./script";

export interface TourState {
  /** The tour version last offered on this install; null = never offered. */
  last_seen: string | null;
  /** The newest older okuro that ran on this install (its migration ledger;
   *  "legacy" = before versions were recorded); null = a fresh install. */
  previous_version: string | null;
  /** The install's edition (ai_models.edition.host_edition). */
  edition: string;
  /** Where the script and its audio are served. */
  base: string;
  /** okuro's own version, for the record. */
  app_version: string;
}

export const tourApi = {
  state: () => api<TourState>("/api/tour/state"),
  seen: (version: string) =>
    api<TourState>("/api/tour/seen", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ version }),
    }),
  /** The script, or null when the folder has none (or it is not one). */
  async script(base: string = TOUR_BASE): Promise<TourScript | null> {
    const b = base.endsWith("/") ? base : `${base}/`;
    const res = await fetch(`${b}${SCRIPT_FILE}`, { cache: "no-cache" });
    if (!res.ok) return null;
    try {
      return parseScript(await res.json());
    } catch {
      return null;
    }
  },
};
