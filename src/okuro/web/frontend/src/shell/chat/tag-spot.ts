// SPDX-License-Identifier: Apache-2.0
/**
 * WHERE THE TAG GOES (its top-left corner, `y` its middle). Beside the blob;
 * on its left when the right has no room (an ask's buttons must stay on screen
 * to be pressed). A tag that would lie ON the row okuro is at — a full-width
 * row leaves the blob no room beside it, so it sits inside the row's start —
 * moves just above the row, or below it at the top edge: the row's own words
 * and its mark pill stay readable. An editor (`row` null) keeps it beside.
 */
export function tagSpot(
  want: { x: number; y: number; size: number },
  tag: { w: number; h: number },
  row: { left: number; right: number; top: number; bottom: number } | null,
  vw: number,
): { x: number; y: number } {
  const right = want.x + want.size / 2 + 8;
  const x = Math.max(8, right + tag.w <= vw - 8 ? right : want.x - want.size / 2 - 8 - tag.w);
  const y = want.y;
  if (!row) return { x, y };
  const onRow = x < row.right && x + tag.w > row.left && y - tag.h / 2 < row.bottom && y + tag.h / 2 > row.top;
  if (!onRow) return { x, y };
  const above = row.top - 4 - tag.h / 2;
  return { x, y: above - tag.h / 2 >= 8 ? above : row.bottom + 4 + tag.h / 2 };
}
