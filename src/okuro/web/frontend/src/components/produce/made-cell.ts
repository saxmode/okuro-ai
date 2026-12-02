// <!-- AGENT_HEADER
// role: code
// purpose: How a cell of Made's grid (a result, a Prompt Set group card, a
//   compare card) behaves, in ONE place, like files in a file manager: a
//   click selects it, Ctrl/Cmd+click adds or removes it, Shift+click selects
//   the range (the page decides which, from the event's keys); a double-click
//   or Enter opens it; it drags (the page says what a drag carries) — on
//   POINTER events where the page gives `onPress` (made-drag: Made's grid,
//   owner 2026-11-05 — HTML5 drag-and-drop failed in his Qt/Wayland window),
//   else as an HTML5 drag (`onDragStart`). The cell
//   stays the grid item itself — wrapping it would take it out of the grid's
//   sizing (measured 2026-10-30: a wrapped compare card's pictures grew to
//   their own 800–2,000 px width over the page).
// index: GridCell | SELECTED | cellProps
// AGENT_HEADER_END -->
import type React from "react";

/** What the page gives a cell: is it selected, what a click / a drag does. */
export interface GridCell {
  selected: boolean;
  onPick: (e: React.MouseEvent) => void;
  /** an HTML5 drag: what it carries */
  onDragStart?: (e: React.DragEvent) => void;
  /** a pointer drag (made-drag pressToDrag) — given, the cell never starts
   *  an HTML5 drag (its picture neither) */
  onPress?: (e: React.PointerEvent) => void;
}

/** The ring of a selected cell. */
export const SELECTED = "ring-2 ring-accent ring-offset-1 ring-offset-surface";

/** The button props of a cell: `cell` given = select on click, open on
 *  double-click / Enter, draggable; absent = a click opens (as before). */
export function cellProps(cell: GridCell | undefined, onOpen: () => void) {
  if (!cell) return { onClick: onOpen };
  return {
    onClick: (e: React.MouseEvent) => cell.onPick(e),
    onDoubleClick: onOpen,
    onKeyDown: (e: React.KeyboardEvent) => {
      if (e.key === "Enter") {
        e.preventDefault();
        onOpen();
      }
    },
    ...(cell.onPress
      ? { onPointerDown: cell.onPress, onDragStart: (e: React.DragEvent) => e.preventDefault(), draggable: false }
      : { draggable: true, onDragStart: cell.onDragStart }),
    "aria-pressed": cell.selected,
  };
}
