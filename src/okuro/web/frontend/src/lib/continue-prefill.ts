/**
 * Owner decision D2 = B (2026-10-12) — "Run it again with your answer" on a
 * question an AI put to the owner of a CLOSED one-off task opens the Continue
 * composer pre-filled with the answer. The two live in different parts of the
 * task page, so the card asks and the Continue bar of the same task listens.
 * Nothing is sent: the owner reads, edits and sends it themselves.
 */
export const CONTINUE_PREFILL = "okuro:continue-prefill";

export function requestContinuePrefill(taskId: string, text: string): void {
  window.dispatchEvent(new CustomEvent(CONTINUE_PREFILL, { detail: { taskId, text } }));
}

export function onContinuePrefill(taskId: string, fn: (text: string) => void): () => void {
  const handler = (e: Event) => {
    const d = (e as CustomEvent<{ taskId: string; text: string }>).detail;
    if (d && d.taskId === taskId) fn(d.text);
  };
  window.addEventListener(CONTINUE_PREFILL, handler);
  return () => window.removeEventListener(CONTINUE_PREFILL, handler);
}
