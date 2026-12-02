// SPDX-License-Identifier: Apache-2.0
import { forwardRef, useCallback, useImperativeHandle, useRef } from "react";
import { Wrench } from "lucide-react";
import { ToolCallCard } from "@/components/inline/tool-card";
import type { ApprovalDecision, ToolCard } from "@/types/inline";

const COLLAPSE_AFTER = 5;

export interface ToolCardStackHandle {
  scrollTo: (call_id: string) => void;
}

interface ToolCardStackProps {
  cards: ToolCard[];
  onDecide: (
    call_id: string,
    decision: ApprovalDecision,
    edited_args?: Record<string, unknown>,
  ) => Promise<void>;
}

/**
 * Stack of tool-call cards. Cards older than the latest five are collapsed by
 * default to keep the column scannable.
 *
 * THE CARD ITSELF LIVES IN ``tool-card.tsx`` — this file is only the LIST: the
 * collapse-old-cards policy and a scroll handle. The chat and the Solve
 * slide-over render the same ``ToolCallCard`` inline in the transcript now
 * (``transcript.tsx``); the stack stays a valid host for a side-column layout
 * and shares the card rather than owning a second copy of it.
 *
 * IT FILLS ITS PARENT AND DOES NOT CHOOSE ITS OWN WIDTH. Whether this is a
 * column or a drawer, and how wide, is the HOST's decision, made against the
 * host's own width.
 */
export const ToolCardStack = forwardRef<ToolCardStackHandle, ToolCardStackProps>(
  function ToolCardStack({ cards, onDecide }, ref) {
    const rowsRef = useRef<Map<string, HTMLDivElement>>(new Map());
    useImperativeHandle(
      ref,
      () => ({
        scrollTo: (call_id) => {
          const el = rowsRef.current.get(call_id);
          el?.scrollIntoView({ block: "nearest", behavior: "smooth" });
        },
      }),
      [],
    );

    const setRowRef = useCallback(
      (call_id: string) => (el: HTMLDivElement | null) => {
        if (el) rowsRef.current.set(call_id, el);
        else rowsRef.current.delete(call_id);
      },
      [],
    );

    if (cards.length === 0) {
      return (
        <aside className="flex h-full w-full border-l border-border-subtle bg-surface-subtle px-6 py-6 text-xs text-tertiary">
          <div className="mx-auto max-w-xs text-center">
            <Wrench className="mx-auto mb-3 h-6 w-6 opacity-40" aria-hidden />
            No tool calls yet. When the assistant invokes a tool it will
            appear here.
          </div>
        </aside>
      );
    }

    return (
      <aside className="flex h-full w-full min-w-0 flex-col border-l border-border-subtle bg-surface-subtle">
        <div className="border-b border-border-subtle px-6 py-3 text-3xs uppercase tracking-widest text-tertiary">
          Tool calls · {cards.length}
        </div>
        <div className="flex-1 overflow-y-auto px-4 py-4 space-y-3">
          {cards.map((card, idx) => {
            const collapsibleDefault =
              idx < cards.length - COLLAPSE_AFTER &&
              card.state !== "pending-approval";
            return (
              <ToolCallCard
                key={card.call_id}
                card={card}
                onDecide={onDecide}
                defaultCollapsed={collapsibleDefault}
                ref={setRowRef(card.call_id)}
              />
            );
          })}
        </div>
      </aside>
    );
  },
);
