/**
 * ONE RELOAD BUDGET FOR EVERY AUTOMATIC RELOAD IN THE APP.
 *
 * Two things reload the page without a click: the service-worker
 * `controllerchange` handler (public/sw-register.js) and the stale-chunk guard
 * (lazy-with-retry.ts). Each used to carry its own once-guard, and neither
 * bounded a LOOP: the SW guard lived for one page life, and the chunk guard's
 * flag was cleared by any successful import, so fail → reload → succeed →
 * fail → reload ran forever. Measured 2026-10-04 01:51-01:52: an iPad tab
 * reloaded ~42 times, about once a second.
 *
 * Both now read and write the same sessionStorage timestamp (key and window
 * are duplicated in sw-register.js, which is a classic script and cannot
 * import this): at most one automatic reload per tab per 30 s.
 */

export const RELOAD_KEY = "okuro:auto-reload-at";
export const RELOAD_MIN_INTERVAL_MS = 30_000;

/** Reload now if the tab has not auto-reloaded within the window.
 *  Returns false — and does nothing — when it has, or when sessionStorage is
 *  unavailable (no way to bound a loop, so no automatic reload at all). */
export function autoReload(now: number = Date.now()): boolean {
  try {
    const last = Number(sessionStorage.getItem(RELOAD_KEY)) || 0;
    if (now - last < RELOAD_MIN_INTERVAL_MS) return false;
    sessionStorage.setItem(RELOAD_KEY, String(now));
  } catch {
    return false;
  }
  window.location.reload();
  return true;
}
