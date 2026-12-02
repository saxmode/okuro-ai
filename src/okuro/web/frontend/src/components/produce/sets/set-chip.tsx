// <!-- AGENT_HEADER
// role: code
// purpose: One set as a chip in the Make box's words (okuro-produce plan
//   98062cf7 Screen 1): its name, its list and its rule ("owl · Night animals ·
//   every · 10"). Click, tap or Enter = open the rule editor; × or Backspace /
//   Delete on the focused chip = back to plain words; a list card dropped on
//   it = the set draws from that list. Painted with the
//   palette slot of its place in the words (lib/palette), never a colour of
//   its own. Rendered by prompt-field into CodeMirror's atomic widget hosts.
//   A set whose list was DELETED (owner 2026-10-19 "B: Prompts never block")
//   says so on the chip and offers "pick another list" and "remove the set";
//   a list dropped on it still points it at that list.
// index: LIST_DRAG | hasListDrag | SetChip
// AGENT_HEADER_END -->
import type { DragEvent } from "react";
import { X } from "lucide-react";
import { cn } from "@/lib/utils";
import { LIST_DELETED, ruleWords } from "@/lib/make-words";
import type { PromptSetSpec } from "@/lib/make-api";

/** The drag type a list card carries: its list id. */
export const LIST_DRAG = "application/x-okuro-list";

export const hasListDrag = (e: { dataTransfer: DataTransfer | null }) =>
  Array.from(e.dataTransfer?.types ?? []).includes(LIST_DRAG);

export function SetChip({
  set,
  listName,
  size,
  slot,
  open,
  waiting,
  lost,
  onPick,
  onOpen,
  onUnset,
  onDropList,
}: {
  set: PromptSetSpec;
  /** the list's name as the person or the AI list wrote it */
  listName: string;
  size: number;
  /** palette slot, e.g. "category-2" */
  slot: string;
  /** its rule editor is open */
  open?: boolean;
  /** an AI list nobody said "Looks right" to: nothing runs with it yet */
  waiting?: boolean;
  /** its list was deleted: the chip says so and offers the two ways out */
  lost?: boolean;
  /** "pick another list": the list drawer, bound to this set */
  onPick?: () => void;
  onOpen: () => void;
  onUnset: () => void;
  onDropList: (listId: string) => void;
}) {
  const rule = ruleWords(set.rule, set.n, size, set.fixed);
  const paint = `var(--${slot})`;
  const drop = {
    onDragOver: (e: DragEvent) => {
      if (hasListDrag(e)) e.preventDefault();
    },
    onDrop: (e: DragEvent) => {
      const id = e.dataTransfer.getData(LIST_DRAG);
      if (!id) return;
      e.preventDefault();
      e.stopPropagation();
      onDropList(id);
    },
  };
  if (lost) {
    // its list was deleted: said plainly, with the two ways out as buttons
    return (
      <span
        data-set={set.id}
        data-lost="true"
        role="group"
        aria-label={`${set.name}: ${LIST_DELETED}`}
        className={cn(
          "mx-0.5 inline-flex max-w-full flex-wrap items-baseline gap-x-1.5 rounded-md border border-warning bg-warning-subtle px-1.5 align-baseline text-sm",
          open && "ring-2 ring-accent",
        )}
        {...drop}
      >
        <button
          type="button"
          className="rounded-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-accent"
          style={{ color: paint }}
          onClick={onOpen}
          onKeyDown={(e) => {
            if (e.key !== "Backspace" && e.key !== "Delete") return;
            e.preventDefault();
            e.stopPropagation();
            onUnset();
          }}
          aria-expanded={!!open}
          aria-label={`${set.name} — ${LIST_DELETED}; change the rule`}
        >
          {set.name}
        </button>
        <span className="text-xs text-warning">{LIST_DELETED}</span>
        {onPick && (
          <button type="button" className="text-xs text-accent underline-offset-2 hover:underline"
            onClick={onPick} aria-label={`Pick another list for ${set.name}`}>
            pick another list
          </button>
        )}
        <button type="button" className="text-xs text-accent underline-offset-2 hover:underline"
          onClick={onUnset} aria-label={`Remove the set ${set.name}`}>
          remove the set
        </button>
      </span>
    );
  }
  return (
    <span
      data-set={set.id}
      className={cn(
        "mx-0.5 inline-flex max-w-full items-baseline gap-1 rounded-md border bg-surface-subtle px-1.5 align-baseline text-sm",
        open && "ring-2 ring-accent",
      )}
      style={{ borderColor: paint }}
      {...drop}
    >
      {/* one Tab stop per chip: Enter (or a tap) opens the rule editor,
          Backspace or Delete takes the chip back to plain words */}
      <button
        type="button"
        className="inline-flex min-w-0 items-baseline gap-1 rounded-sm text-left outline-none focus-visible:ring-2 focus-visible:ring-accent"
        onClick={onOpen}
        onKeyDown={(e) => {
          if (e.key !== "Backspace" && e.key !== "Delete") return;
          e.preventDefault();
          e.stopPropagation();
          onUnset();
        }}
        aria-expanded={!!open}
        aria-keyshortcuts="Enter Backspace"
        aria-label={`${set.name} · ${listName} · ${rule} — change the rule`}
        title={`${listName} · ${rule} — Enter: the rule · Backspace: back to words`}
      >
        <span className="font-medium" style={{ color: paint }}>{set.name}</span>
        <span className="truncate text-xs text-fg-muted">
          {listName === set.name ? rule : `${listName} · ${rule}`}
          {waiting ? " · not checked yet" : ""}
        </span>
      </button>
      <button
        type="button"
        tabIndex={-1}
        className="self-center text-fg-subtle hover:text-fg"
        onClick={onUnset}
        aria-label={`${set.name} back to plain words`}
        title="Back to plain words"
      >
        <X className="size-3" aria-hidden="true" />
      </button>
    </span>
  );
}
