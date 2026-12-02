// <!-- AGENT_HEADER
// role: code
// purpose: ONE row of a folder tree, on a fixed geometry (owner 2026-11-05,
//   Made's folder list: "distance between folder icon and type, type too
//   big, date too big — not a professional folder tree"). Measured before:
//   names 16 px (the body size), the date 14 px on a second line, rows 51 px
//   in a 176 px column. A tree is navigation chrome, so it sits on the
//   SHELL's exact scale (shell/styles/tokens.css --sh-s-*), the same for every
//   row of the tree — fixed entries, folders, a drop place:
//     row        24 px high (--sh-s-24), one line, 4 px inset right
//     indent     4 px + 12 px per level (--sh-s-4, --sh-s-12)
//     chevron    a 12 px slot, always there, so every icon of a level lines up
//     icon       14 px, 4 px after the chevron, 6 px before the name
//     name       12 px (text-2xs), truncates; the open one medium on a tint
//     meta       10 px (text-3xs), muted, tabular — a date, a count
//   A row carries no action icons (element mode, owner 2026-11-27): its functions
//   are the Dock's while it is picked. Behaviour stays the caller's: it passes the
//   handlers (click, drag, drop) and the Dock element's props.
// index: TreeRow | TreeLabel
// AGENT_HEADER_END -->
import { forwardRef } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";

type TreeRowProps = {
  /** 0 = top level */
  depth?: number;
  /** has children: true open, false closed; undefined = a leaf (empty slot) */
  expanded?: boolean;
  onExpand?: () => void;
  /** names the chevron: "Expand X" / "Collapse X" */
  toggleLabel?: string;
  icon: React.ReactNode;
  /** the name; a node that is not plain text (an input while renaming) too */
  label: React.ReactNode;
  /** quiet facts on the right: a date, a count (10 px, muted) */
  meta?: React.ReactNode;
  active?: boolean;
  /** something is dragged over it */
  over?: boolean;
  /** a drop place, not a folder (an extension's action) */
  dashed?: boolean;
  /** the name is a button: what a click on it does */
  onPick?: () => void;
  onRename?: () => void;
} & Omit<React.HTMLAttributes<HTMLDivElement>, "children">;

/** One row of a tree on the fixed geometry above. */
export const TreeRow = forwardRef<HTMLDivElement, TreeRowProps>(function TreeRow({
  depth = 0, expanded, onExpand, toggleLabel, icon, label, meta, active, over, dashed,
  onPick, onRename, className, style, title, ...rest
}, ref) {
  return (
    <div
      ref={ref}
      {...rest}
      title={title}
      style={{ paddingLeft: `calc(var(--sh-s-4) + ${depth} * var(--sh-s-12))`, ...style }}
      className={cn(
        "group flex h-[var(--sh-s-24)] items-center rounded-sm pr-[var(--sh-s-4)] text-2xs transition-colors",
        "hover:bg-surface-elevated",
        active && "bg-surface-elevated",
        // an outline, not a border: the drop place's icon stays in the column
        dashed && "outline-1 -outline-offset-1 outline-dashed outline-destructive/50",
        over && "bg-accent-subtle ring-1 ring-inset ring-accent",
        className,
      )}
    >
      <span className="flex size-[var(--sh-s-12)] shrink-0 items-center justify-center">
        {expanded !== undefined && (
          <button type="button" onClick={onExpand} aria-label={toggleLabel}
            className="flex size-[var(--sh-s-12)] items-center justify-center text-tertiary hover:text-fg">
            {expanded ? <ChevronDown className="size-[var(--sh-s-12)]" aria-hidden="true" />
              : <ChevronRight className="size-[var(--sh-s-12)]" aria-hidden="true" />}
          </button>
        )}
      </span>
      <span className={cn("ml-[var(--sh-s-4)] flex size-[14px] shrink-0 items-center justify-center",
        "[&>svg]:size-[14px]", active ? "text-accent" : "text-tertiary")} aria-hidden="true">
        {icon}
      </span>
      {onPick ? (
        <button type="button" onClick={onPick} onDoubleClick={onRename}
          className={cn("ml-[6px] min-w-0 flex-1 truncate text-left text-fg", active && "font-medium")}>
          {label}
        </button>
      ) : (
        <span className={cn("ml-[6px] min-w-0 flex-1 truncate text-fg", active && "font-medium")}>
          {label}
        </span>
      )}
      {meta !== undefined && meta !== null && (
        <span className="ml-[var(--sh-s-8)] shrink-0 text-3xs tabular-nums text-fg-muted">
          {meta}
        </span>
      )}
    </div>
  );
});

/** A tree's section heading ("Folders", "Runs"): the rail labels' style
 *  (components/ui/tabs TabsRailLabel), so the two read as one system. Given
 *  `onToggle`, the heading is a button that folds the section (owner
 *  2026-11-17), with the rows' chevron in the rows' 12 px slot. */
export function TreeLabel({ children, end, open, onToggle }: {
  children: React.ReactNode;
  end?: React.ReactNode;
  /** the section is shown (with onToggle) */
  open?: boolean;
  onToggle?: () => void;
}) {
  const text = "text-3xs font-semibold case-label tracking-wider text-fg-subtle";
  return (
    <div className="flex h-[var(--sh-s-24)] items-center gap-[var(--sh-s-4)] pl-[var(--sh-s-4)] pr-[var(--sh-s-4)]">
      {onToggle ? (
        <button type="button" onClick={onToggle} aria-expanded={!!open}
          className={cn("flex min-w-0 flex-1 items-center gap-[var(--sh-s-4)] text-left hover:text-fg", text)}>
          <span className="flex size-[var(--sh-s-12)] shrink-0 items-center justify-center text-tertiary">
            {open ? <ChevronDown className="size-[var(--sh-s-12)]" aria-hidden="true" />
              : <ChevronRight className="size-[var(--sh-s-12)]" aria-hidden="true" />}
          </span>
          {children}
        </button>
      ) : (
        <span className={cn("flex-1", text)}>{children}</span>
      )}
      {end}
    </div>
  );
}
