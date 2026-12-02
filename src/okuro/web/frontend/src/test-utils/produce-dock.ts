/**
 * PRODUCE's Dock in jsdom (element mode, produce-dock.tsx): jsdom lays nothing out, so the
 * Dock's surface gets a box (clientWidth / clientHeight) for the bar to be shown — a hidden
 * bar is not in the accessibility tree. `dockOf` finds a page's bar by its name, `line` reads
 * its items in the Dock's own order, `pick` clicks an element (it picks it, and does what the
 * click did before), `inDock` finds one of the bar's buttons.
 */
import { afterAll, beforeAll } from "vitest";
import { fireEvent, screen, within } from "@testing-library/react";

/** Give every element a box while the file runs (the Dock shows only on a laid-out surface). */
export function layOutTheDock(w = 1200, h = 800) {
  const box = {
    w: Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientWidth"),
    h: Object.getOwnPropertyDescriptor(HTMLElement.prototype, "clientHeight"),
  };
  beforeAll(() => {
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => w });
    Object.defineProperty(HTMLElement.prototype, "clientHeight", { configurable: true, get: () => h });
    if (!HTMLElement.prototype.scrollBy) HTMLElement.prototype.scrollBy = () => {};
  });
  afterAll(() => {
    if (box.w) Object.defineProperty(HTMLElement.prototype, "clientWidth", box.w);
    if (box.h) Object.defineProperty(HTMLElement.prototype, "clientHeight", box.h);
  });
}

/** The bar named `label` ("Made tools"), or null while it is not drawn. */
export const dockOf = (label: string) => screen.queryByRole("toolbar", { name: label });

/** One of the bar's buttons, by its name. */
export const inDock = (label: string, name: string | RegExp) =>
  within(screen.getByRole("toolbar", { name: label })).getByRole("button", { name });

/** The bar's items in its own order (left → right), by id. */
export const line = (label: string) => [...screen.getByRole("toolbar", { name: label })
  .querySelectorAll<HTMLElement>("[data-dock-item]")]
  .filter((el) => !el.classList.contains("is-leaving"))
  .sort((a, b) => parseFloat(a.style.left) - parseFloat(b.style.left))
  .map((el) => el.dataset.dockItem ?? "");

/** The Dock element `el` is part of. */
export const elementOf = (el: Element) => el.closest<HTMLElement>("[data-dock-key]")!;

/** Right-click: picks an element without opening it. */
export const rightClick = (el: Element) => fireEvent.contextMenu(elementOf(el));
