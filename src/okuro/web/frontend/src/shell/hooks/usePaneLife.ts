// SPDX-License-Identifier: Apache-2.0
/**
 * WHEN A BAR'S PAGE EXISTS — mounted on first open, released when heavy and left.
 *
 * OWNER DECISION 2026-11-28 (batch 2 item 7, option A; todo 09bbbf4a). Law 3
 * keeps the five BARS mounted. Until now each bar also mounted its remembered
 * page at rest, opened or not, and kept it after you left. Measured on main
 * 98fe3710f, Chromium 1366x900: a fresh `/start/now` held 2,397 elements, 1,348
 * of them in the four pages nobody had opened (KNOW's alone 1,047). After a
 * visit to `/system/design` and back it held 2,940 elements and the design
 * page's 3 preview frames, running behind `content-visibility:hidden`.
 *
 * TWO RULES, both read here and nowhere else:
 *
 *   1. LAZY. A bar's page mounts the first time the bar is the active one. A bar
 *      you never open costs nothing. It mounts in the SAME commit that makes the
 *      bar active (render-time state adjustment, as `useWindowedPanes` does), so
 *      the page slides in with its bar rather than one frame after it.
 *
 *   2. RELEASED WHEN HEAVY. When a bar has finished leaving (`resting`: the
 *      moment `inert` lands, one motion duration after the switch), a page that
 *      holds a FRAME — `iframe`, `frame`, `object`, `embed` — is unmounted. A
 *      frame is a document of its own: its scripts, timers and observers keep
 *      running behind `content-visibility:hidden`, which stops only layout and
 *      paint. Plain DOM there costs memory only, and a page without frames is
 *      kept, so it comes back with its scroll and half-typed text. Measured, not
 *      listed: no leaf is named here, so a page that gains a preview tomorrow is
 *      released tomorrow with no change to this file.
 *
 * Opening the bar again mounts the page again, fresh.
 */

import { useEffect, useState } from "react";

/** What makes a left page heavy: it holds a document of its own. */
export const HEAVY_PAGE_SELECTOR = "iframe, frame, object, embed";

/**
 * Whether this bar's page is mounted now.
 *
 * @param active   the bar is the addressed one
 * @param resting  the bar has finished leaving (`useRestingInert`'s answer)
 * @param page     the bar's page container, read once at rest for frames
 */
export function usePaneLife(
  active: boolean,
  resting: boolean,
  page: React.RefObject<HTMLElement | null>,
): boolean {
  const [opened, setOpened] = useState(active);
  const [released, setReleased] = useState(false);

  // Adjusted during render: the page must exist in the commit the bar opens in.
  if (active && !opened) setOpened(true);
  if (active && released) setReleased(false);

  useEffect(() => {
    if (!resting || !opened || released) return;
    if (page.current?.querySelector(HEAVY_PAGE_SELECTOR)) setReleased(true);
  }, [resting, opened, released, page]);

  return opened && !released;
}
