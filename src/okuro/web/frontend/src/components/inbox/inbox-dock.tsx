// SPDX-License-Identifier: Apache-2.0
// <!-- AGENT_HEADER
// role: code
// purpose: THE INBOX ROW'S FUNCTIONS IN THE ONE DOCK (element mode, owner 2026-11-27; Q1 A: a triage
//   list is a list like any other). A row — the Inbox's two-line row, the Now strip's, the board's
//   reading line and card — carries no verbs of its own: a click picks it (the title still opens
//   its detail in place), right-click / long-press picks only, and the surface's Dock comes under
//   or over it with Defer · Dismiss · (Solve, for a todo) · Act or its Open last. j / k walk the
//   pick (useDockSelection), Enter on the picked row runs its last (the Dock). Dismiss is terminal, so the row
//   leaves at once and Undo takes it back; the disposition is sent when the message is gone.
// index: inboxKey | useScrollParent | useInboxDock
// AGENT_HEADER_END -->
import { useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { useNavigate } from "react-router";
import { ArrowUpRight, Clock, HardDriveDownload, MessageSquare, MessageSquareReply, Play, Wand2, X } from "lucide-react";
import { useDockSelection, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { SolveButton } from "@/components/todos/solve-button";
import { LINK_LABEL, TODO_OPEN_LABEL } from "@/components/inbox/InboxRow";
import type { InboxAction, InboxItem } from "@/lib/inbox-api";

/** The Dock key of an inbox row (InboxRow's data-dock-key). */
export const inboxKey = (id: string) => `inbox:${id}`;

/** The scroller the surface sits in (the shell's pane on most pages): the pick's scroll-in uses it. */
export function useScrollParent(surfaceRef: RefObject<HTMLElement | null>): RefObject<HTMLElement | null> {
  const ref = useRef<HTMLElement | null>(null);
  useEffect(() => {
    let p = surfaceRef.current?.parentElement ?? null;
    for (; p && p !== document.body; p = p.parentElement) {
      const cs = getComputedStyle(p);
      if (/(auto|scroll)/.test(cs.overflowY)) break;
    }
    ref.current = p && p !== document.body ? p : null;
  });
  return ref;
}

export interface InboxDockOptions {
  surfaceRef: RefObject<HTMLElement | null>;
  /** the rows on the surface (a pick resolves to one of them) */
  items: InboxItem[];
  onDispose: (id: string, action: InboxAction) => void;
  /** a disposition is on its way: the line waits */
  disabled?: boolean;
  /** the co-presence member of the line's functions */
  member?: string;
  /** a pick that is not an inbox row (the board's run card): its line, or null */
  other?: (key: string) => DockItem[] | null;
}

export function useInboxDock({ surfaceRef, items, onDispose, disabled = false, member = "ui:inbox.row-actions", other }: InboxDockOptions) {
  const scrollerRef = useScrollParent(surfaceRef);
  const sel = useDockSelection(surfaceRef, scrollerRef);
  const navigate = useNavigate();
  const toast = useDockToast();

  // ---- Dismiss with Undo: the row leaves now, the disposition goes when the message is gone
  const [hidden, setHidden] = useState<Set<string>>(() => new Set());
  const waiting = useRef(new Map<string, string>());
  const seq = useRef(0);
  const disposeRef = useRef(onDispose);
  disposeRef.current = onDispose;
  const unhide = useCallback((id: string) => setHidden((h) => {
    const next = new Set(h);
    next.delete(id);
    return next;
  }), []);
  const commit = useCallback((tid: string) => {
    const id = waiting.current.get(tid);
    if (!id) return;
    waiting.current.delete(tid);
    disposeRef.current(id, "dismiss");
  }, []);
  const dismiss = (it: InboxItem) => {
    setHidden((h) => new Set([...h, it.id]));
    const tid = `inbox-dismiss-${++seq.current}`;
    waiting.current.set(tid, it.id);
    toast(`Dismissed “${it.title.length > 60 ? `${it.title.slice(0, 57)}…` : it.title}”`, {
      action: { label: "Undo", onClick: () => unhide(it.id) },
      onGone: (how) => {
        if (how === "ended") commit(tid);
        else waiting.current.delete(tid);
      },
    });
  };
  // the page leaving (or the tab closing): what waits is sent now — never left half-done
  useEffect(() => {
    const pending = waiting.current;
    const flush = () => { for (const tid of [...pending.keys()]) commit(tid); };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [commit]);

  // ---- Solve (a todo's): the same press as its old button, run from the Dock
  const [solving, setSolving] = useState<{ todoId: string; claimed: string | null; n: number } | null>(null);
  const solveNode: ReactNode = solving
    ? <SolveButton key={solving.n} bare todoId={solving.todoId} claimedSessionId={solving.claimed} />
    : null;

  // ---- the line of the picked row
  const key = sel.selected?.key ?? null;
  const pickedId = key?.startsWith("inbox:") ? key.slice("inbox:".length) : null;
  const picked = pickedId && !hidden.has(pickedId) ? items.find((i) => i.id === pickedId) : undefined;
  const lineOf = (it: InboxItem): DockItem[] => {
    const isTodo = it.ref_table === "todos";
    const link = it.link;
    return [
      { id: "ibx:defer", icon: Clock, label: "Defer — it comes back later", member, disabled,
        onSelect: () => { sel.clear("Defer"); onDispose(it.id, "defer"); } },
      { id: "ibx:dismiss", icon: X, label: "Dismiss — Undo in the message", member, disabled,
        onSelect: () => { sel.clear("Dismiss"); dismiss(it); } },
      ...(isTodo ? [{
        id: "ibx:solve", icon: it.claimed_session_id ? MessageSquare : Wand2, member, disabled,
        label: it.claimed_session_id ? "Open session — the running session for this todo" : "Solve — a session or the orchestrator on this todo",
        onSelect: () => setSolving((s) => ({ todoId: it.ref_id, claimed: it.claimed_session_id ?? null, n: (s?.n ?? 0) + 1 })),
      }] : []),
      link
        ? { id: "ibx:open", primary: true, member,
          icon: link.label === "Answer" ? MessageSquareReply : link.label === "Bring back" ? HardDriveDownload : ArrowUpRight,
          label: isTodo ? TODO_OPEN_LABEL : LINK_LABEL[link.label] ?? link.label,
          onSelect: () => navigate(link.href) }
        : { id: "ibx:act", icon: Play, label: "Act — dispatch now", primary: true, member, disabled,
          onSelect: () => { sel.clear("Act"); onDispose(it.id, "act"); } },
    ];
  };
  const line: DockItem[] | null = picked ? lineOf(picked) : key ? other?.(key) ?? null : null;
  const selection: DockSelection | null = sel.selected && line?.length
    ? { key: sel.selected.key, element: sel.selected.element, items: line, onClear: (how) => sel.clear(how) }
    : null;

  return { sel, hidden, selection, solveNode, picked };
}
