import { createContext, useContext, useEffect, useId, type ReactNode } from "react";
import { useDraft } from "@/components/task/question-draft";
import { ChevronDown, ChevronRight } from "lucide-react";

/** The deck listens: an opened "Details" may let the deck grow to the full
 *  viewport height (owner 2026-10-12, fb55aa4a). */
export const QuestionDetailsOpen = createContext<((open: boolean) => void) | null>(null);

/**
 * THE ONE "Details" DISCLOSURE of a question (owner 2026-10-12, fb55aa4a):
 * a question shows its headline, its options and the answer controls; why
 * now, the consequences, what it rests on, who may answer, the report and
 * the parts it is about sit behind it, closed until asked for. Every
 * question kind uses this one, so they open and close alike. Closed, its
 * content is not rendered at all.
 */
export function QuestionDetails({ children, className = "" }: { children: ReactNode; className?: string }) {
  // Opened or not is part of the question's draft: it survives the deck
  // moving the card between dock and modal (question-draft.tsx).
  const [open, setOpen] = useDraft("details", false);
  const id = useId();
  const tell = useContext(QuestionDetailsOpen);
  useEffect(() => {
    tell?.(open);
  }, [open, tell]);
  useEffect(() => () => tell?.(false), [tell]);
  return (
    <div className={`min-w-0 ${className}`} data-testid="question-details" data-open={open}>
      <button
        type="button"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((o) => !o)}
        className="inline-flex items-center gap-1 text-2xs text-fg-muted hover:text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50"
      >
        {open ? <ChevronDown className="h-3 w-3" aria-hidden /> : <ChevronRight className="h-3 w-3" aria-hidden />}
        Details
      </button>
      {open && (
        <div id={id} className="mt-1.5 min-w-0 space-y-1.5 break-words" data-testid="question-details-body">
          {children}
        </div>
      )}
    </div>
  );
}
