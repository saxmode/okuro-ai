import { clsx } from "clsx";
import { Check } from "lucide-react";

/**
 * Vertical left-aligned progress rail — one item per onboarding page.
 *
 * Done items render green with a check, the current item a filled accent
 * marker, and upcoming items a muted dot. Labels appear next to each when
 * supplied so the rail doubles as a table of contents; click a done /
 * current label to jump back.
 *
 * It lives in the empty space left of the centred max-w-2xl content column,
 * fixed and above it (z 40, clickable). The DOTS fit that space at any width
 * (12 px at left 16–24 px against the column's 32 px padding). The LABELS
 * (~170 px) fit only from `xl`: measured 2026-11-27, at 390 px wide they lay
 * over the questionnaire's left answers — 10 of 22 answer buttons had a rail
 * element on top at their centre, so a tap hit the rail, not the answer
 * (todo 59fce40a, "What matters to you is overlapping"). Below `xl` the rail
 * is dots only; each dot still carries its label as its accessible name.
 */
export function ProgressDots({
  total,
  current,
  labels,
  onJump,
}: {
  total: number;
  current: number;
  /** Optional human-readable label per page — same length as `total` if
   *  provided. Unlabeled entries render as just a marker. */
  labels?: (string | null)[];
  onJump?: (index: number) => void;
}) {
  return (
    <ul
      className="flex flex-col gap-3"
      role="list"
      aria-label="Onboarding progress"
    >
      {Array.from({ length: total }, (_, i) => {
        const isCurrent = i === current;
        const isDone = i < current;
        const clickable = Boolean(onJump) && (isDone || isCurrent);
        const label = labels?.[i] ?? null;
        return (
          <li key={i}>
            <button
              type="button"
              onClick={clickable ? () => onJump?.(i) : undefined}
              aria-label={label ?? `Step ${i + 1} of ${total}`}
              aria-current={isCurrent ? "step" : undefined}
              disabled={!clickable}
              className={clsx(
                "flex items-center gap-2.5 text-left rounded",
                "focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50",
                clickable ? "cursor-pointer" : "cursor-default",
              )}
            >
              <span
                className={clsx(
                  "inline-flex h-3 w-3 shrink-0 items-center justify-center rounded-full transition-colors",
                  isDone
                    ? "bg-success-subtle text-fg-inverse"
                    : isCurrent
                      ? "bg-accent"
                      : "bg-fg-disabled/30",
                )}
              >
                {isDone && <Check size={9} strokeWidth={3} />}
              </span>
              {label && (
                <span
                  className={clsx(
                    // words only where they clear the content column (see the header)
                    "hidden xl:inline text-xs leading-tight truncate",
                    isCurrent
                      ? "text-fg-primary font-medium"
                      : isDone
                        ? "text-fg-secondary"
                        : "text-fg-disabled",
                  )}
                >
                  {label}
                </span>
              )}
            </button>
          </li>
        );
      })}
    </ul>
  );
}
