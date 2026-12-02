// <!-- AGENT_HEADER
// role: code
// purpose: Made's own layout preference: how wide the folder list beside the
//   grid is (owner 2026-11-04: "the folder list needs a resizable width").
//   In REM, the design system's unit: the shell's root is 50 % (1rem = 8 px,
//   9 px where WebKitGTK clamps it — shell/styles/tokens.css), so a px default
//   would not be the 22rem the list had. A drag's pixels become rem through
//   the root font size (rootPx). Kept per viewer in localStorage, the shell's
//   convention for preferences that are not place (shell/state.ts: the corner
//   bar, the open side-panel row): never in the URL, read defensively —
//   storage can throw or hold nonsense; anything unreadable is the default,
//   anything out of range is clamped. Not in shell/state.ts itself: that file
//   holds chrome state only, and this belongs to one page.
// index: TREE_WIDTH | treeColumn | rootPx | loadTreeWidth | saveTreeWidth
// AGENT_HEADER_END -->
import { clampWidth } from "@/components/ui/resize-handle";

/** The folder list's width in rem: its default, narrowest, widest, and one
 *  arrow key's step. Default 30rem (240 px at the shell's 8 px root) since
 *  2026-11-05: a tree row carries its name, the day and a count on one line
 *  (components/ui/tree-row) — measured at 22rem (176 px) the meta left
 *  "Por…" of "Pornmaster Moss v1". */
export const TREE_WIDTH = { initial: 30, min: 16, max: 60, step: 2 } as const;

/** The grid column the list gets: the owner's width, but never so wide that
 *  the grid beside it has less than one tile (15rem) plus the gap (gap-4 —
 *  measured: Made's pane is ~690 px at a 1440 px window), never below the
 *  narrowest. */
export function treeColumn(rem: number): string {
  return `max(${TREE_WIDTH.min}rem, min(${rem}rem, calc(100% - 15rem - var(--spacing, 0.25rem) * 4)))`;
}

/** px in one rem here (the root font size; 16 where it cannot be read). */
export function rootPx(): number {
  const px = parseFloat(getComputedStyle(document.documentElement).fontSize);
  return Number.isFinite(px) && px > 0 ? px : 16;
}

const KEY = "okuro.made.treeWidth";

export function loadTreeWidth(): number {
  try {
    const raw = localStorage.getItem(KEY);
    const n = Number(raw);
    return raw !== null && raw.trim() !== "" && Number.isFinite(n)
      ? clampWidth(n, TREE_WIDTH.min, TREE_WIDTH.max)
      : TREE_WIDTH.initial;
  } catch {
    return TREE_WIDTH.initial;
  }
}

export function saveTreeWidth(rem: number): void {
  try {
    if (rem === TREE_WIDTH.initial) localStorage.removeItem(KEY);
    else localStorage.setItem(KEY, String(rem));
  } catch {
    // a private window or full storage: the width lasts this visit only
  }
}
