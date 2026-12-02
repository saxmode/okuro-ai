// <!-- AGENT_HEADER
// role: code
// purpose: Where a NEW Studio step goes (option A, slice S1, 2026-11-21: "a new
//   step lands inside the visible canvas and does not overlap existing
//   steps"; measured before: new steps landed to the right of every step, at
//   y 80, off screen and over each other). Pure geometry in flow units: the
//   first free spot, row by row from the top left of the part of the canvas
//   you can see, where a box of the new step's size touches no step (each
//   kept `gap` apart). studio-tab reads the visible part from the page (under
//   the lines, above the toolbar, beside a panel that lies over the canvas)
//   and pans to a spot right of every step when the view is full.
// index: Box | freeSpot | beside
// AGENT_HEADER_END -->

/** A box in flow units: its top left and its size. */
export interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** The first spot in `view`, row by row from its top left, where a box of `size`
 *  keeps `gap` from every box in `taken`; null when the view has none. */
export function freeSpot(
  view: Box,
  taken: readonly Box[],
  size: { w: number; h: number },
  gap: number,
): { x: number; y: number } | null {
  const step = Math.max(8, gap);
  const clear = (x: number, y: number) => !taken.some((t) =>
    x < t.x + t.w + gap && x + size.w + gap > t.x && y < t.y + t.h + gap && y + size.h + gap > t.y);
  for (let y = view.y + gap; y + size.h <= view.y + view.h - gap; y += step) {
    for (let x = view.x + gap; x + size.w <= view.x + view.w - gap; x += step) {
      if (clear(x, y)) return { x: Math.round(x), y: Math.round(y) };
    }
  }
  return null;
}

/** A spot right of every box in `taken`, level with the view's top: where a new
 *  step goes when the view has no room (the caller brings it into view). */
export function beside(view: Box, taken: readonly Box[], gap: number): { x: number; y: number } {
  const right = taken.length ? Math.max(...taken.map((t) => t.x + t.w)) : view.x;
  return { x: Math.round(right + gap * 2), y: Math.round(view.y + gap) };
}
