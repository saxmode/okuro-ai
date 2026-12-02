/**
 * SavedQueryChips — chip row above the FacetSidebar.
 *
 * Each chip is a bookmarked filter slice. A click applies it AND picks it: the page's Dock comes
 * under (or over) the chip with Delete (Undo in the message) · Apply (element mode, owner
 * 2026-11-27 — the chip carries no icon of its own); right-click picks without applying. "Save
 * current view" on the right opens a tiny inline input to name the current filter state (a form
 * control: it keeps its own buttons). New chips appear at the front (most-recently-used).
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { X, Plus, Bookmark, Trash2, Filter } from "lucide-react";
import { useSavedQueries, useSaveQueryMutations } from "@/hooks/use-knowledge";
import { cn } from "@/lib/utils";
import type { FilterState } from "@/components/knowledge/facet-sidebar";
import {
  Dock,
  dockRow,
  useDockSelection,
  useDockToast,
  type DockSelection,
} from "@/components/ui/dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

interface SavedQueryChipsProps {
  currentFilters: FilterState;
  onApply: (filters: FilterState) => void;
  hasActive: boolean;
  /** the page the Dock centres in and clamps to — positioned, an ancestor of this row */
  surfaceRef: React.RefObject<HTMLElement | null>;
}

export function SavedQueryChips({
  currentFilters,
  onApply,
  hasActive,
  surfaceRef,
}: SavedQueryChipsProps) {
  const { data: all = [], isLoading } = useSavedQueries();
  const { create, remove, touch } = useSaveQueryMutations();
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  // DELETE WITH UNDO (owner 2026-11-27, replaces R5's two-step arm): the chip leaves the row at
  // once; the DELETE is sent when the Dock's toast is gone "ended", "undone" brings it back.
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const unhide = useCallback((id: string) => setHidden((h) => {
    const next = new Set(h);
    next.delete(id);
    return next;
  }), []);
  const queries = all.filter((q) => !hidden.has(q.id));
  const dockToast = useDockToast();
  const pending = useRef(new Map<string, () => void>());
  useEffect(() => {
    const waiting = pending.current;
    const flush = () => { for (const [k, send] of [...waiting]) { waiting.delete(k); send(); } };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, []);
  const deleteWithUndo = (id: string, label: string) => {
    setHidden((h) => new Set([...h, id]));
    pending.current.set(id, () => remove.mutate(id, {
      onSettled: () => unhide(id),
      onError: () => dockToast(`“${label}” could not be deleted — it is back`),
    }));
    dockToast(`Deleted the view “${label}”`, {
      action: { label: "Undo", onClick: () => unhide(id) },
      onGone: (how) => {
        const send = pending.current.get(id);
        pending.current.delete(id);
        if (how === "ended") send?.();
      },
    });
  };

  const applyChip = async (id: string, dsl: Record<string, unknown>) => {
    onApply(dsl as FilterState);
    try {
      await touch.mutateAsync(id);
    } catch {
      // non-fatal: chip is still applied
    }
  };

  const saveCurrent = async () => {
    const trimmed = name.trim();
    if (!trimmed) return;
    await create.mutateAsync({
      name: trimmed,
      filter_dsl: currentFilters as unknown as Record<string, unknown>,
    });
    setName("");
    setAdding(false);
  };

  // ---- a chip picked: Delete · Apply are the Dock's line
  const sel = useDockSelection(surfaceRef);
  const { ref: coViewActions } = useCopresenceTarget("ui:knowledge.view-actions", "Saved view functions");
  const picked = sel.selected?.key.startsWith("view:")
    ? queries.find((q) => `view:${q.id}` === sel.selected!.key)
    : undefined;
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, onClear: (how) => sel.clear(how), items: [
      { id: "el:delete", icon: Trash2, member: "ui:knowledge.view-actions", label: "Delete this view — Undo in the message",
        onSelect: () => { sel.clear("Delete"); deleteWithUndo(picked.id, picked.name); } },
      { id: "el:apply", icon: Filter, primary: true, member: "ui:knowledge.view-actions", label: `Apply “${picked.name}”`,
        onSelect: () => { sel.clear("Apply"); void applyChip(picked.id, picked.filter_dsl); } },
    ] }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coViewActions(el) : undefined), [coViewActions, showing]);

  if (isLoading && queries.length === 0) {
    return null;
  }

  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {queries.map((q) => (
        // an element of the page's Dock: a click applies the view AND picks it (Delete · Apply)
        <button
          key={q.id}
          type="button"
          {...dockRow(`view:${q.id}`, { onOpen: () => void applyChip(q.id, q.filter_dsl), shape: "native" })}
          className="inline-flex items-center gap-1 rounded-sm border border-border-subtle bg-surface px-2 py-0.5 text-xs text-fg-muted hover:border-accent hover:text-accent"
          title={JSON.stringify(q.filter_dsl)}
        >
          <Bookmark className="h-3 w-3" />
          <span className="font-medium">{q.name}</span>
        </button>
      ))}

      {adding ? (
        <form
          onSubmit={(e) => {
            e.preventDefault();
            void saveCurrent();
          }}
          className="inline-flex items-center gap-1 rounded-sm border border-accent bg-accent-subtle px-1.5 py-0.5"
        >
          <input
            autoFocus
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="name this view…"
            className="w-32 bg-transparent text-xs text-fg outline-none placeholder:text-tertiary"
          />
          <button
            type="submit"
            disabled={create.isPending || !name.trim()}
            className="text-2xs case-label tracking-wider text-accent disabled:text-fg-disabled"
          >
            save
          </button>
          <button
            type="button"
            onClick={() => {
              setAdding(false);
              setName("");
            }}
            className="text-tertiary hover:text-fg-muted"
            aria-label="Cancel"
          >
            <X className="h-3 w-3" />
          </button>
        </form>
      ) : (
        <button
          type="button"
          onClick={() => setAdding(true)}
          disabled={!hasActive}
          className={cn(
            "inline-flex items-center gap-1 rounded-sm border border-border-subtle px-2 py-0.5 text-xs",
            hasActive
              ? "text-fg-muted hover:border-accent hover:text-accent"
              : "text-fg-disabled cursor-not-allowed",
          )}
          title={hasActive ? "Save current filters as a chip" : "Apply some filters first"}
        >
          <Plus className="h-3 w-3" />
          save view
        </button>
      )}
      {/* the page's Dock at a picked view (the page is its surface; this row is not positioned) */}
              <Dock id="knowledge-views" label="Saved view functions" containerRef={surfaceRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </div>
  );
}
