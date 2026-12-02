import { useState } from "react";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { UNKNOWN_TIME, displayAgent, formatAge } from "@/lib/format";
import { boardState, type BoardState, type ProjectRow } from "@/lib/projects-api";

/**
 * A PROJECT'S FACTS, rendered once — the state dot with the numbers behind it,
 * the cost chips, the verbatim resume line. Moved out of `pages/projects.tsx`
 * (2026-10-29) so the PROJECTS page and the board's swimlane headers draw the
 * same facts from one source (okuro-kanban b7: the swimlane header carries what
 * /projects carries). The three rules of that page bind here:
 *
 * 1. THE RESUME LINE IS VERBATIM — never summarised, never rewritten.
 * 2. A MISSING RESUME LINE IS A FINDING, NOT A BLANK.
 * 3. NO STATE DOT WITHOUT ITS NUMBERS — every age and the threshold, on hover.
 */

// ── State chips ──────────────────────────────────────────────────────

export const STATE_META: Record<
  BoardState,
  { label: string; dot: string; chip: string; hint: string }
> = {
  rotting: {
    label: "ROTTING",
    dot: "bg-error",
    chip: "bg-error/15 text-error",
    hint: "No activity in 14d, and it still owes you urgent todos or a blocker.",
  },
  stale: {
    label: "STALE",
    dot: "bg-warning",
    chip: "bg-warning/15 text-warning",
    hint: "The project moved but nobody logged what changed — treat the status below as unverified.",
  },
  unverifiable: {
    label: "UNVERIFIABLE",
    dot: "bg-fg-faint",
    chip: "bg-fg-faint/15 text-tertiary",
    hint: "Progress was declared, but no git repo and no dated rows exist to confirm or contradict it.",
  },
  live: {
    label: "LIVE",
    dot: "bg-success",
    chip: "bg-success/15 text-success",
    hint: "Progress is in step with the newest independent activity.",
  },
  quiet: {
    label: "QUIET",
    dot: "bg-fg-faint",
    chip: "bg-fg-faint/15 text-tertiary",
    hint: "No activity in 14d, and nothing urgent outstanding.",
  },
  archive: {
    label: "ARCHIVE?",
    dot: "bg-border-hover",
    chip: "bg-surface-subtle text-disabled",
    hint: "No activity in 90d and no open todos. Nothing here is waiting for you.",
  },
};

export const STATE_ORDER: BoardState[] = [
  "rotting",
  "stale",
  "live",
  "unverifiable",
  "quiet",
  "archive",
];

/**
 * Render an age the way the reader thinks about it, never as a raw float. The
 * staleness API reports ages in DAYS; the wording is the app's one age wording.
 */
export function ageLabel(days: number | null | undefined): string {
  if (days === null || days === undefined) return UNKNOWN_TIME;
  return formatAge(new Date(Date.now() - days * 86_400_000));
}

/**
 * The dot, and the evidence behind it. Every age the verdict was computed
 * from is in the tooltip — including the ones that are absent, said as
 * "no repo" / "no rows" rather than left out, because a reader cannot tell an
 * omitted signal from a signal that reported zero.
 */
export function StateDot({ row, threshold }: { row: ProjectRow; threshold?: number }) {
  const state = boardState(row);
  const meta = STATE_META[state];
  const s = row.staleness;

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          className={cn("size-2.5 shrink-0 rounded-full", meta.dot)}
          aria-label={meta.label}
        />
      </TooltipTrigger>
      <TooltipContent className="max-w-xs">
        <div className="flex flex-col gap-1 text-xs">
          <span className="font-medium">{meta.label}</span>
          <span className="text-muted-foreground">{meta.hint}</span>
          <span className="mt-1 grid grid-cols-[auto_1fr] gap-x-3 tabular-nums">
            <span className="text-muted-foreground">progress</span>
            <span>
              {s.progress_age_days === undefined
                ? "never logged"
                : ageLabel(s.progress_age_days)}
            </span>
            <span className="text-muted-foreground">git HEAD</span>
            <span>
              {s.repo_age_days === undefined ? "no repo" : ageLabel(s.repo_age_days)}
            </span>
            <span className="text-muted-foreground">newest row</span>
            <span>
              {s.brain_age_days === undefined ? "no rows" : ageLabel(s.brain_age_days)}
            </span>
            {/* RULE 3's fourth number. The verdict compares the ages above
                against this line; without it the dot was three numbers and an
                unstated rule (p2 acceptance criterion 3, failed 2026-09-07). */}
            {typeof threshold === "number" && (
              <>
                <span className="text-muted-foreground">stale after</span>
                <span>
                  progress more than {threshold}d behind the newest activity
                </span>
              </>
            )}
          </span>
        </div>
      </TooltipContent>
    </Tooltip>
  );
}

// ── Cost chips ───────────────────────────────────────────────────────

/**
 * Line 4. `no charter` and `no path` are COST chips, not neutral counts — each
 * one is re-learning every future session on that project has to pay for.
 */
export function CostChips({ row }: { row: ProjectRow }) {
  const { open_todos = 0, urgent_todos = 0, brain_rows } = row.counts;
  const phases = row.phases;

  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 type-small text-tertiary tabular-nums">
      {urgent_todos > 0 && (
        <span className="font-medium text-error">urgent ×{urgent_todos}</span>
      )}
      {open_todos > 0 && <span>todos {open_todos}</span>}
      {typeof brain_rows === "number" && <span>brain {brain_rows}</span>}
      {/* total 0 means NO PLAN DECLARED, which is not the same fact as 0% done
          — so a project without a plan gets no bar at all, not an empty one.
          Labelled "plan" rather than the project_phases noun: the plan-nouns
          guard owns that word for the ORCHESTRATOR's units, and borrowing its
          replacement ("Step") here would contradict project_status and every
          memory, which call these a project's phases. */}
      {phases.total > 0 && (
        <span>
          plan {phases.done ?? 0}/{phases.total}
        </span>
      )}
      {!row.has_charter && <span className="text-warning">no charter</span>}
      {!row.path_known && <span className="text-warning">no path</span>}
      {row.provisional && <span>provisional</span>}
    </div>
  );
}

/**
 * The resume line, VERBATIM — clipped for the glance, whole on request.
 *
 * Owner ruling 2026-09-07 (clip-with-expand): ~180 characters on the card and
 * a visible expand that reveals the FULL untouched text inline. Measured that
 * day: 14 of 17 resume lines were cut, one losing 343 of 522 characters, with
 * no way to read the rest. Line breaks are the author's and render as written
 * (`whitespace-pre-line`) — collapsing them was a bug, not a style.
 */
export function ResumeLine({ progress }: { progress: NonNullable<ProjectRow["progress"]> }) {
  const [open, setOpen] = useState(false);
  const full = progress.next_steps_full;
  return (
    // text-sm, not type-small: kit `standard` uppercases every .type-* role,
    // and a VERBATIM line rendered in capitals is no longer as written (board
    // redesign 2026-11-01). One ink: tertiary measured under 4.5:1 on light.
    // min-w-0 + break-words: the line is stored text, and a path or an
    // identifier in it is one unbreakable word. As a flex item beside its
    // icon it kept that word's width: 352 px past a 360 px phone on
    // 2026-11-20 ("web/frontend/src/{globals.css,shell/styles}").
    <p className="min-w-0 text-sm whitespace-pre-line break-words text-fg-muted">
      {/* Both fields render AS STORED — nothing here may transform them. */}
      {open && full ? progress.next_steps_full : progress.next_steps}{" "}
      {full && (
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          className="whitespace-nowrap text-fg-muted underline underline-offset-2 hover:text-fg"
        >
          {open ? "less" : "more"}
        </button>
      )}{" "}
      <span className="whitespace-nowrap text-fg-muted">
        — {displayAgent(progress.agent)}, {ageLabel(progress.age_days)}
      </span>
    </p>
  );
}


/**
 * RULE 2 — the resume line or, when there is none, the sentence that says so.
 * One component so the PROJECTS card and the board's swimlane header can never
 * disagree about what a missing line looks like.
 */
export function ResumeOrAbsence({ progress }: { progress: ProjectRow["progress"] }) {
  if (progress?.next_steps) return <ResumeLine progress={progress} />;
  return (
    // fg-muted, not disabled: the absence is a FINDING (rule 2), and the
    // disabled ink measured 3.70 dark / 2.81 light — illegal for meaning.
    <p className="text-sm text-fg-muted">
      {progress
        ? `no resume — ${displayAgent(progress.agent)} closed without next_steps, ${ageLabel(progress.age_days)}`
        : "no resume — nothing was ever logged for this project"}
    </p>
  );
}
