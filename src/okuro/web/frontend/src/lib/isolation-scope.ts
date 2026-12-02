// <!-- AGENT_HEADER
// role: code
// purpose: The isolated scope (okuro.extensions) this page's PRODUCE state
//   belongs to — isolation-carryover class fix, 2026-11-01. Measured live: an isolated
//   session ended (Lock, or a service restart the page never saw) while the Make box
//   still held the isolation's words, and its next save landed them in normal okuro.
//   The server says the scope (GET /api/extensions/ui `scope`, or the
//   X-Okuro-Scope header of a write it refused); `api()` stamps every write
//   with the scope the page knows, and the server refuses a write whose stamp
//   is not the scope it runs in. A CHANGE of scope — never the first answer —
//   bumps the epoch and tells every listener at once, before anything of the
//   new scope renders: PRODUCE remounts under the new epoch (nothing typed or
//   read in the old scope stays), cached reads are reset, savers drop what
//   they hold. Unknown (null) until the first answer: no stamp is sent.
// index: SCOPE_HEADER | UNSCOPED | scopeNow | noteScope | scopeHeader | onScopeChange
//   | useScopeEpoch | forgetScope
// AGENT_HEADER_END -->
import { useEffect, useSyncExternalStore } from "react";
import type { QueryClient } from "@tanstack/react-query";

/** The stamp a write carries, and the header a refused write names the running scope in. */
export const SCOPE_HEADER = "X-Okuro-Scope";
/** The scope of normal okuro (no isolation). */
export const UNSCOPED = "none";

let known: string | null = null;
let epoch = 0;
const listeners = new Set<() => void>();

/** The scope the page's state belongs to; null = not known yet. */
export function scopeNow(): string | null {
  return known;
}

/** What the server says the page's requests run in. */
export function noteScope(name: string | null | undefined): void {
  const next = name || UNSCOPED;
  if (next === known) return;
  const changed = known !== null;
  known = next;
  if (!changed) return; // the first answer: everything on the page was read in it
  epoch += 1;
  for (const fn of [...listeners]) fn();
}

/** The stamp for one request: writes only, once the scope is known. */
export function scopeHeader(method?: string): Record<string, string> {
  if (known === null || (method ?? "GET").toUpperCase() === "GET") return {};
  return { [SCOPE_HEADER]: known };
}

/** `fn` runs on every change of scope, synchronously; returns the unsubscribe. */
export function onScopeChange(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

/** A new number on every change of scope — PRODUCE keys its sections with it.
 *  With `client`, a change also resets every cached read (the extensions'
 *  own excepted), so nothing read in the old scope shows in the new one. */
export function useScopeEpoch(client?: QueryClient): number {
  useEffect(() => {
    if (!client) return undefined;
    return onScopeChange(() => {
      void client.resetQueries({ predicate: (q) => q.queryKey[0] !== "extensions" });
    });
  }, [client]);
  return useSyncExternalStore(onScopeChange, () => epoch);
}

/** Test seam: back to "not known yet". */
export function forgetScope(): void {
  known = null;
  epoch = 0;
}
