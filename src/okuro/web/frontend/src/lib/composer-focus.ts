// SPDX-License-Identifier: Apache-2.0
/**
 * WHEN THE CHAT COMPOSER MAY TAKE FOCUS — one rule, used by every host.
 *
 * Measured on the side panel before this file (headless Chromium, 2026-10-14):
 * opening it left focus on <body>; closing it with the caret inside left focus
 * on <body>; a real send DISABLED the textarea for the round trip, and a
 * disabled element drops focus, so the caret was gone after every message.
 *
 * The rule has two halves:
 *   - an EXPLICIT reason (the user opened the panel, or just started a session
 *     from it) takes focus unconditionally — that is what they asked for;
 *   - an IMPLICIT one (a send finished, the composer remounted after a
 *     reconnect) takes it only when focus is FREE: nowhere (<body>) or already
 *     inside the composer's own host. Somebody typing in a page field while the
 *     panel streams is never interrupted.
 */
export type FocusReason = "open" | "start" | "send" | "mount";

export function focusIsFree(host: Element | null, active: Element | null): boolean {
  if (!active || active === document.body || active === document.documentElement) return true;
  return !!host && host.contains(active);
}

export function shouldTakeFocus(
  reason: FocusReason,
  host: Element | null,
  active: Element | null = document.activeElement,
): boolean {
  if (reason === "open" || reason === "start") return true;
  return focusIsFree(host, active);
}
