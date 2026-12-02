/**
 * B8 (X01) — two screens answering the same question: one wins, the other is
 * told. Every snapshot carries `projection.answer_token`, the state this
 * screen shows; an owner verb on the task sends it back as
 * `X-Okuro-Answer-Token`, and the API refuses the answer (409, "Already
 * answered on another screen") when the run moved since. One place: the
 * cache watcher learns the token from every snapshot (poll or push), `api()`
 * adds the header — no answer button has to remember it.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { TaskSnapshot } from "@/types/api";

/** The answers the API checks (api/answer_guard.py); a stop is never stale. */
const GUARDED =
  /^\/api\/tasks\/([^/?#]+)\/(?:resume|retry|continue|approve|approve-batch|override-blocked-review|restore\/[^/?#]+|gates\/[^/?#]+\/resolve|phases\/[^/?#]+\/override-blocked-review|subtasks\/[^/?#]+\/timeout-cap-resolve|capability-gap\/accept|panel|discussion\/[^/?#]+\/proceed)(?:[?#].*)?$/;

const tokens = new Map<string, string>();

export function rememberAnswerToken(taskId: string, token: string | null | undefined): void {
  if (taskId && token) tokens.set(taskId, token);
}

export function forgetAnswerTokens(): void {
  tokens.clear();
}

export function answerTokenHeader(endpoint: string, method?: string): Record<string, string> {
  if ((method ?? "GET").toUpperCase() !== "POST") return {};
  const id = GUARDED.exec(endpoint)?.[1];
  const token = id ? tokens.get(decodeURIComponent(id)) : undefined;
  return token ? { "X-Okuro-Answer-Token": token } : {};
}

/** Learn the token from every task snapshot the cache receives. */
export function watchAnswerTokens(client: QueryClient): () => void {
  return client.getQueryCache().subscribe((event) => {
    const key = event.query.queryKey;
    if (key[0] !== "taskSnapshot" || typeof key[1] !== "string") return;
    const snap = event.query.state.data as TaskSnapshot | undefined;
    rememberAnswerToken(key[1], snap?.projection?.answer_token);
  });
}
