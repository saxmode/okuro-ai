import type { ComponentPropsWithoutRef, ReactNode, MouseEventHandler, Ref } from "react";
import { Link } from "react-router";
import { cn } from "@/lib/utils";

interface RowProps extends Omit<ComponentPropsWithoutRef<"div">, "onClick"> {
  /** Render as a Link, button, div — caller passes the element. */
  as?: "div" | "button" | "li";
  density?: "dense" | "default" | "spacious";
  /** Show a bottom separator. Default true. */
  divider?: boolean;
  /** Hover background. Default true. */
  hover?: boolean;
  /** Cursor: pointer when clickable. */
  onClick?: MouseEventHandler<HTMLElement>;
  className?: string;
  children: ReactNode;
}

/**
 * List row primitive.
 *
 * Replaces the ad-hoc `flex items-center gap-3 py-1` patterns scattered
 * across list pages. Default geometry matches the Linear / Stripe table
 * norm (44px min-height via --row-default, py-3 px-4, hairline bottom
 * divider, subtle hover background).
 *
 * Density tiers map to --row-dense / --row-default / --row-spacious
 * tokens so row height is configurable per surface without touching
 * padding values inline.
 */
export function Row({
  as: Tag = "div",
  density = "default",
  divider = true,
  hover = true,
  onClick,
  className,
  children,
  ...rest
}: RowProps) {
  const Comp = Tag as "div";
  const densityClass =
    density === "dense"
      ? "h-row-dense px-3 py-2"
      : density === "spacious"
        ? "h-row-spacious px-5 py-4"
        : "h-row-default px-4 py-3";
  return (
    <Comp
      /* THE REST SPREAD IS A CORRECTNESS FIX, not convenience. This component
         named six props and silently dropped everything else, so a caller could
         not give a row an `id`, an `aria-label`, an `aria-current`, a `title` or
         a test hook -- on a primitive whose `as="button"` form is one of the
         app's commonest interactive elements. Found by the design-system
         showcase, which could not put a `data-*` attribute on its own specimen.

         `type="button"` FIRST, so it is a default a caller can override: a bare
         `<button>` defaults to `type="submit"`, which means every clickable Row
         inside a form has been submitting it. */
      {...(Tag === "button" ? { type: "button" as const } : {})}
      {...rest}
      onClick={onClick}
      className={cn(
        "flex w-full items-center gap-3 text-sm transition-fast",
        densityClass,
        divider && "border-b border-border-subtle last:border-b-0",
        hover && "hover:bg-surface-elevated",
        onClick && "cursor-pointer",
        className,
      )}
    >
      {children}
    </Comp>
  );
}

interface StackedRowProps extends Omit<ComponentPropsWithoutRef<"div">, "title"> {
  /** Status or kind marker. Narrow: starts line 2. Wide: first cell. */
  lead?: ReactNode;
  /** What the reader scans for. Narrow: line 1, up to two lines. */
  title: ReactNode;
  /** Hover text for the title — the full string when it is clamped. */
  titleText?: string;
  /** Type classes for the title cell. Pass the title as TEXT and style it
   *  here: an inline element inside the clamped cell keeps its full-text box
   *  (60,000px on a one-line row) and reads as overflow to every measurement. */
  titleClassName?: string;
  /** Secondary facts (id, counts, age, badges). Narrow: line 2 after lead. */
  meta?: ReactNode;
  /** Row actions, outside the link, centred across both lines. */
  actions?: ReactNode;
  /** Makes the lead/title/meta block a router link. */
  to?: string;
  /** Props for that link — e.g. the one Dock's `dockRow(key, { shape: "native" })` when the link IS
   *  the row's Dock element (a row that is one link: Files). Ignored without `to`. */
  linkProps?: Omit<ComponentPropsWithoutRef<"a">, "href" | "className" | "children">;
  className?: string;
  /** The row element — e.g. a co-presence target (shell/chat/copresence.ts). */
  ref?: Ref<HTMLDivElement>;
  /** `auto` (default): one line on a wide container, two under 560px.
   *  `two-line`: title on line 1, lead + meta on line 2 at every width — the
   *  collection template's row, where the title is a lead-role name that must
   *  not share its line with the facts (owner, 2026-11-21, Files option A). */
  layout?: "auto" | "two-line";
}

/**
 * A list row that STACKS when its container is narrow — the phone form of a
 * one-line list row (class C2, phone audit 2026-09-27). On a wide container it
 * renders the desktop line (lead | title | meta | actions); under 560px the
 * title takes line 1 and lead + meta share line 2, so the title is never the
 * cell that gets squeezed. Geometry lives in globals.css (`.srow*`), keyed to
 * the container, not the viewport. Gated by test_list_titles_stay_readable.
 */
export function StackedRow({
  lead,
  title,
  titleText,
  titleClassName,
  meta,
  actions,
  to,
  linkProps,
  className,
  ref,
  layout = "auto",
  // the rest goes on the row element — e.g. the one Dock's `dockRow(key)` (element mode)
  ...rest
}: StackedRowProps) {
  const body = (
    <>
      {lead != null && <span className="srow-lead">{lead}</span>}
      <span className={cn("srow-title", titleClassName)} data-srow-title title={titleText}>
        {title}
      </span>
      {meta != null && <span className="srow-meta">{meta}</span>}
    </>
  );
  return (
    <div
      {...rest}
      ref={ref}
      className={cn(
        "srow border-b border-border-subtle transition-fast last:border-b-0 hover:bg-surface-elevated",
        layout === "two-line" && "srow-two-line",
        className,
      )}
    >
      <div className="srow-in h-row-default px-4 py-3">
        {to ? (
          <Link {...linkProps} to={to} className="srow-main">
            {body}
          </Link>
        ) : (
          <div className="srow-main">{body}</div>
        )}
        {actions != null && <div className="srow-actions">{actions}</div>}
      </div>
    </div>
  );
}
