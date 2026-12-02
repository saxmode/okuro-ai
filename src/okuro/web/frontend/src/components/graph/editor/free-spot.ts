// <!-- AGENT_HEADER
// role: code
// purpose: WHERE A NEW NODE GOES — the one placement rule of the graph editors
//   (owner order 2026-11-24, tester D1: a Duplicate landed on its original and
//   its neighbour, 13 dots covered). Every path that creates a node (Studio's
//   Add, a drop, a Duplicate, a start card; the editors' paste) asks freeSpot
//   for the nearest spot near the one it meant where no node's box is. Boxes are
//   the nodes' MEASURED sizes; a view that only guesses a new node's size places
//   it again once it is measured.
// index: Box | FREE_GAP | freeSpot | blockBox
// AGENT_HEADER_END -->

export interface Box { x: number; y: number; w: number; h: number }

/** The clear space kept around every node — wide enough that no dot or label of
 *  one node sits on another. */
export const FREE_GAP = 40;

/** `at` when no box (plus `gap`) is there; else the nearest clear spot, measured in
 *  the new node's own steps (its size plus the gap), so right of, below, above and
 *  left of a node are one step each — at one distance right first, then below, then
 *  above, then left. Exact, not a grid: every candidate is `at` or flush (plus the
 *  gap) against a box edge, which is where the nearest clear spot always lies. It
 *  always finds one (right of every box is clear): a new node never lands on another. */
export function freeSpot(at: { x: number; y: number }, size: { w: number; h: number }, boxes: readonly Box[], gap = FREE_GAP): { x: number; y: number } {
  const clear = (x: number, y: number) => !boxes.some((b) => x < b.x + b.w + gap && x + size.w + gap > b.x && y < b.y + b.h + gap && y + size.h + gap > b.y);
  if (clear(at.x, at.y)) return { x: at.x, y: at.y };
  const xs = [at.x, ...boxes.flatMap((b) => [b.x + b.w + gap, b.x - size.w - gap])];
  const ys = [at.y, ...boxes.flatMap((b) => [b.y + b.h + gap, b.y - size.h - gap])];
  const sx = size.w + gap;
  const sy = size.h + gap;
  let best: { x: number; y: number } | null = null;
  let key: [number, number, number] = [Infinity, 0, 0];
  for (const x of xs) {
    for (const y of ys) {
      if (!clear(x, y)) continue;
      const dx = (x - at.x) / sx;
      const dy = (y - at.y) / sy;
      // nearest; at one distance the larger dx (right), then the larger dy (below)
      const k: [number, number, number] = [Math.round((dx * dx + dy * dy) * 1e6) / 1e6, -dx, -dy];
      if (k[0] < key[0] || (k[0] === key[0] && (k[1] < key[1] || (k[1] === key[1] && k[2] < key[2])))) {
        best = { x, y };
        key = k;
      }
    }
  }
  return best ?? { x: Math.max(...boxes.map((b) => b.x + b.w + gap)), y: at.y };
}

/** The box around several boxes (a pasted block), or null for none. */
export function blockBox(boxes: readonly Box[]): Box | null {
  if (!boxes.length) return null;
  const x = Math.min(...boxes.map((b) => b.x));
  const y = Math.min(...boxes.map((b) => b.y));
  return { x, y, w: Math.max(...boxes.map((b) => b.x + b.w)) - x, h: Math.max(...boxes.map((b) => b.y + b.h)) - y };
}
