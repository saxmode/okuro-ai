// SPDX-License-Identifier: Apache-2.0
/**
 * THE COMPACT TOOL CALL — one line per call, one fold per run.
 *
 * LINE ANATOMY (left to right, one text-xs row — py-1 around one line, 28px at
 * the standard desktop rung):
 *   status dot · human label · argument summary (truncates) · duration · chevron
 * The dot is the status vocabulary's tone (running = accent and pulsing,
 * done = success, waiting = warning, denied/error = error), never colour alone:
 * the row's accessible name says the state in words.
 *
 * A RUN (consecutive calls no text interrupts, `lib/tool-run.ts`) draws one
 * header line — "6 tools · 2.1 s" and the labels it called — over its lines,
 * open while something needs the eye and folded when it is done. A run of ONE
 * call is just that call's line.
 *
 * WHAT STAYS LOUD: a call waiting at the gate renders as the ApprovalCard —
 * compact, warning-edged, keyboard-actionable (A / D / E once it has focus) —
 * and a failed call keeps its run open with the error in the line's colour.
 * DECIDING IS INSTANT: the card leaves on the click / key (optimistic,
 * `applyLocalDecisions`) and the line says "approved — running" or "Denied";
 * it only comes back, with the reason, when the decision never reached okuro.
 * The live argument growth (`tool_input_delta`) shows under a running line and
 * goes away the moment the call starts.
 */
import { useId, useMemo, useState, type KeyboardEvent } from "react";
import { ChevronRight } from "lucide-react";
import { cn } from "@/lib/utils";
import { TONE_DOT } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import {
  argSummary,
  defaultRunOpen,
  formatDuration,
  isDrafting,
  isFailed,
  summarizeRun,
  toolLabel,
} from "@/lib/tool-run";
import { MadeResultBlock, parseMadeResult } from "@/components/chat/made-result";
import {
  ApprovalButtons,
  ApprovalEditor,
  LiveArgs,
  OutsideServerBadge,
  STATE_LABEL,
  ToolResultBody,
} from "@/components/inline/tool-card";
import { outsideServerOf, useApproval, type OnDecide } from "@/components/inline/tool-call-state";
import type { ToolCard } from "@/types/inline";

/** The line: one text-xs row on the 4px grid (py-1 around one text-xs line). */
const ROW =
  "group flex w-full min-w-0 items-center gap-2 rounded-sm px-1.5 py-1 text-left text-xs hover:bg-surface-subtle";
/** What opens under a line, indented past the dot. */
const DETAIL = "mb-1 ml-3.5 rounded-sm border border-border-subtle bg-surface-subtle px-2 py-1.5";
/** A one-glance strip under a line (live arguments, the error). */
const DETAIL_LIVE = "mb-1 ml-3.5 px-1.5";

function StatusDot({ state, live }: { state: ToolCard["state"]; live?: boolean }) {
  return (
    <span
      aria-hidden
      data-testid="tool-dot"
      className={cn(
        "size-1.5 shrink-0 rounded-full",
        TONE_DOT[roleOf(state)],
        live && "motion-safe:animate-pulse",
      )}
    />
  );
}

/** One run of consecutive calls. */
export function ToolRun({
  cards,
  onDecide,
  approvalsElsewhere = false,
}: {
  cards: ToolCard[];
  onDecide: OnDecide;
  /** The calm chat asks in its consent dock: a waiting call is a plain line here. */
  approvalsElsewhere?: boolean;
}) {
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const summary = useMemo(() => summarizeRun(cards), [cards]);
  const bodyId = useId();
  if (cards.length === 1) {
    const only = cards[0]!;
    return (
      <div data-testid="tool-run" data-count={1}>
        <ToolItem card={only} onDecide={onDecide} approvalsElsewhere={approvalsElsewhere} />
      </div>
    );
  }
  const open = userOpen ?? defaultRunOpen(cards);
  const duration = formatDuration(summary.durationMs);
  const live = summary.running > 0;
  return (
    <div data-testid="tool-run" data-count={cards.length} data-open={open ? "" : undefined}>
      <button
        type="button"
        className={ROW}
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => setUserOpen(!open)}
        data-testid="tool-run-header"
      >
        <StatusDot state={summary.state} live={live} />
        <span className="shrink-0 font-medium text-fg">
          {summary.count} tools
        </span>
        <span className="min-w-0 flex-1 truncate text-tertiary">
          {summary.labels.join(" · ")}
        </span>
        {summary.failed > 0 ? (
          <span className="shrink-0 text-error">{summary.failed} failed</span>
        ) : null}
        {summary.pending > 0 ? (
          <span className="shrink-0 text-warning">needs approval</span>
        ) : null}
        {duration ? <span className="shrink-0 tabular-nums text-tertiary">{duration}</span> : null}
        <ChevronRight
          aria-hidden
          className={cn(
            "size-3 shrink-0 text-tertiary motion-safe:transition-transform",
            open && "rotate-90",
          )}
        />
      </button>
      {open ? (
        <div id={bodyId} className="ml-1 border-l border-border-subtle pl-2">
          {cards.map((c) => (
            <ToolItem key={c.call_id} card={c} onDecide={onDecide} approvalsElsewhere={approvalsElsewhere} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

function ToolItem({
  card,
  onDecide,
  approvalsElsewhere = false,
}: {
  card: ToolCard;
  onDecide: OnDecide;
  approvalsElsewhere?: boolean;
}) {
  if (card.state === "pending-approval" && !approvalsElsewhere) return <ApprovalCard card={card} onDecide={onDecide} />;
  return <ToolLine card={card} />;
}

/** One call, one line; a click opens its arguments and result. */
export function ToolLine({ card }: { card: ToolCard }) {
  const [open, setOpen] = useState(false);
  const drafting = isDrafting(card);
  const failed = isFailed(card);
  const label = toolLabel(card.tool_name);
  const summary = drafting ? "writing…" : argSummary(card.args);
  const made = useMemo(() => parseMadeResult(card.result), [card.result]);
  const outside = outsideServerOf(card);
  const detailId = useId();
  const duration = formatDuration(card.duration_ms);
  // An ASKED call keeps its decision on the line: "approved — running" until
  // it ends (denied reads as the failed state below).
  const decided = card.decision === "approved" && card.state === "running";
  const stateWords = decided ? "Approved — running" : STATE_LABEL[card.state];
  return (
    <div
      data-testid="tool-line"
      data-call-id={card.call_id}
      data-state={card.state}
    >
      <button
        type="button"
        className={ROW}
        aria-expanded={open}
        aria-controls={detailId}
        aria-label={`${label}${summary ? ` — ${summary}` : ""}: ${stateWords}`}
        title={card.tool_name}
        onClick={() => setOpen((o) => !o)}
      >
        <StatusDot state={card.state} live={card.state === "running" || drafting} />
        <span className={cn("shrink-0 font-medium", failed ? "text-error" : "text-fg")}>{label}</span>
        <span className="min-w-0 flex-1 truncate text-tertiary">{summary}</span>
        {outside ? <OutsideServerBadge server={outside} /> : null}
        {failed ? <span className="shrink-0 text-error">{STATE_LABEL[card.state]}</span> : null}
        {decided ? (
          <span className="shrink-0 text-tertiary" data-testid="tool-line-decision">
            approved — running
          </span>
        ) : null}
        {duration ? <span className="shrink-0 tabular-nums text-tertiary">{duration}</span> : null}
        <ChevronRight
          aria-hidden
          className={cn(
            "size-3 shrink-0 text-tertiary opacity-0 group-hover:opacity-100 group-focus-visible:opacity-100 motion-safe:transition-transform",
            open && "rotate-90 opacity-100",
          )}
        />
      </button>
      {drafting ? <LiveArgs card={card} className={cn(DETAIL_LIVE, "max-h-16")} /> : null}
      {made ? (
        <div className={DETAIL}>
          <MadeResultBlock result={made} args={card.args} />
        </div>
      ) : null}
      {failed && card.error && !open ? (
        <p className={cn(DETAIL_LIVE, "truncate text-3xs text-error")} title={card.error}>
          {card.error}
        </p>
      ) : null}
      {open ? (
        <div id={detailId} className={cn(DETAIL, "space-y-2")} data-testid="tool-line-detail">
          <p className="text-3xs text-tertiary">
            {card.tier}
            {duration ? ` · ${duration}` : ""}
            {" · "}
            <span className="font-mono">{card.tool_name}</span>
          </p>
          {!drafting ? (
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words font-mono text-3xs text-fg-muted">
              {JSON.stringify(card.args, null, 2)}
            </pre>
          ) : null}
          <ToolResultBody card={card} />
        </div>
      ) : null}
    </div>
  );
}

/**
 * A call waiting at the gate. Compact, never folded, never off-screen behind a
 * run's fold. Keyboard: Tab reaches it; with the card focused A approves,
 * D denies, E edits the arguments. It never takes focus by itself — somebody
 * typing in the composer keeps typing.
 */
export function ApprovalCard({ card, onDecide }: { card: ToolCard; onDecide: OnDecide }) {
  const approval = useApproval(card, onDecide);
  const label = toolLabel(card.tool_name);
  const outside = outsideServerOf(card);
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (approval.editing || approval.busy) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const t = e.target as HTMLElement;
    if (t.tagName === "TEXTAREA" || t.tagName === "INPUT") return;
    const k = e.key.toLowerCase();
    if (k === "a") {
      e.preventDefault();
      void approval.fire("approve");
    } else if (k === "d") {
      e.preventDefault();
      void approval.fire("deny");
    } else if (k === "e") {
      e.preventDefault();
      approval.startEdit();
    }
  };
  return (
    <div
      role="group"
      tabIndex={0}
      aria-label={`Approval needed: ${label}. A approves, D denies, E edits the arguments.`}
      aria-keyshortcuts="A D E"
      onKeyDown={onKeyDown}
      data-testid="tool-approval"
      data-call-id={card.call_id}
      data-state={card.state}
      className="my-1 space-y-2 rounded-md border border-warning bg-warning-subtle/30 px-2 py-2"
    >
      <div className="flex items-center gap-2 text-xs">
        <StatusDot state={card.state} />
        <span className="shrink-0 font-medium text-fg">{label}</span>
        <span className="min-w-0 flex-1 truncate text-tertiary">{argSummary(card.args)}</span>
        {outside ? <OutsideServerBadge server={outside} /> : null}
        <span className="shrink-0 text-3xs text-warning">{card.tier}</span>
      </div>
      {card.approval_error ? (
        <p className="text-3xs text-error" role="alert" data-testid="tool-approval-error">
          {card.approval_error}
        </p>
      ) : null}
      {approval.editing ? (
        <ApprovalEditor approval={approval} />
      ) : (
        <>
          <pre className="max-h-16 overflow-auto whitespace-pre-wrap break-words font-mono text-3xs text-fg-muted">
            {JSON.stringify(card.args, null, 2)}
          </pre>
          <ApprovalButtons approval={approval} keys />
        </>
      )}
      <span className="sr-only" aria-live="polite">
        {`${label} is waiting for your approval.`}
      </span>
    </div>
  );
}
