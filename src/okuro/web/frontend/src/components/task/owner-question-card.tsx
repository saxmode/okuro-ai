import { useState } from "react";
import { useDraft } from "@/components/task/question-draft";
import { useQueryClient } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { taskApi } from "@/lib/api";
import { requestContinuePrefill } from "@/lib/continue-prefill";
import { QuestionDetails } from "./question-details";
import { CardAnswers } from "./deck-answers";
import { MessageCircleQuestion, PenLine, Play, X } from "lucide-react";
import type { ProjectionQuestion } from "@/types/projection";

/**
 * A QUESTION A PART'S AI PUT TO YOU (owner decision A, 2026-10-12) — the
 * feed's `owner_question`, worded entirely by the feed: the question, why the
 * AI needs it, its options with the one it recommends, and room for your own
 * words. Only you answer it (the autopilot never does); the run does not wait
 * for it, and it stays open after the run ended.
 */
export function OwnerQuestionCard({
  taskId,
  question,
  onAnswered,
  partNames,
}: {
  taskId: string;
  question: ProjectionQuestion;
  onAnswered: () => void;
  /** Role names of the part that asked (never part numbers). */
  partNames?: string[];
}) {
  const qc = useQueryClient();
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  // What the owner typed lives in the question's draft (question-draft.tsx).
  const [words, setWords] = useDraft("owner.words", "");
  const [showWords, setShowWords] = useDraft("owner.showWords", question.options.length === 0);
  // D2 = B — a closed one-off task: the answer is recorded; the owner may
  // run the work again with it (Continue, pre-filled; nothing runs by itself).
  const [followUp, setFollowUp] = useState<string | null>(null);
  const rec = question.recommendation?.option_id ?? "";
  const effect = question.effect || question.options[0]?.consequence || "";

  const send = async (key: string, body: { option_id?: string; text?: string }) => {
    setPending(key);
    setError(null);
    try {
      const res = await taskApi.answerOwnerQuestion(taskId, question.id, body);
      if (res?.effect === "recorded" && res.follow_up) {
        setFollowUp(res.follow_up);
        return;
      }
      await done();
    } catch (e) {
      setError((e as Error).message ?? "Request failed");
    } finally {
      setPending(null);
    }
  };

  const done = async () => {
    await qc.invalidateQueries({ queryKey: ["taskSnapshot", taskId] });
    await qc.invalidateQueries({ queryKey: ["taskState", taskId] });
    onAnswered();
  };

  if (followUp !== null) {
    return (
      <div
        className="space-y-3 rounded border border-border bg-surface p-4"
        data-testid="owner-question-followup"
      >
        <div className="text-2xs case-label tracking-wider text-tertiary">Answer recorded</div>
        <p className="text-xs text-fg-muted">
          The task has ended. Your answer is kept with it; nothing runs until you start it.
        </p>
        {/* in the deck, these two are the card's Dock line (deck-answers.tsx) */}
        <CardAnswers answers={[
          { id: "not-now", label: "Not now", icon: X, onSelect: () => void done() },
          { id: "run-again", label: "Run it again with your answer", icon: Play, primary: true,
            onSelect: () => { requestContinuePrefill(taskId, followUp); void done(); } },
        ]} />
      </div>
    );
  }

  return (
    <div
      className="space-y-3 rounded border border-warning/50 bg-warning-subtle/40 p-4"
      data-testid="owner-question-card"
    >
      <div className="text-2xs case-label tracking-wider text-warning">The AI asks you</div>
      <p className="text-sm font-medium text-fg">{question.subject}</p>
      {/* The options (the AI's recommended one the main answer) and "your own words": in the deck the
          card's Dock line, elsewhere its own buttons (deck-answers.tsx). */}
      <div data-testid="owner-question-options">
        <CardAnswers answers={[
          ...(showWords ? [] : [{ id: "own-words", label: "Answer in your own words", icon: PenLine,
            onSelect: () => setShowWords(true) }]),
          ...question.options.map((o) => ({
            id: `option:${o.option_id}`, label: o.label, icon: MessageCircleQuestion, chip: true,
            primary: o.option_id === rec, disabled: pending !== null, busy: pending === o.option_id,
            onSelect: () => void send(o.option_id, { option_id: o.option_id, text: words.trim() || undefined }),
          })),
        ]} />
      </div>
      {showWords ? (
        <div className="space-y-1.5">
          <label className="text-3xs case-label tracking-wider text-tertiary" htmlFor={`oq-${question.id}`}>
            {question.free_answer_label || "Your own words"}
          </label>
          <textarea
            id={`oq-${question.id}`}
            value={words}
            onChange={(e) => setWords(e.target.value)}
            rows={2}
            className="w-full rounded border border-border bg-surface p-2 text-2xs text-fg"
          />
          <Button
            size="sm"
            variant={question.options.length ? "outline" : "default"}
            disabled={pending !== null || words.trim().length === 0}
            onClick={() => send("words", { text: words.trim() })}
          >
            {pending === "words" ? "Sending…" : "Send your answer"}
          </Button>
        </div>
      ) : null}
      {/* Owner 2026-10-12 (fb55aa4a): why the AI asks, who asked and what an
          answer does sit behind the one Details disclosure. */}
      <QuestionDetails>
        {question.why_now && <p className="text-xs text-fg-muted">{question.why_now}</p>}
        {partNames && partNames.length > 0 && (
          <p className="text-3xs text-tertiary">Asked by: {partNames.join(", ")}</p>
        )}
        <ul className="space-y-0.5 text-3xs text-tertiary">
          {effect && <li>What happens: <span className="text-fg-muted">{effect}</span></li>}
          {question.recommendation && (
            <li>
              The AI suggests: <span className="text-fg-muted">{question.recommendation.label}</span>
            </li>
          )}
          <li>{question.who_may_answer.text}</li>
        </ul>
      </QuestionDetails>
      {error && <p className="text-3xs text-error">{error}</p>}
    </div>
  );
}
