// SPDX-License-Identifier: Apache-2.0
/**
 * THE CALM CHAT'S TOOL SURFACES (owner pick 2026-11-05: option A — the
 * conversation is the centre, the machine the periphery).
 *
 *   CalmRun      a finished run is ONE footnote under the answer — "Read 3
 *                notes · wrote 1 note · details"; a running one is one quiet
 *                present-tense line ("Reading your notes…"). `details` opens
 *                today's tool lines unchanged. A run of okuro's own
 *                housekeeping (bootstrap, tool search) shows nothing unless
 *                it failed.
 *   ConsentDock  a call waiting for the user is ONE sentence docked above the
 *                composer — "Delete a note? It can't be restored." Its answers
 *                are the session Dock's line AT the sentence (element mode, owner
 *                2026-11-27): Details · Change the arguments · Not now · Allow;
 *                with the sentence focused A allows, D says not now, E edits the
 *                arguments (the approval card's keys). Same decision path as the
 *                approval card (`useApproval`), so the gate sees the same answers.
 */
import { useId, useMemo, useState, type KeyboardEvent } from "react";
import { Braces, Check, SquarePen, X } from "lucide-react";
import type { DockItem } from "@/components/ui/dock";
import { ToolRun } from "@/components/inline/tool-line";
import { ApprovalEditor } from "@/components/inline/tool-card";
import { useApproval, type OnDecide } from "@/components/inline/tool-call-state";
import { useSessionDockItems } from "@/components/inline/session-dock";
import { isFailed } from "@/lib/tool-run";
import { askPhrase, isProtocolTool, nowPhrase, runPhrase } from "@/lib/tool-phrase";
import type { ToolCard } from "@/types/inline";

const LINK =
  "underline decoration-border underline-offset-2 hover:text-fg hover:decoration-fg-muted focus-visible:text-fg";

export function CalmRun({ cards, onDecide }: { cards: ToolCard[]; onDecide: OnDecide }) {
  const [open, setOpen] = useState(false);
  const bodyId = useId();
  const visible = useMemo(() => cards.filter((c) => !isProtocolTool(c.tool_name)), [cards]);
  // A "not now" is the user's answer, not a failure: only errors count here.
  const failed = cards.filter((c) => isFailed(c) && c.state !== "denied").length;
  const running = cards.find((c) => c.state === "running" || c.args_text !== undefined);
  const waiting = cards.some((c) => c.state === "pending-approval");

  // Housekeeping only, nothing wrong: the person never needs to read it.
  if (!visible.length && !failed) return null;

  const phrase = running
    ? nowPhrase(running)
    : waiting
      ? "Waiting for your answer below"
      : runPhrase(cards) || (failed ? "" : "Done");
  return (
    <div data-testid="calm-run" data-count={cards.length} className="px-1.5">
      <p className="flex flex-wrap items-center gap-x-1.5 text-3xs text-tertiary">
        {running ? (
          <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-tertiary motion-safe:animate-pulse" />
        ) : null}
        {phrase ? <span>{phrase}</span> : null}
        {failed ? (
          <span className="text-error">
            {phrase ? "· " : ""}
            {failed === 1 ? "one tool didn't work" : `${failed} tools didn't work`}
          </span>
        ) : null}
        <span aria-hidden>·</span>
        <button
          type="button"
          className={LINK}
          aria-expanded={open}
          aria-controls={bodyId}
          onClick={() => setOpen(!open)}
          data-testid="calm-run-details"
        >
          {open ? "hide" : "details"}
        </button>
      </p>
      {open ? (
        <div id={bodyId} className="mt-1">
          <ToolRun cards={cards} onDecide={onDecide} approvalsElsewhere />
        </div>
      ) : null}
    </div>
  );
}

/** The session Dock's key for the call waiting on the person (the host flies the bar to it). */
export const askKey = (callId: string) => `ask:${callId}`;

export function ConsentDock({ card, onDecide }: { card: ToolCard; onDecide: OnDecide }) {
  const approval = useApproval(card, onDecide);
  const [details, setDetails] = useState(false);
  const busy = !!approval.busy;
  const member = "ui:chat.consent";
  // the answers, for the session's Dock at this sentence; editing the arguments is a form of its own
  const items: DockItem[] = approval.editing ? [] : [
    { id: "ask:details", icon: Braces, label: details ? "Hide the details" : "Details — what okuro will send", active: details,
      member, disabled: busy, onSelect: () => setDetails((d) => !d) },
    { id: "ask:edit", icon: SquarePen, label: "Change the arguments — E", member, fold: true, disabled: busy,
      onSelect: () => { setDetails(false); approval.startEdit(); } },
    { id: "ask:deny", icon: X, label: "Not now — D", member, busy: approval.busy === "deny",
      onSelect: () => void approval.fire("deny") },
    { id: "ask:allow", icon: Check, label: "Allow — A", primary: true, member, busy: approval.busy === "approve",
      onSelect: () => void approval.fire("approve") },
  ];
  useSessionDockItems(approval.editing ? null : askKey(card.call_id), items);
  // the approval card's keys, kept: with the sentence focused A allows, D says not now, E edits
  const onKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (approval.editing || busy) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const t = e.target as HTMLElement;
    if (t.tagName === "TEXTAREA" || t.tagName === "INPUT") return;
    const k = e.key.toLowerCase();
    if (k === "a") { e.preventDefault(); void approval.fire("approve"); }
    else if (k === "d") { e.preventDefault(); void approval.fire("deny"); }
    else if (k === "e") { e.preventDefault(); setDetails(false); approval.startEdit(); }
  };
  return (
    <div
      role="group"
      tabIndex={0}
      aria-label={`${askPhrase(card)} A allows, D says not now, E changes the arguments.`}
      aria-keyshortcuts="A D E"
      onKeyDown={onKeyDown}
      data-testid="consent-dock"
      data-call-id={card.call_id}
      data-dock-ask={card.call_id}
      className="mb-2 rounded-sm border-t border-border pt-3 text-xs focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
    >
      <p className="flex items-center gap-2 text-fg">
        <span aria-hidden className="size-1.5 shrink-0 rounded-full bg-warning" />
        <span className="min-w-0">{askPhrase(card)}</span>
      </p>
      {card.approval_error ? (
        <p className="mt-2 text-3xs text-error" role="alert">
          {card.approval_error}
        </p>
      ) : null}
      {approval.editing ? (
        <div className="mt-2">
          <ApprovalEditor approval={approval} />
        </div>
      ) : null}
      {details && !approval.editing ? (
        <pre className="mt-2 max-h-24 overflow-auto whitespace-pre-wrap break-words font-mono text-3xs text-fg-muted" data-testid="consent-details">
          {JSON.stringify(card.args, null, 2)}
        </pre>
      ) : null}
    </div>
  );
}
