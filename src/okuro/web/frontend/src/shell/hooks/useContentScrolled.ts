// SPDX-License-Identifier: Apache-2.0
/**
 * IS THE PAGE SCROLLED, AND TAKE IT BACK TO THE TOP — the corner's jump glyph.
 *
 * THE SCROLLER IS THE ACTIVE BAR'S `.content`, NOT THE WINDOW. `shell.css` puts
 * `overflow-y:auto` on `.content` (R2), one per topic bar, and the document
 * itself never scrolls. Measured on live main 2026-11-04 (1440x900): on
 * /work/tasks, /know/notes, /system/design and /start/now the document's
 * scroll range was 0 and `.bar[data-active] > .content` was the page scroller.
 *
 * ONE CAPTURING LISTENER ON THE DOCUMENT. `scroll` does not bubble but it does
 * capture, the same trick `App.tsx` uses for the scrollbar ink. The route is
 * an input because a topic change makes ANOTHER bar's `.content` the active one
 * without any scroll event — its own scroll position has to be read again.
 */
import { useEffect, useState } from "react";

export const ACTIVE_SCROLLER = ".bar[data-active] > .content";

export function activeScroller(): HTMLElement | null {
  return document.querySelector<HTMLElement>(ACTIVE_SCROLLER);
}

/** True while the active page is scrolled away from its top. */
export function useContentScrolled(route: string): boolean {
  const [scrolled, setScrolled] = useState(false);
  useEffect(() => {
    const read = () => setScrolled((activeScroller()?.scrollTop ?? 0) > 0);
    read();
    const onScroll = (e: Event) => {
      if (e.target instanceof Element && e.target.matches(ACTIVE_SCROLLER)) read();
    };
    document.addEventListener("scroll", onScroll, { capture: true, passive: true });
    return () => document.removeEventListener("scroll", onScroll, { capture: true });
  }, [route]);
  return scrolled;
}

/**
 * Smooth to the top — instant under `prefers-reduced-motion: reduce`. Read at
 * click time, so a change of the setting applies without a reload.
 */
export function jumpToTop(): void {
  const el = activeScroller();
  if (!el) return;
  const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
  el.scrollTo({ top: 0, behavior: reduced ? "instant" : "smooth" });
}
