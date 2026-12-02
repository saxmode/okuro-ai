/**
 * ONE SLIDER ROW in the v1 look (SlidersPanel): left pole · 1–5 · right pole.
 *
 * What changed from v1 (spec r3 §3), and why each is visible:
 *   - unset selects NOTHING and says so — v1 showed 3, which looked like a value;
 *   - the role default is a faint SUGGESTION chip that one click adopts, never
 *     a silent seed;
 *   - the SOURCE chip (stated · your view · observed · v1 survey · v1 manual) and
 *     its date replace PRIOR / MODIFIED;
 *   - "What the AI does" shows the exact instruction the selected value sends;
 *   - "not active yet" marks a SET value whose pole has not passed the L1
 *     measurement. It stays settable; nothing is sent until it passes. Unset
 *     rows carry no badge (14 identical badges before the probe runs would be
 *     noise); their detail says when neither side is active.
 *
 * The name and chips sit on a line above the poles, not in the right column:
 * that column is ~93 px in the 448 px panel and v1's chips overflowed it.
 */

import { useId, useState } from "react";
import { ChevronRight, Loader2 } from "lucide-react";
import type { PoleStanding, SliderMeta, SliderState } from "@/lib/profile-v2-api";
import { cn } from "@/lib/utils";
import {
  HELD_BADGE,
  SOURCE_LABEL,
  TICKS,
  UNSET_TEXT,
  instructionFor,
  nextValue,
  poleOf,
  suggestionSourceText,
} from "./words";
// One date formatter for the leaf: "6 Jul", the year outside the current one (lead ruling, A).
import { listDate, stillTrueText } from "../person/dates";

const CHIP = "rounded-full border px-1.5 py-0.5 text-3xs case-label tracking-wider";

export function SliderRow({
  meta,
  state,
  active,
  measured,
  standing = null,
  pendingValue,
  saving,
  inherited = null,
  onSet,
}: {
  meta: SliderMeta;
  state: SliderState;
  /** The selected value's pole is measured and on (see words.isActive). */
  active: boolean;
  /** At least one pole of this slider is on — said on an unset row's detail. */
  measured: boolean;
  /** The allowlist standing of the governing value's pole, when the server says. */
  standing?: PoleStanding | null;
  /** A click in flight: shown as selected until the server answers. */
  pendingValue?: number | null;
  saving?: boolean;
  /**
   * On a HAT lens: the all-hats value this row falls back to while it has no
   * value of its own (the server merges 'all' under the hat for `effective`,
   * but returns the hat's own rows only).
   */
  inherited?: number | null;
  /** Set a value, or null to clear. */
  onSet: (value: number | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const current = pendingValue !== undefined ? pendingValue : state.value;
  // The owner's last interview "Still true", when newer than the value's own date.
  const stillTrue = stillTrueText(state.updated_at, state.confirmed_at, (d) => listDate(d));
  const fromAll = current == null && inherited != null;
  /** What this row sends: its own value, else the all-hats one. */
  const governing = current ?? inherited;
  const instruction = instructionFor(meta, governing);
  const suggestion = state.suggestion;
  const showSuggestion = suggestion != null && suggestion !== current;

  return (
    <div className="flex flex-col gap-1.5 rounded border border-border bg-surface p-2.5" data-testid={`slider-${meta.key}`}>
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <span className="text-xs font-medium text-fg">{meta.label}</span>
        {fromAll ? (
          <span className={cn(CHIP, "border-border text-fg-subtle")} title="Not set for this hat: the all-hats value applies">
            from all hats · {inherited}
          </span>
        ) : current == null ? (
          <span className="text-2xs text-fg-subtle">{UNSET_TEXT}</span>
        ) : state.source && pendingValue === undefined ? (
          <span
            className={cn(CHIP, "border-border bg-surface-subtle text-fg-subtle")}
            title={state.writer ? `Written by ${state.writer}` : undefined}
          >
            {SOURCE_LABEL[state.source]}
            {state.updated_at && ` · ${listDate(state.updated_at)}`}
            {stillTrue && ` · ${stillTrue}`}
          </span>
        ) : null}
        {saving && <Loader2 className="h-3 w-3 animate-spin text-fg-subtle" aria-label="Saving" />}
        <span className="flex-1" />
        {showSuggestion && (
          <button
            type="button"
            onClick={() => onSet(suggestion)}
            className={cn(CHIP, "border-dashed border-border text-fg-muted hover:bg-surface-elevated")}
            aria-label={`Adopt suggestion ${suggestion} for ${meta.label}`}
            title={state.suggestion_source ? `Suggested from ${suggestionSourceText(state.suggestion_source)} — click to adopt` : "Click to adopt"}
          >
            suggests {suggestion}
            {state.suggestion_source && ` · ${suggestionSourceText(state.suggestion_source)}`}
          </button>
        )}
        {/* Only a value with a pole can be held back; an unset row carries no badge. */}
        {poleOf(governing) && !active && (
          <span
            className={cn(CHIP, "border-border text-fg-muted")}
            title={meta.active_reason ?? "This instruction has not passed its measurement yet. The value is kept; nothing is sent until it passes."}
          >
            {HELD_BADGE[standing ?? "not_measured"]}
          </span>
        )}
      </div>

      <div className="grid grid-cols-[minmax(0,1fr)_auto_minmax(0,1fr)] items-center gap-3">
        <div className="text-right text-[11px] text-fg-muted">{meta.left}</div>
        <div className="flex items-center gap-1" role="group" aria-label={`${meta.label}: ${meta.left} to ${meta.right}`}>
          {TICKS.map((tick) => {
            const selected = current === tick;
            const suggested = suggestion === tick && !selected;
            const isInherited = fromAll && inherited === tick;
            return (
              <button
                key={tick}
                type="button"
                aria-pressed={selected}
                onClick={() => onSet(nextValue(current, tick))}
                className={cn(
                  "h-7 w-7 rounded text-[11px] font-medium transition-colors",
                  selected
                    ? "bg-accent text-accent-foreground"
                    : isInherited
                      ? "bg-accent-subtle text-fg hover:bg-surface-elevated"
                      : "bg-surface-subtle text-fg-muted hover:bg-surface-elevated",
                  suggested ? "ring-1 ring-inset ring-border" : null,
                )}
                title={
                  selected
                    ? `${tick} — selected; click again to clear`
                    : isInherited
                      ? `${tick} — from all hats; click to set it for this hat`
                      : `Set ${meta.label} to ${tick}`
                }
              >
                {tick}
              </button>
            );
          })}
        </div>
        <div className="min-w-0 text-[11px] text-fg-muted">{meta.right}</div>
      </div>

      <button
        type="button"
        aria-expanded={open}
        aria-controls={detailId}
        onClick={() => setOpen((o) => !o)}
        className="flex items-center gap-1 self-start text-2xs text-fg-subtle hover:text-fg"
      >
        <ChevronRight className={cn("h-3 w-3 transition-transform", open && "rotate-90")} aria-hidden />
        What the AI does
      </button>
      {open && (
        <div id={detailId} className="flex flex-col gap-1 rounded bg-surface-subtle px-2.5 py-2 text-2xs">
          {instruction ? (
            <>
              <p className="text-fg">
                {fromAll && <span className="text-fg-muted">From all hats: </span>}“{instruction}”
              </p>
              {!active && (
                <p className="text-fg-muted">
                  Not sent: {meta.active_reason ?? "this instruction has not passed its measurement"}.
                </p>
              )}
            </>
          ) : (
            <>
              <p className="text-fg-muted">
                {governing === 3 ? "3 is the middle: no instruction." : "No instruction."} The rules for everyone apply.
              </p>
              {!measured && (
                <p className="text-fg-muted">
                  Neither side is active yet — a value is kept, but nothing is sent until it passes its measurement.
                </p>
              )}
            </>
          )}
          {meta.check && <p className="text-fg-subtle">Checked by: {meta.check}</p>}
        </div>
      )}
    </div>
  );
}
