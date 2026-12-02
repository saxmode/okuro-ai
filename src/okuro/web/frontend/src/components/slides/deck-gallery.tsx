// <!-- AGENT_HEADER
// role: code
// purpose: DELIVER/SLIDES · DECKS — the gallery the base address never had.
//   Opens a deck at its own path. ELEMENT MODE (owner 2026-11-27): a card carries no
//   buttons — a click still opens the deck; right-click / long-press picks it and the
//   page's one Dock comes to it with Delete, which takes the card off at once and sends
//   the permanent delete only when its Undo toast ends (the modal is gone: destructive =
//   Undo, never a confirm).
// AGENT_HEADER_END -->
/**
 * WHY THIS FILE EXISTS AT ALL.
 *
 * D6: the leaf used to list every deck and then call `load(decks[0].id)` — the
 * FIRST deck, always — from a `<select>` buried in a toolbar. There was no way
 * to link to a specific deck and no way to see what a deck looked like before
 * opening it. The base address now renders the collection, which is what the
 * declared `DECKS` section always claimed.
 *
 * THE DELETE IS NEW, AND THE p3 SPEC'S 37-ACTION INVENTORY DOES NOT CONTAIN IT.
 * `slidesApi.remove` has existed at `lib/slides-api.ts:199` with no caller, and
 * `DELETE /api/slides/{deck_id}` has existed behind it. Read from the store
 * rather than from the verb (PATTERN delta 4): `slides/storage.py:227`
 * `delete_deck` runs `DELETE FROM slides_decks` and there is no history table
 * for decks, so nothing can put one back. R5's PERMANENT branch was a modal;
 * the owner's rule of 2026-11-27 replaced it: the card leaves at once and the
 * delete is SENT only when its Undo toast ends, so the Undo is real.
 *
 * This is the same class as PEOPLE's built-but-unused soft delete, seen from
 * the other side — there, the recoverable branch existed and the UI took the
 * permanent one; here the action existed and the UI had none.
 */

import { useState } from "react";
import { Plus, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Input } from "@/components/ui/input";
import { EmptyState } from "@/components/ui/empty-state";
import { Dock, dockRow, type DockItem } from "@/components/ui/dock";
import { useElementDock } from "@/hooks/use-element-dock";
import { useDeferredRemove } from "@/hooks/use-deferred-remove";
import { countLabel, totalOrUnknown } from "@/lib/capped-count";
import { parseApiDate } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { DeckSummary } from "@/lib/slides-api";

/**
 * R7: the label shows the TRUE total, never the cap.
 *
 * `GET /api/slides` is `list_decks()` with no LIMIT (`slides/storage.py`), so
 * the array IS the whole set and the cap can never be hit. The shared helper is
 * used anyway rather than printing `decks.length`: if a limit is ever added
 * upstream, this prints a dash instead of quietly under-reporting.
 */
const DECK_CAP = 10_000;

/** `parseApiDate` returns an INVALID Date rather than null for a missing or
 *  unparseable stamp, and `toLocaleDateString()` on one returns the literal
 *  string "Invalid Date" — which the p4 WORK pass caught being shown to a user.
 *  The dash R7 already uses for an unknown value is the honest answer. */
function updatedLabel(d: DeckSummary): string {
  const t = parseApiDate(d.updated_at);
  return Number.isNaN(t.getTime()) ? "—" : t.toLocaleDateString();
}

export function DeckGallery({
  decks,
  openId,
  onOpen,
  onDelete,
  onNew,
  status,
}: {
  decks: DeckSummary[];
  openId?: string | null;
  onOpen: (id: string) => void;
  /** the permanent delete — sent when the Undo toast ends; a refusal throws (the card comes back) */
  onDelete: (id: string) => Promise<void>;
  onNew: () => void;
  status: string;
}) {
  // CO-PRESENCE: New deck is a step of okuro's guide (it makes a blank deck and opens it).
  const { ref: coNewRef } = useCopresenceTarget("ui:slides.new", "New deck");
  const { ref: coDeckActions } = useCopresenceTarget("ui:slides.deck-actions", "Deck functions");
  const [query, setQuery] = useState("");
  // the store keeps no history of decks (slides/storage.py delete_deck), so the delete waits for the toast
  const gone = useDeferredRemove(async (ids) => { for (const id of ids) await onDelete(id); },
    "The deck could not be deleted — it is back");

  const q = query.trim().toLowerCase();
  const kept = decks.filter((d) => !gone.hidden.has(d.id));
  const shown = q ? kept.filter((d) => d.title.toLowerCase().includes(q)) : kept;
  const total = totalOrUnknown(kept, DECK_CAP);

  const { selection, sel, surface, scroller, containerRef } = useElementDock((key): DockItem[] | null => {
    const d = shown.find((x) => `deck:${x.id}` === key);
    return d ? [
      { id: "el:delete", icon: Trash2, label: "Delete deck — Undo in the toast", primary: true, member: "ui:slides.deck-actions",
        onSelect: () => { sel.clear("Delete"); gone.remove([d.id], `Deleted “${d.title}”`); } },
    ] : null;
  });

  return (
    <div ref={surface} className="relative flex h-full min-h-0 flex-col gap-3">
      {/* The leaf carries no title of its own — R1. The shell's `.c-title`
          already reads "Slides"; a second heading here was the duplicate that
          ruling removed. */}
      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="find a deck…"
          aria-label="Find a deck"
          className="w-field-sm"
        />
        <span className="type-small text-tertiary">
          {countLabel(shown.length, q ? total : total, "decks")}
        </span>
        <span className="truncate type-small text-tertiary">{status}</span>
        <Button ref={coNewRef} size="sm" className="ml-auto" onClick={onNew}>
          <Plus className="h-3.5 w-3.5" />
          New deck
        </Button>
      </div>

      {shown.length === 0 ? (
        <EmptyState
          title={decks.length === 0 ? "No decks yet" : "No deck matches that"}
          description={
            decks.length === 0
              ? "Generate one from a topic, or start a blank deck."
              : "Clear the filter to see the rest."
          }
        />
      ) : (
        /* A grid that asks the PANE, not the window — R3. `minmax(0,1fr)` and
           not `auto`: an implicit column is at least as wide as its content, so
           a long deck title would push the track past the pane. That is the
           mistake PATTERN delta 6 records. */
        <ul ref={scroller} className="grid min-h-0 flex-1 auto-rows-min grid-cols-[repeat(auto-fill,minmax(0,1fr))] gap-3 overflow-y-auto @2xl:grid-cols-2 @5xl:grid-cols-3">
          {shown.map((d) => (
            <li key={d.id}>
              <div
                {...dockRow(`deck:${d.id}`, { onOpen: () => onOpen(d.id), shape: "tile" })}
                className={cn(
                  "flex w-full cursor-pointer flex-col gap-2 rounded-lg border p-3 text-left transition-colors",
                  d.id === openId
                    ? "border-accent bg-accent-subtle"
                    : "border-border hover:border-accent",
                )}
              >
                <span className="block truncate text-sm font-medium text-fg">
                  {d.title}
                </span>
                <span className="block type-small text-tertiary">
                  {d.slide_count} {d.slide_count === 1 ? "slide" : "slides"} ·{" "}
                  {d.arrangement} · {updatedLabel(d)}
                </span>
              </div>
            </li>
          ))}
        </ul>
      )}

      <Dock id="slides-gallery" label="Deck functions" containerRef={containerRef} groups={[]} selection={selection}
        rootRef={selection ? coDeckActions : undefined} />
    </div>
  );
}
