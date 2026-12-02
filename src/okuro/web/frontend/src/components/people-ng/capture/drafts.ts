/**
 * CAPTURE DRAFTS — the composer's unsent text, one per person, in memory only
 * (never persisted; a reload drops it).
 *
 *   kept      across a tab switch (the page unmounts an inactive tab) and
 *             across a 403 on save (the session ended while typing)
 *   cleared   on Lock and on session expiry: the owner purge tells this store
 *             why (`onOwnerPurge`, owner/session), and every reason but
 *             "write-refused" clears it (lead ruling 8d2974a9 (1), review M4)
 *
 * An external store, so a clear empties a panel that is still mounted.
 */

import { useCallback, useSyncExternalStore } from "react";
import { onOwnerPurge } from "../owner/session";
import { emptyDraft, type ComposerDraft } from "./words";
import type { ComposerKind } from "@/lib/people-ng-capture-api";

const DRAFTS = new Map<string, ComposerDraft>();
const listeners = new Set<() => void>();

function emit() {
  for (const l of listeners) l();
}

function subscribe(l: () => void) {
  listeners.add(l);
  return () => {
    listeners.delete(l);
  };
}

/** Drop every unsent composer draft (Lock, expiry). */
export function clearCaptureDrafts(): void {
  if (DRAFTS.size === 0) return;
  DRAFTS.clear();
  emit();
}

// Once, at module level: a Lock or an expiry drops the drafts; a refused save does not.
onOwnerPurge((why) => {
  if (why !== "write-refused") clearCaptureDrafts();
});

/**
 * One person's draft: the stored one, else a blank draft of `initialKind`.
 * A blank draft is not stored, so an untouched composer leaves nothing behind.
 */
export function useCaptureDraft(
  personId: string,
  initialKind: ComposerKind,
): [ComposerDraft, (next: ComposerDraft | ((d: ComposerDraft) => ComposerDraft)) => void] {
  const stored = useSyncExternalStore(
    subscribe,
    () => DRAFTS.get(personId),
    () => undefined,
  );
  const draft = stored ?? emptyDraft(initialKind);
  const setDraft = useCallback(
    (next: ComposerDraft | ((d: ComposerDraft) => ComposerDraft)) => {
      const blank = emptyDraft(initialKind);
      const current = DRAFTS.get(personId) ?? blank;
      const value = typeof next === "function" ? next(current) : next;
      // Only what differs from a blank draft is held (text, a picked kind or date).
      const isBlank = !value.text && value.kind === blank.kind && value.date === blank.date;
      if (isBlank) DRAFTS.delete(personId);
      else DRAFTS.set(personId, value);
      emit();
    },
    [personId, initialKind],
  );
  return [draft, setDraft];
}
