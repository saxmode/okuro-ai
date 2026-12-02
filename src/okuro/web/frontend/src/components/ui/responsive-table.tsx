// <!-- AGENT_HEADER
// role: code
// purpose: THE TABLE'S PHONE RUNG (B11, plan acc084dd; P2 of the phone plan ffa184b2, owner order
//   2026-09-25): a table on a wide container, a stack of cards on a narrow one — one card per row, one
//   "column  value" line per cell, the column named from the table's own header. Keyed to the
//   CONTAINER (`.rtable*` in globals.css, under 560px), like StackedRow and MasterDetail, so a narrow
//   desktop pane folds the same way. A page wraps its table as it is: `<table>` → `<ResponsiveTable>`.
// index: ResponsiveTable | labelCells
// AGENT_HEADER_END -->
import * as React from "react";
import { cn } from "@/lib/utils";

/** Each body cell's column name, read off the header's last row (`data-col-label`, which the narrow
 *  rung prints before the value), and explicit table roles: a table whose parts are `display:block`
 *  on a phone keeps telling a screen reader it is a table (a role the page set itself stays). A header
 *  cell with no words (an actions column) and a cell spanning several columns (a group's head row)
 *  label nothing — they keep the whole line. Writes only what changed. */
export function labelCells(table: HTMLTableElement): void {
  const set = (el: Element, name: string, value: string | null) => {
    if (el.getAttribute(name) === value) return;
    if (value == null) el.removeAttribute(name);
    else el.setAttribute(name, value);
  };
  const role = (el: Element, value: string) => { if (!el.hasAttribute("role")) el.setAttribute("role", value); };
  role(table, "table");
  // a table the page made a grid (DOCK_GRID: its rows are the Dock's picks) holds gridcells — an
  // explicit "cell" inside a grid row is a broken grid (axe aria-required-children)
  const grid = /^(grid|treegrid)$/.test(table.getAttribute("role") ?? "");
  const heads: string[] = [];
  const head = table.tHead?.rows[table.tHead.rows.length - 1];
  if (head) {
    for (const th of head.cells) {
      const words = (th.getAttribute("aria-label") ?? th.textContent ?? "").replace(/\s+/g, " ").trim();
      for (let i = 0; i < (th.colSpan || 1); i++) heads.push(words);
    }
  }
  for (const group of [table.tHead, ...table.tBodies, table.tFoot]) {
    if (!group) continue;
    role(group, "rowgroup");
    for (const row of group.rows) {
      role(row, "row");
      let col = 0;
      for (const cell of row.cells) {
        const inHead = group === table.tHead;
        role(cell, inHead ? "columnheader" : cell.tagName === "TH" ? "rowheader" : grid ? "gridcell" : "cell");
        if (!inHead) set(cell, "data-col-label", (cell.colSpan || 1) === 1 ? heads[col] || null : null);
        col += cell.colSpan || 1;
      }
    }
  }
}

export type ResponsiveTableProps = React.ComponentProps<"table"> & {
  /** classes for the box that holds the table (the container the rung keys to) */
  boxClassName?: string;
};

/**
 * Measured before it (390 x 844, main 42f67411f, headless): /system/scheduled's three tables ran
 * 828-994 px in a 358 px box — RUN and KIND on screen, the schedule and the next run behind a
 * sideways scroll; /work/agents' scorecard 666 px, 8 of its 12 columns off the box.
 */
export function ResponsiveTable({ className, boxClassName, ...props }: ResponsiveTableProps) {
  const ref = React.useRef<HTMLTableElement>(null);
  // after every render, and whenever rows arrive or are replaced (a list that loads, a refetch)
  React.useLayoutEffect(() => {
    const t = ref.current;
    if (t) labelCells(t);
  });
  React.useEffect(() => {
    const t = ref.current;
    if (!t || typeof MutationObserver === "undefined") return undefined;
    const mo = new MutationObserver(() => labelCells(t));
    mo.observe(t, { childList: true, subtree: true });
    return () => mo.disconnect();
  }, []);
  return (
    <div className={cn("rtable", boxClassName)}>
      <table {...props} ref={ref} className={cn("rtable-t", className)} />
    </div>
  );
}
