import { createContext, useContext, useEffect, useState, type Dispatch, type SetStateAction } from "react";
import type { QueryClient } from "@tanstack/react-query";

/**
 * A QUESTION'S DRAFT OUTLIVES ITS PLACE ON THE PAGE (owner 2026-10-15).
 *
 * The deck shows an open question docked under the Pipeline when it fits and
 * as a modal when it does not, and a resize can move it either way. Those are
 * two places in the tree, so the card mounts anew on every move — and every
 * input it held in `useState` was gone: the owner's typed note to the AI, a
 * chosen answer, an opened Details. He typed notes into exactly that card.
 *
 * So what the owner types or chooses in a question card lives in the deck's
 * draft for that question, keyed by the question, and a card mounted in the
 * other place reads it back. `useDraft` is `useState` with that one
 * difference; outside a deck (the process view, the plan-change overlay) there
 * is no draft and it IS `useState`. Transient state — a request in flight, an
 * error — stays plain state: it belongs to one attempt, not to the owner.
 */
export type QuestionDraft = Map<string, unknown>;

/** Held above the page, by the app's query client — the page-session store
 *  every task view already shares. Crossing the phone width swaps the shell's
 *  frame and mounts the whole task page anew (MEASURED: the deck came back
 *  folded and empty), so a draft held in the deck would die with it. Keyed by
 *  task and question; dropped when the question is answered. A WeakMap, so a
 *  client that goes (a test's) takes its drafts with it. */
const DRAFTS = new WeakMap<QueryClient, Map<string, QuestionDraft>>();

function draftsOf(client: QueryClient): Map<string, QuestionDraft> {
  let all = DRAFTS.get(client);
  if (!all) {
    all = new Map();
    DRAFTS.set(client, all);
  }
  return all;
}

export function draftFor(client: QueryClient, taskId: string, questionKey: string): QuestionDraft {
  const all = draftsOf(client);
  const id = `${taskId}\u0000${questionKey}`;
  let d = all.get(id);
  if (!d) {
    d = new Map();
    all.set(id, d);
  }
  return d;
}

export function dropDraft(client: QueryClient, taskId: string, questionKey: string): void {
  draftsOf(client).delete(`${taskId}\u0000${questionKey}`);
}

const DraftContext = createContext<QuestionDraft | null>(null);

export const QuestionDraftProvider = DraftContext.Provider;

export function useDraft<T>(field: string, initial: T | (() => T)): [T, Dispatch<SetStateAction<T>>] {
  const draft = useContext(DraftContext);
  const [value, setValue] = useState<T>(() =>
    draft?.has(field)
      ? (draft.get(field) as T)
      : typeof initial === "function"
        ? (initial as () => T)()
        : initial,
  );
  useEffect(() => {
    draft?.set(field, value);
  }, [draft, field, value]);
  return [value, setValue];
}
