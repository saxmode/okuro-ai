// Geometry of one Pipeline line (connection-svg.tsx), kept pure so every
// case is a test. Since L-2 (owner 2026-10-10) a step row scrolls sideways,
// so a part can be out of view: its line then ends at the row's visible edge
// on that part's side — it says "continues there" instead of vanishing.

export interface Box {
  left: number;
  top: number;
  right: number;
  bottom: number;
  width: number;
  height: number;
}

export interface Point {
  x: number;
  y: number;
}

export interface ConnectorPath {
  d: string;
  start: Point;
  end: Point;
  /** An end was moved to its row's edge because its part is out of view. */
  clamped: boolean;
}

/** Inset from the row edge, so a clamped end stays visibly inside it. */
const EDGE = 6;

type Side = "in" | "left" | "right";

function sideOf(el: Box, row: Box | null): Side {
  if (!row) return "in";
  if (el.right <= row.left + EDGE) return "left";
  if (el.left >= row.right - EDGE) return "right";
  return "in";
}

function clampX(x: number, row: Box | null, side: Side): number {
  if (!row || side === "in") return x;
  return side === "left" ? row.left + EDGE : row.right - EDGE;
}

/**
 * The bezier from `from` to `to`, in `container` coordinates. `fromRow` /
 * `toRow` are the scrolling step rows the parts sit in (null for anchors
 * outside a row). Returns null when there is nothing on screen to connect:
 * both ends out of view on the same side.
 */
export function connectorPath(
  from: Box,
  to: Box,
  container: Box,
  fromRow: Box | null,
  toRow: Box | null,
): ConnectorPath | null {
  const fs = sideOf(from, fromRow);
  const ts = sideOf(to, toRow);
  if (fs !== "in" && fs === ts) return null;
  const clamped = fs !== "in" || ts !== "in";

  // Same row (a dependency inside one step): side to side between the
  // facing edges, never down through the cards.
  const sameRow = to.top < from.bottom && from.top < to.bottom;
  if (sameRow) {
    const rightward = to.left >= from.right;
    const x1 = clampX(rightward ? from.right : from.left, fromRow, fs) - container.left;
    const x2 = clampX(rightward ? to.left : to.right, toRow, ts) - container.left;
    const y1 = from.top - container.top + from.height / 2;
    const y2 = to.top - container.top + to.height / 2;
    const cx = (x2 - x1) * 0.5;
    return {
      d: `M ${x1} ${y1} C ${x1 + cx} ${y1}, ${x2 - cx} ${y2}, ${x2} ${y2}`,
      start: { x: x1, y: y1 },
      end: { x: x2, y: y2 },
      clamped,
    };
  }

  const x1 = clampX(from.left + from.width / 2, fromRow, fs) - container.left;
  const y1 = from.bottom - container.top;
  const x2 = clampX(to.left + to.width / 2, toRow, ts) - container.left;
  const y2 = to.top - container.top;
  const cy = (y2 - y1) * 0.5;
  return {
    d: `M ${x1} ${y1} C ${x1} ${y1 + cy}, ${x2} ${y2 - cy}, ${x2} ${y2}`,
    start: { x: x1, y: y1 },
    end: { x: x2, y: y2 },
    clamped,
  };
}
