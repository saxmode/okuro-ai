import { hasDiff } from "@/lib/replan";
import type { ReplanView } from "@/types/api";

/**
 * Re-plan primitive — THE DIFF: what a plan change removes, adds and does to
 * your questions, and the finding it rests on. Shown inside the plan-change
 * question (process gate). Everything here is the server's own account
 * (snapshot `replans`); nothing is re-derived. The Pipeline's plan card is
 * the feed's (plan-change-card.tsx, O-B = B).
 */
export function ReplanDiff({ view }: { view: ReplanView }) {
  return (
    <div className="space-y-3 text-xs" data-testid="replan-diff">
      <section>
        <h4 className="text-3xs font-semibold case-label tracking-wider text-fg-muted">Why</h4>
        <p className="mt-1 text-fg">{view.reason}</p>
        {view.consequence && (
          <p className="mt-1 text-fg" data-testid="replan-consequence">
            What this changes: {view.consequence}
          </p>
        )}
        {view.finding && view.finding !== view.reason && (
          <blockquote
            className="mt-1 border-l-2 border-accent/60 pl-2 text-fg-muted"
            data-testid="replan-finding"
          >
            “{view.finding}”
            {view.from_subtask && (
              <span className="ml-1 text-tertiary">— step {view.from_subtask}</span>
            )}
          </blockquote>
        )}
      </section>

      {hasDiff(view) && (
        <>
          <DiffList
            title="Removed — not started yet"
            empty="nothing"
            items={view.removed.map((r) => ({ id: r.id, text: r.description }))}
            tone="text-error"
            sign="−"
          />
          <DiffList
            title="Added"
            empty="nothing"
            items={view.added.map((a) => ({ id: a.id, text: a.description }))}
            tone="text-success"
            sign="+"
          />
          <section data-testid="replan-gates">
            <h4 className="text-3xs font-semibold case-label tracking-wider text-fg-muted">
              Your questions
            </h4>
            <ul className="mt-1 space-y-0.5">
              {view.gates.kept.map((g) => (
                <li key={`k-${g}`} className="text-fg-muted">
                  <span className="text-fg">kept</span> · {g}
                </li>
              ))}
              {view.gates.added.map((g) => (
                <li key={`a-${g}`} className="text-fg-muted">
                  <span className="text-success">added</span> · {g}
                </li>
              ))}
              {view.gates.removed.map((g) => (
                <li key={`r-${g}`} className="text-fg-muted">
                  <span className="text-warning">no longer asked</span> · {g}
                </li>
              ))}
              {view.gates.kept.length + view.gates.added.length + view.gates.removed.length === 0 && (
                <li className="text-tertiary">no change</li>
              )}
            </ul>
          </section>
        </>
      )}
    </div>
  );
}

function DiffList({
  title,
  items,
  empty,
  tone,
  sign,
}: {
  title: string;
  items: { id: string; text: string }[];
  empty: string;
  tone: string;
  sign: string;
}) {
  return (
    <section>
      <h4 className="text-3xs font-semibold case-label tracking-wider text-fg-muted">{title}</h4>
      {items.length === 0 ? (
        <p className="mt-1 text-tertiary">{empty}</p>
      ) : (
        <ul className="mt-1 space-y-0.5">
          {items.map((it) => (
            <li key={it.id} className="flex gap-1.5">
              <span className={tone} aria-hidden>
                {sign}
              </span>
              <span className="font-mono text-tertiary">{it.id}</span>
              <span className="text-fg-muted">{it.text}</span>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
