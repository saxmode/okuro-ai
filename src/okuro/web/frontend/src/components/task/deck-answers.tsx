// <!-- AGENT_HEADER
// role: code
// purpose: A QUESTION CARD'S ANSWERS ARE ITS DOCK LINE (triage, owner Q1 A, 2026-11-27). A card in the
//   question deck hands its answers (Approve · Skip · Reject, a question's options, Extend + retry …)
//   to the deck, which shows them in the one Dock at the picked card — primary = the main answer.
//   Outside a deck (a card rendered on its own: the snapshot-only page, a test) nobody hosts them and
//   the card draws them as its own buttons, so an answer is never unreachable. Form controls (a note
//   field and its Send) stay in the card (Q2).
// index: CardAnswer | DeckAnswersHost | DeckAnswers | useCardAnswers | CardAnswers
// AGENT_HEADER_END -->
import { createContext, useContext, useLayoutEffect } from "react";
import type { LucideIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";

export interface CardAnswer {
  /** stable across renders — the Dock item's id */
  id: string;
  /** the answer in words: the Dock item's name, the inline button's text */
  label: string;
  icon: LucideIcon;
  /** the main answer: rightmost in the Dock, the filled button inline */
  primary?: boolean;
  disabled?: boolean;
  /** this answer is being sent: a spinner in the Dock, "…" inline */
  busy?: boolean;
  /** words instead of the icon in the Dock (a question's own options) */
  chip?: boolean;
  /** the inline button's look when no deck hosts the answers */
  variant?: "default" | "outline" | "secondary" | "destructive";
  /** the inline button's test id (tests that render a card on its own) */
  testId?: string;
  onSelect(): void;
}

export interface DeckAnswersHost { set(answers: CardAnswer[]): void }

/** Provided by the deck around the card it shows; absent elsewhere. */
export const DeckAnswers = createContext<DeckAnswersHost | null>(null);

/** Hands a card's answers to the deck. True when the deck hosts them (the card draws no buttons). */
export function useCardAnswers(answers: CardAnswer[]): boolean {
  const host = useContext(DeckAnswers);
  // every render: the answers carry the card's current state (pending, disabled)
  useLayoutEffect(() => { host?.set(answers); });
  return !!host;
}

/** A card's answer row: in the deck its Dock line (nothing drawn here), elsewhere its own buttons. */
export function CardAnswers({ answers, className = "flex flex-wrap gap-2" }: { answers: CardAnswer[]; className?: string }) {
  const hosted = useCardAnswers(answers);
  // CO-PRESENCE: the answers okuro can point at, as one group (the same id the deck's Dock line has)
  const { ref: coAnswers } = useCopresenceTarget("ui:task.question-answers", "Question answers");
  if (hosted || !answers.length) return null;
  return (
    <div ref={coAnswers} data-okuro-members="button" className={className}>
      {answers.map((a) => (
        <Button key={a.id} size="sm" variant={a.variant ?? (a.primary ? "default" : "outline")}
          disabled={a.disabled || a.busy} onClick={a.onSelect} data-testid={a.testId}
          className={a.chip ? "h-auto min-h-8 max-w-full whitespace-normal py-1.5 text-left" : undefined}>
          {a.busy ? "…" : a.label}
        </Button>
      ))}
    </div>
  );
}
