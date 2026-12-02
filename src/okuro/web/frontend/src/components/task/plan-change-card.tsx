import { useState } from "react";
import { ChevronDown, ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { renderTone } from "@/lib/color-class";
import { toneRole } from "@/lib/projection";
import type { PlanStepRow, ProjectionPlanChange, ProjectionStep } from "@/types/projection";

/**
 * A plan change in owner words (Q1 = A): "Plan 1 → Plan 2", its state, the
 * headline, why, and the old plan beside the new one — replaced, added and
 * kept steps; parts inside a step open on demand (W2 = A). Since the owner's
 * 2026-10-12 decision (fb55aa4a) it is no node of the Pipeline: a PROPOSED
 * change shows this body in its overlay (plan-change-overlay.tsx), where the
 * question is answered.
 */
export function PlanChangeBody({
  entry,
  steps,
  stacked = false,
}: {
  entry: ProjectionPlanChange;
  steps: Map<number, ProjectionStep>;
  /** Phone: the two plans stack instead of standing side by side. */
  stacked?: boolean;
}) {
  const tone = renderTone(toneRole(entry.state?.tone));
  const title = entry.plans || entry.headline;
  return (
    <div data-testid="plan-change-body">
      <div className="flex items-baseline justify-between gap-2">
        <span className="text-sm font-medium text-fg">{title}</span>
        {entry.state && (
          <span className={cn("shrink-0 text-3xs font-bold case-label tracking-wider", tone.text)}>
            {entry.state.word}
          </span>
        )}
      </div>
      {entry.plans && entry.headline && <p className="mt-0.5 text-xs text-fg">{entry.headline}</p>}
      {entry.why && <p className="mt-0.5 text-2xs text-fg-muted">{entry.why}</p>}
      {entry.detail && (
        <p className="mt-1 border-l-2 border-border pl-2 text-2xs text-fg-muted">{entry.detail}</p>
      )}
      {(entry.kept_follow_ups ?? []).map((k) => (
        <p key={k.id} className="mt-1 border-l-2 border-border pl-2 text-2xs text-fg-muted">
          {k.detail}
        </p>
      ))}
      {hasColumns(entry) && <PlanColumns entry={entry} steps={steps} stacked={stacked} />}
    </div>
  );
}

function hasColumns(entry: ProjectionPlanChange): boolean {
  return !!entry.from_plan && (entry.old_steps?.length ?? 0) + (entry.new_steps?.length ?? 0) > 0;
}

/** The change highlighted by design-system tokens: replaced in the error
 *  tone, new in the success tone, kept plain. */
const KIND_STYLE: Record<PlanStepRow["kind"], string> = {
  kept: "border-border",
  replaced: "border-error/60 bg-error-subtle/30",
  added: "border-success/60 bg-success-subtle/30",
};
const KIND_SIGN: Record<PlanStepRow["kind"], string> = { kept: "", replaced: "−", added: "+" };

/**
 * Q1 = A — the old plan and the new plan side by side: kept steps on one row
 * across both columns, then the replaced steps (left) beside the new ones
 * (right). On the phone the columns stack: the old plan first, then the new
 * one, each under its own "Plan N". Nothing is behind a click; a step's parts
 * open on demand (W2 = A).
 */
function PlanColumns({
  entry,
  steps,
  stacked,
}: {
  entry: ProjectionPlanChange;
  steps: Map<number, ProjectionStep>;
  stacked: boolean;
}) {
  const old = entry.old_steps ?? [];
  const neu = entry.new_steps ?? [];
  const head = (side: "old" | "new", text: string) => (
    <div className="text-3xs font-bold case-label tracking-wider text-fg-muted" data-testid={`plan-head-${side}`}>
      {text}
    </div>
  );
  if (stacked) {
    return (
      <div className="mt-2 space-y-2" data-testid="plan-columns" data-layout="stacked">
        <section className="space-y-0.5" data-testid="plan-col-old">
          {head("old", entry.from_plan ?? "")}
          {old.map((r, i) => <PlanCell key={i} row={r} side="old" steps={steps} />)}
        </section>
        <section className="space-y-0.5" data-testid="plan-col-new">
          {head("new", entry.to_plan ?? "")}
          {neu.map((r, i) => <PlanCell key={i} row={r} side="new" steps={steps} />)}
        </section>
      </div>
    );
  }
  const keptOld = old.filter((r) => r.kind === "kept");
  const keptNew = neu.filter((r) => r.kind === "kept");
  const gone = old.filter((r) => r.kind !== "kept");
  const added = neu.filter((r) => r.kind !== "kept");
  const rows: [PlanStepRow | undefined, PlanStepRow | undefined][] = [
    ...keptOld.map((r, i): [PlanStepRow, PlanStepRow | undefined] => [r, keptNew[i]]),
    ...Array.from({ length: Math.max(gone.length, added.length) }, (_, i): [PlanStepRow | undefined, PlanStepRow | undefined] => [gone[i], added[i]]),
  ];
  return (
    <div className="mt-2 grid grid-cols-2 gap-x-2 gap-y-0.5" data-testid="plan-columns" data-layout="columns">
      {head("old", entry.from_plan ?? "")}
      {head("new", entry.to_plan ?? "")}
      {rows.map(([l, r], i) => (
        <div key={i} className="contents" data-testid="plan-row">
          {l ? <PlanCell row={l} side="old" steps={steps} /> : <div aria-hidden />}
          {r ? <PlanCell row={r} side="new" steps={steps} /> : <div aria-hidden />}
        </div>
      ))}
    </div>
  );
}

/** One step of a plan column: its number and name, the feed's word for its
 *  state, and its parts folded until asked for (W2 = A). */
function PlanCell({
  row,
  side,
  steps,
}: {
  row: PlanStepRow;
  side: "old" | "new";
  steps: Map<number, ProjectionStep>;
}) {
  const [open, setOpen] = useState(false);
  const step = row.step_id != null ? steps.get(row.step_id) : undefined;
  const parts = step?.parts ?? [];
  const name = row.label ? `${row.label}: ${row.name}` : row.name;
  const sign = KIND_SIGN[row.kind];
  const line = (
    <>
      {parts.length > 0 &&
        (open ? (
          <ChevronDown className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
        ) : (
          <ChevronRight className="mt-px h-3 w-3 shrink-0" aria-hidden="true" />
        ))}
      {sign && (
        <span className={cn("shrink-0", row.kind === "added" ? "text-success" : "text-error")} aria-hidden="true">
          {sign}
        </span>
      )}
      <span className="min-w-0 flex-1 break-words">
        {name}
        {step && (
          <span className={cn("block", renderTone(toneRole(step.state.tone)).text)}>{step.state.word}</span>
        )}
      </span>
    </>
  );
  return (
    <div
      className={cn("min-w-0 rounded-sm border-l-2 py-0.5 pl-1.5 pr-1 text-3xs text-fg-muted", KIND_STYLE[row.kind])}
      data-side={side}
      data-kind={row.kind}
    >
      {parts.length > 0 ? (
        <button
          type="button"
          onClick={() => setOpen((o) => !o)}
          aria-expanded={open}
          className="flex w-full min-w-0 items-start gap-1 text-left hover:text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
        >
          {line}
        </button>
      ) : (
        <div className="flex min-w-0 items-start gap-1">{line}</div>
      )}
      {open && (
        <ul className="mt-0.5 space-y-0.5 pl-4">
          {parts.map((pt) => (
            <li key={pt.part_id} className="flex min-w-0 gap-1 text-tertiary">
              <span className="min-w-0 break-words">{pt.worker.role.name}</span>
              <span className="text-tertiary/60">·</span>
              <span className="shrink-0">{pt.state.word}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
