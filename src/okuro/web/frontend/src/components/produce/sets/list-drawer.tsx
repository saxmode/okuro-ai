// <!-- AGENT_HEADER
// role: code
// purpose: The person's lists as a drawer in the Make box (owner decision
//   119d44b4 Q1: the library's own section is P6; the same lists sit here).
//   Cards from GET /api/prompt-sets/lists with a tag filter; each card drags
//   onto a chip or a word, or "Use" places it without a drag (touch). The
//   "✦ Make a list with AI" card is ai-list-card.tsx (shared with P6's Lists
//   page); the key, the reader, the origin words and the "Looks right" gate
//   are lists-query.ts. "pick another list" on a set whose list was deleted
//   opens the drawer BOUND to that set: one line names it, "Use" points
//   that set at the list (each card's Use then reads "Use for “<set>”"),
//   Cancel unbinds it. Unbound, Use always ADDS a set (owner 2026-11-04);
//   a live set's panel has its own "Choose another list". A card is an element
//   of Make's Dock (element mode, owner 2026-11-27): a click picks it and the
//   Dock at it holds Edit · Recreate (an AI list only) · Delete · Looks right
//   (an unchecked AI list) · Use — owner 2026-11-04: "delete / edit / recreate
//   lists in okuro make" — the card carries no buttons; Edit, Delete and
//   Recreate open the ONE list editor (list-editor.tsx ListDetail, the Lists
//   page's) across the drawer, at that step; closing it gives the card the focus back.
// index: ListDrawer | ListCard
// AGENT_HEADER_END -->
import { useEffect, useMemo, useRef, useState } from "react";
import { CheckCheck, PenLine, RefreshCw, Trash2, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Segmented } from "@/components/ui/segmented";
import type { PromptListRecord } from "@/lib/make-api";
import { AiListCard } from "./ai-list-card";
import { ListDetail, type ListStart } from "./list-editor";
import { LIST_ORIGIN, useLooksRight } from "./lists-query";
import { LIST_DRAG } from "./set-chip";
import { useDockElement, useDockPick } from "../produce-dock";

const ALL = "";

export function ListDrawer({
  lists,
  loading,
  error,
  onUse,
  pickingFor,
  onCancelPick,
}: {
  lists: PromptListRecord[];
  loading?: boolean;
  /** the library could not be read: said, never shown as "no lists" */
  error?: string | null;
  /** place the list without a drag: on the set picked for, else as a NEW set
   *  (the marked words, the cursor, or the end) — an open chip is not a target */
  onUse: (listId: string) => void;
  /** the drawer bound by "pick another list" on a set whose list was deleted:
   *  its name; "Use for “<set>”" then points that set at the list, once */
  pickingFor?: string | null;
  onCancelPick?: () => void;
}) {
  const [tag, setTag] = useState<string>(ALL);
  const tags = useMemo(() => [...new Set(lists.flatMap((l) => l.tags))].sort(), [lists]);
  const shown = tag === ALL ? lists : lists.filter((l) => l.tags.includes(tag));
  const pickRef = useRef<HTMLParagraphElement>(null);
  // the list opened in the editor, at which step; the card whose Edit gets the focus back
  const [open, setOpen] = useState<{ id: string; start: ListStart } | null>(null);
  const [focusCard, setFocusCard] = useState<string | null>(null);
  const gridRef = useRef<HTMLDivElement>(null);
  // picking for a set: the drawer comes into view, its line takes the focus
  useEffect(() => {
    if (!pickingFor) return;
    pickRef.current?.scrollIntoView?.({ block: "nearest" });
    pickRef.current?.focus({ preventScroll: true });
  }, [pickingFor]);
  return (
    <section className="space-y-2" aria-label="Your lists">
      {pickingFor && (
        <div className="flex flex-wrap items-center gap-2">
          <p ref={pickRef} tabIndex={-1} className="text-sm text-fg outline-none" role="status">
            Pick another list for “{pickingFor}”
          </p>
          <Button variant="ghost" size="xs" onClick={onCancelPick}>Cancel</Button>
        </div>
      )}
      {tags.length > 0 && (
        <Segmented
          variant="ghost"
          ariaLabel="Lists of"
          value={tag}
          onChange={setTag}
          options={[{ label: "All", value: ALL }, ...tags.map((t) => ({ label: t, value: t }))]}
        />
      )}
      {lists.length > 0 && !pickingFor && (
        <p className="text-xs text-fg-subtle">
          Drag a list onto your words — or tap where it goes, then “Use”.
        </p>
      )}
      <div ref={gridRef} tabIndex={-1} className="grid grid-cols-1 gap-2 outline-none sm:grid-cols-2">
        {shown.map((l) =>
          open?.id === l.id ? (
            <ListDetail key={`${l.id}:${open.start}`} list={l} start={open.start}
              onClose={() => {
                setOpen(null);
                setFocusCard(l.id);
              }}
              onGone={() => {
                setOpen(null);
                gridRef.current?.focus();
              }} />
          ) : (
            <ListCard key={l.id} list={l} onUse={() => onUse(l.id)} usingFor={pickingFor}
              onOpen={(start) => setOpen({ id: l.id, start })}
              focusEdit={focusCard === l.id} onFocused={() => setFocusCard(null)} />
          ),
        )}
        <AiListCard onUse={onUse} />
      </div>
      {error && <p className="text-xs text-warning">Could not read your lists — {error}</p>}
      {!loading && !error && lists.length === 0 && (
        <p className="text-xs text-fg-subtle">
          No lists yet. Mark words above and make a set, or let the AI write one.
        </p>
      )}
    </section>
  );
}

export function ListCard({
  list,
  onUse,
  usingFor,
  onOpen,
  focusEdit,
  onFocused,
}: {
  list: PromptListRecord;
  onUse: () => void;
  /** the drawer is bound to this set: Use points THAT set at the list, and says so */
  usingFor?: string | null;
  /** Edit · Delete · Recreate: the list editor, at that step */
  onOpen?: (start: ListStart) => void;
  /** the list was just closed: the card takes the focus back */
  focusEdit?: boolean;
  onFocused?: () => void;
}) {
  const check = useLooksRight();
  const cardRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focusEdit) {
      cardRef.current?.focus();
      onFocused?.();
    }
  }, [focusEdit, onFocused]);
  const unchecked = list.origin === "ai" && !list.checked_at;
  // the card's functions are the Dock's while it is picked (Make's Dock)
  const member = "ui:produce.make-actions";
  const pick = useDockPick();
  const leave = (how: string, f: () => void) => () => { pick?.clear(how); f(); };
  const el = useDockElement(`list:${list.id}`, { items: [
    ...(onOpen ? [
      { id: "el:edit", icon: PenLine, member, label: `Edit ${list.name}`, onSelect: leave("Edit", () => onOpen("edit")) },
      ...(list.origin === "ai" ? [{ id: "el:recreate", icon: RefreshCw, member, label: `Recreate ${list.name}`,
        onSelect: leave("Recreate", () => onOpen("recreate")) }] : []),
      { id: "el:delete", icon: Trash2, member, label: `Delete ${list.name}`, onSelect: leave("Delete", () => onOpen("remove")) },
    ] : []),
    ...(unchecked ? [{ id: "el:looks-right", icon: CheckCheck, member, disabled: check.isPending,
      label: `${list.name} looks right — it can run`, onSelect: () => check.mutate(list.id) }] : []),
    { id: "el:use", icon: Plus, member, primary: true,
      label: usingFor ? `Use ${list.name} for ${usingFor}` : `Use ${list.name}`, onSelect: leave("Use", onUse) },
  ] }, { shape: "group", label: `List ${list.name}` });
  return (
    <div
      {...el}
      ref={cardRef}
      draggable
      onDragStart={(e) => {
        e.dataTransfer.setData(LIST_DRAG, list.id);
        e.dataTransfer.effectAllowed = "link";
      }}
      className="min-w-0 cursor-grab space-y-1 rounded-md border border-border-subtle bg-surface-subtle p-2"
      aria-label={`List ${list.name}`}
      role="group"
    >
      <div className="flex items-baseline justify-between gap-2">
        <p className="min-w-0 truncate text-sm font-medium text-fg">{list.name}</p>
        <span className="shrink-0 text-xs tabular-nums text-fg-subtle">{list.items.length}</span>
      </div>
      <p className="truncate text-xs text-fg-muted" title={list.items.join(" · ")}>{list.items.join(" · ")}</p>
      <div className="flex flex-wrap items-center gap-2 text-xs text-fg-subtle">
        <span>{LIST_ORIGIN[list.origin] ?? list.origin}</span>
        {list.origin === "ai" && list.asked != null && list.got != null && (
          <span className={list.got < list.asked ? "text-warning" : undefined}>
            asked {list.asked}, got {list.got}
          </span>
        )}
      </div>
      {unchecked && <p className="type-small text-warning">Nothing runs with it until you say it looks right.</p>}
      {check.error && <p className="text-xs text-error">{check.error.message}</p>}
    </div>
  );
}
