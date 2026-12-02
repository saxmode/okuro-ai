// SPDX-License-Identifier: Apache-2.0
/**
 * THE ONE DOCK IN JSDOM (element mode, 2026-11-27). jsdom lays nothing out, so a Dock reads a
 * surface 0 px wide (its bar stays hidden, every `fold` item goes into ⋯) and has no
 * `Element.scrollBy` (useDockSelection brings a pick into view with it). `dockLayout()` gives the
 * suite a 1200 x 800 surface and a no-op scrollBy; `dockItem` waits for the bar to hold an item
 * (a pick is ready once its scroll-in settled, ~200 ms) and `pick` taps an element the way a
 * person does.
 */
import { afterAll, beforeAll } from "vitest";
import { fireEvent, waitFor } from "@testing-library/react";

export function dockLayout(w = 1200, h = 800): void {
  const cw = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth");
  const ch = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight");
  const proto = HTMLElement.prototype as unknown as { scrollBy?: unknown };
  const sb = proto.scrollBy;
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => w });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => h });
    if (!sb) proto.scrollBy = () => undefined;
  });
  afterAll(() => {
    if (cw) Object.defineProperty(HTMLElement.prototype, "clientWidth", cw);
    if (ch) Object.defineProperty(HTMLElement.prototype, "clientHeight", ch);
    if (!sb) delete proto.scrollBy;
  });
}

/** The Dock `dock`'s item `id`, once the bar holds it. */
export function dockItem(dock: string, id: string): Promise<HTMLElement> {
  return waitFor(() => {
    const el = document.querySelector<HTMLElement>(`[data-dock="${dock}"] [data-dock-item="${CSS.escape(id)}"]`);
    if (!el) throw new Error(`no ${id} in the ${dock} Dock`);
    return el;
  });
}

/** The ids of the Dock `dock`'s line, left to right (jsdom: by the Dock's own style). */
export function dockLine(dock: string): string[] {
  return [...document.querySelectorAll<HTMLElement>(`[data-dock="${dock}"] [data-dock-item]`)]
    .filter((el) => !el.closest(".is-leaving"))
    .sort((a, b) => parseFloat(a.closest<HTMLElement>(".dock-item")?.style.left ?? a.style.left)
      - parseFloat(b.closest<HTMLElement>(".dock-item")?.style.left ?? b.style.left))
    .map((el) => el.dataset.dockItem!);
}

/** A tap on an element (it picks it for its surface's Dock). */
export function pick(el: Element): void {
  fireEvent.click(el);
}
