// SPDX-License-Identifier: Apache-2.0
// <!-- AGENT_HEADER
// role: code
// purpose: THE CHAT'S ELEMENTS FOR THE ONE DOCK (element mode, owner 2026-11-27): a message, a
//   Made result, the call waiting for an answer each OWN their functions; the session view that
//   hosts them owns the one Dock. An element says what it offers with useSessionDockItems(key,
//   items) — keyed like its data-dock-key — and the host reads the picked key's line at render
//   and calls the element's LATEST function at press time (never a stale closure). An element
//   outside a host (a unit test rendering the transcript alone) offers nothing and shows nothing.
// index: SessionDockRegistry | SessionDockContext | useSessionDockRegistry | useSessionDockItems
// AGENT_HEADER_END -->
import { createContext, useCallback, useContext, useEffect, useMemo, useReducer, useRef } from "react";
import type { DockItem } from "@/components/ui/dock";

interface Entry { items: () => DockItem[]; sig: string }

export interface SessionDockRegistry {
  /** an element's line, or null when it leaves */
  put(key: string, entry: Entry | null): void;
}

export const SessionDockContext = createContext<SessionDockRegistry | null>(null);

/** What an open tool shows at its first level: a field's words, the values chosen. */
function levelSig(i: DockItem): string {
  if (!i.open) return "";
  const lvl = i.open(null);
  if (lvl.kind === "search") return `s:${lvl.value}`;
  if (lvl.kind === "values") return `v:${lvl.values.map((v) => `${v.id}${v.selected ? "*" : ""}${v.disabled ? "-" : ""}`).join(",")}`;
  return `i:${lvl.items.map((x) => `${x.id}${x.selected ? "*" : ""}${x.disabled ? "-" : ""}`).join(",")}`;
}

/** What changes the line on screen: ids, words, states and an open tool's level — not the closures. */
function signature(items: DockItem[]): string {
  return items.map((i) => [i.id, i.label, i.disabled ? 1 : 0, i.busy ? 1 : 0, i.active ? 1 : 0, i.primary ? 1 : 0, levelSig(i)].join("|")).join(";");
}

/** The host's side: the registry for its tree, and the line of a key (functions resolved at press). */
export function useSessionDockRegistry(watched: (string | null | undefined)[]) {
  const entries = useRef(new Map<string, Entry>());
  const [, bump] = useReducer((x: number) => x + 1, 0);
  const watch = useRef<string[]>([]);
  watch.current = watched.filter((k): k is string => !!k);
  const put = useCallback((key: string, entry: Entry | null) => {
    const prev = entries.current.get(key)?.sig ?? null;
    if (entry) entries.current.set(key, entry);
    else entries.current.delete(key);
    if (prev !== (entry?.sig ?? null) && watch.current.includes(key)) bump();
  }, []);
  const registry = useMemo<SessionDockRegistry>(() => ({ put }), [put]);
  const lineOf = (key: string | null | undefined): DockItem[] => {
    if (!key) return [];
    const got = entries.current.get(key)?.items() ?? [];
    // a press runs the element's function as it is NOW (its state may have moved since this render)
    const now = (id: string) => entries.current.get(key)?.items().find((x) => x.id === id);
    return got.map((it) => ({
      ...it,
      onSelect: it.onSelect ? () => now(it.id)?.onSelect?.() : undefined,
      open: it.open ? (level: string | null) => (now(it.id)?.open ?? it.open!)(level) : undefined,
    }));
  };
  return { registry, lineOf, has: (key: string | null | undefined) => !!key && entries.current.has(key) };
}

/** The element's side: offer `items` for `key` (null = offer nothing). True while a host listens. */
export function useSessionDockItems(key: string | null, items: DockItem[]): boolean {
  const reg = useContext(SessionDockContext);
  const latest = useRef(items);
  latest.current = items;
  const sig = signature(items);
  useEffect(() => {
    if (!reg || !key) return undefined;
    reg.put(key, { items: () => latest.current, sig });
    return undefined;
  }, [reg, key, sig]);
  useEffect(() => {
    if (!reg || !key) return undefined;
    return () => reg.put(key, null);
  }, [reg, key]);
  return !!reg;
}
