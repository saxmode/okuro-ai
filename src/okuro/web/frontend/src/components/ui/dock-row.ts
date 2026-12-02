// <!-- AGENT_HEADER
// role: code
// purpose: dockRow(key) — the props that make any list row / card / tile an element of the one Dock
//   (element mode, owner 2026-11-27): a click picks it and the Dock flies under or over it with that
//   item's functions — and still does what it did before (onOpen: open in place, go to its page);
//   right-click / long-press picks without opening. The item carries no action icons of its own. Pair with useDockSelection(surfaceRef, scrollerRef) on the surface and
//   <Dock selection={…}> built from `selected`. EVERY row is a control — a click opens or picks it — so
//   it says which (`shape`, B16 for rows that open, 1d6d1e62 for rows that only pick; the type requires
//   it): assistive tech hears a button, a list option, a grid row or a named group, never plain text;
//   the pick itself is exposed by useDockSelection as aria-current.
// index: DockRowShape | DockRowOptions | DOCK_LIST | DOCK_OPTION_OFF | DOCK_GRID | dockRow
// AGENT_HEADER_END -->
import type * as React from "react";

/** WHAT A ROW IS TO ASSISTIVE TECH (B16, measured 2026-11-27: chat's 50 rows, slides' 9 tiles and
 *  prism's 36 tiles opened on a click and announced as plain text; 1d6d1e62, measured 2026-11-28 on
 *  main 4378a9d02: every row a click only picks did too — Scheduled 77 and Sources 55 <tr>, Repos 43,
 *  Files 33 and Corpora 4 <div>):
 *  - "tile"   a div / article / figure card → role="button" (its content carries no control of its own:
 *             a button inside a button is axe nested-interactive — put the row on an inner element then)
 *  - "option" an <li> of a list marked {...DOCK_LIST(name)} (role="listbox") → role="option";
 *             role="button" on an <li> would break its list (a ul whose children are not listitems).
 *             Every <li> of that list is a Dock row (a listbox holds options only)
 *  - "row"    a <tr> of a table marked {...DOCK_GRID(name)} (role="grid") → role="row": the grid is the
 *             widget, its rows the picks (↑ / ↓ walk them, Enter / Space picks — useDockSelection), and
 *             a row may hold controls of its own (a link, a checkbox) where a button or an option may
 *             not. role="button" on a <tr> would break its table
 *  - "group"  a card that holds controls of its own (its link, a checkbox, a See-full-size button, a
 *             <details>) or content too rich for one button name (paragraphs, a heading, a code block,
 *             a slide), outside a table → role="group", named by `label`: a widget role would swallow
 *             those controls (axe nested-interactive) and flatten that content; a group keeps both and
 *             the pick heard. It is no widget (axe's experimental focus-order-semantics says so, minor):
 *             the trade-off, until such a list becomes a DOCK_GRID. An <li> cannot be a group (its
 *             list holds listitems): put the row on an inner <div> of the <li>
 *  - "cell"   the one gridcell of a row of a DIV grid marked {...DOCK_GRID(name)} (its row a plain
 *             role="row" around it) → role="gridcell": a widget that may hold controls of its own (a
 *             checkbox, a rename field, a drag handle) — the shape for a list whose rows hold controls
 *             and are no <table> (Repos, per workspace: todo 2afb4931). A focusable div role="row" is
 *             no widget (axe focus-order-semantics, measured 2026-11-28), a gridcell is
 *  - "native" the row IS a <button> / <a>: its own role stands. A row that is one link (Files) puts
 *             the element ON its link (StackedRow linkProps): Enter follows it and keeps the pick */
export type DockRowShape = "tile" | "option" | "row" | "cell" | "group" | "native";

/** Every row names its shape (the type requires it): a new row — opening or pick-only — can never
 *  ship as a focusable, clickable element a screen reader reads as text. A group names itself. */
export type DockRowOptions = {
  /** what a click did before the Dock (open the note, go to the run…): a click still does it AND picks
   *  the item (owner 2026-11-27, "the click moves the bar, but it doesn't open the note anymore").
   *  Leave it out for items a click only picks. Right-click / long-press picks without opening. */
  onOpen?: () => void;
} & ({ shape: Exclude<DockRowShape, "group"> } | { shape: "group"; label: string });

/** Spread on the <ul> whose <li> rows are dockRow(…, { shape: "option" }): one listbox, named. */
export function DOCK_LIST(name: string) {
  return { role: "listbox", "aria-label": name } as const;
}

/** Spread on an <li> of a DOCK_LIST that is no Dock row (nothing to pick it for): a disabled option,
 *  so the listbox holds options only (a plain listitem there is axe aria-required-children). */
export const DOCK_OPTION_OFF = { role: "option", "aria-disabled": "true" } as const;

/** Spread on the <table> whose <tr> rows are dockRow(…, { shape: "row" }): one grid, named — its rows
 *  are the picks, its cells gridcells (a table cell inside a grid maps to gridcell by itself). Or on a
 *  <div> whose role="row" children each hold ONE dockRow(…, { shape: "cell" }) — the pick is the cell. */
export function DOCK_GRID(name: string) {
  return { role: "grid", "aria-label": name } as const;
}

const ROLE: Record<DockRowShape, string | undefined> = {
  tile: "button", option: "option", row: "row", cell: "gridcell", group: "group", native: undefined,
};

/** Spread on the element: `<li {...dockRow(`chat:${id}`, { onOpen, shape: "option" })}>`. Keys are unique per surface. */
export function dockRow(key: string, o: DockRowOptions) {
  const onOpen = o.onOpen;
  return {
    "data-dock-key": key,
    "data-dock-element": "",
    tabIndex: 0,
    // only when the shape names one: a call site's own role (or a native element's) is never blanked
    ...(ROLE[o.shape] ? { role: ROLE[o.shape] } : {}),
    ...(o.shape === "group" ? { "aria-label": o.label } : {}),
    // Enter does what a click does: on a row whose click opens, Enter opens (and picks); the Dock
    // then leaves Enter to the row instead of running the line's primary
    "data-dock-open": onOpen ? "" : undefined,
    onKeyDown: onOpen
      ? (e: React.KeyboardEvent<HTMLElement>) => {
        if (e.key !== "Enter" || e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
        if (e.target !== e.currentTarget) return;
        onOpen();
      }
      : undefined,
    onClick: onOpen
      ? (e: React.MouseEvent<HTMLElement>) => {
        const t = e.target as HTMLElement | null;
        if (e.shiftKey || e.metaKey || e.ctrlKey || e.altKey) return;
        if (t?.closest("input, textarea, select, [contenteditable='true'], [data-dock]")) return;
        onOpen();
      }
      : undefined,
  } as const;
}
