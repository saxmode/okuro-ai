// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Lists — the person's list library on its own page (Prompt
//   Sets P6; owner decision 119d44b4 Q1: Make · Made · Lists · Abilities, plus
//   the drawer in Make; Q5: a list stays a plain list). Cards with name, item
//   count, where it came from (yours · written by AI · from Made, with "Open
//   its group" for the run it was saved from), "used in N Prompts and M runs",
//   project tags and, on an AI list, whether someone said "Looks right". Your
//   lists · Archived; a tag filter; New list; a list opened in place — the
//   ONE list editor, sets/list-editor.tsx ListDetail (the Make box's drawer
//   and a set chip's panel open the same): the form, where it is used,
//   "Archive or delete" (Delete always offered, owner 2026-11-04) and, on an
//   AI list, "Recreate" / "Undo recreate". Runs open their group from here.
//   "Make a list with AI" is the ONE AI card (sets/ai-list-card.tsx).
//   Keyboard: every action is a button with a name; Escape closes the ask,
//   then the opened list, then New list, and focus goes back to where it came
//   from. The words and pure edits live in lib/list-words.ts.
//   Design W13 (report d7f54219 §7, owner go 2026-11-01): ONE ROW PER LIST,
//   one column — its full name (never cut) · how many items · where it came
//   from / its check · where it is used · its tags, the first items on the
//   line under it; a click on the row opens the list in place and picks it —
//   the row is an element of the Lists page's Dock (element mode, owner
//   2026-11-27): Unarchive · Looks right · Its group · Open, no buttons of its
//   own; the opened list's functions are the Dock's line while it is open
//   (list-editor ListDetail). Your lists · Archived and
//   the project tag are the title bar's one Filter item (ListsFilter, ?shown=
//   ?tag=; owner 2026-10-15 "Filter on the header bar").
// index: ListsTab | ListsFilter | useListsShown | LibraryRow | NewList
// AGENT_HEADER_END -->
import { useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArchiveRestore, CheckCheck, FolderOpen, PanelTop, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { BandFilter, type BandFilterChip } from "@/components/ui/band-filter";
import { Segmented } from "@/components/ui/segmented";
import { toast } from "@/components/ui/toast";
import { promptSetsApi, type PromptListRecord } from "@/lib/make-api";
import { cleanLines, plural, usedIn, type ListDraft } from "@/lib/list-words";
import { AiListCard } from "./sets/ai-list-card";
import { ListDetail, ListForm, Origin, TagChips } from "./sets/list-editor";
import { ARCHIVED_KEY, LISTS_KEY, escaped, useLists, useLooksRight } from "./sets/lists-query";
import { ProduceDock, useDockElement, useDockPick } from "./produce-dock";
import { useCopresenceTarget } from "@/shell/chat/copresence";

const ALL = "";
type View = "lists" | "archived";

/** What the page shows — your lists or the archived ones, and a project tag —
 *  in the address, so the title bar's Filter and the page read one state. */
export function useListsShown(): [{ view: View; tag: string }, (p: { view?: View; tag?: string }) => void] {
  const [params, setParams] = useSearchParams();
  const view: View = params.get("shown") === "archived" ? "archived" : "lists";
  const set = (p: { view?: View; tag?: string }) => setParams((prev) => {
    const next = new URLSearchParams(prev);
    if (p.view !== undefined) {
      if (p.view === "archived") next.set("shown", "archived");
      else next.delete("shown");
    }
    if (p.tag !== undefined) {
      if (p.tag) next.set("tag", p.tag);
      else next.delete("tag");
    }
    return next;
  }, { replace: true });
  return [{ view, tag: params.get("tag") ?? ALL }, set];
}

/** The title bar's one Filter item while Lists is open: your lists or the
 *  archived ones, and a project tag. */
export function ListsFilter() {
  const [{ view, tag }, set] = useListsShown();
  const live = useLists();
  const tags = useMemo(() => [...new Set((live.data?.lists ?? []).flatMap((l) => l.tags))].sort(),
    [live.data]);
  const chips: BandFilterChip[] = [];
  if (view === "archived") chips.push({ key: "shown", label: "Archived" });
  if (tag && tags.includes(tag)) chips.push({ key: "tag", label: tag });
  return (
    <BandFilter chips={chips} ariaLabel="Filter your lists">
      <Segmented variant="ghost" ariaLabel="Lists shown" value={view}
        onChange={(v) => set({ view: v as View })}
        options={[{ label: "Your lists", value: "lists" }, { label: "Archived", value: "archived" }]} />
      {tags.length > 0 && (
        <Segmented variant="ghost" ariaLabel="Lists of" value={tags.includes(tag) ? tag : ALL}
          onChange={(t) => set({ tag: t })}
          options={[{ label: "All", value: ALL }, ...tags.map((t) => ({ label: t, value: t }))]} />
      )}
    </BandFilter>
  );
}

export function ListsTab({ onOpenGroup }: { onOpenGroup: (run: string) => void }) {
  const [{ view, tag }] = useListsShown();
  const live = useLists();
  const archivedQ = useQuery({
    queryKey: ARCHIVED_KEY,
    queryFn: () => promptSetsApi.lists(undefined, true),
    enabled: view === "archived",
  });
  const q = view === "archived" ? archivedQ : live;
  const lists = useMemo(() => q.data?.lists ?? [], [q.data]);
  const [openId, setOpenId] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  // where focus goes back to: the card whose list was just closed, or the grid
  const [focusCard, setFocusCard] = useState<string | null>(null);
  const newRef = useRef<HTMLButtonElement>(null);
  const gridRef = useRef<HTMLElement>(null);
  const tags = useMemo(() => [...new Set(lists.flatMap((l) => l.tags))].sort(), [lists]);
  const shown = tag === ALL || !tags.includes(tag) ? lists : lists.filter((l) => l.tags.includes(tag));
  // another view: nothing stays open or half-made from the last one
  const [seenView, setSeenView] = useState(view);
  if (seenView !== view) {
    setSeenView(view);
    setOpenId(null);
    setCreating(false);
  }

  // the Lists page's Dock: the bar, and a list's functions while it is at one
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.lists-dock", "Lists tools");
  const { ref: coActionsRef } = useCopresenceTarget("ui:produce.lists-actions", "A list's functions");
  return (
    // Columns follow the section's OWN width (a named container, as chat.tsx
    // does): beside the rail the pane is far narrower than the viewport.
    <ProduceDock id="lists" label="Lists tools" rootRef={coDockRef} actionsRef={coActionsRef} className="page-shell @container/lists space-y-6">
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-xs text-fg-muted">
          {view === "archived" ? "Archived lists" : "Your lists"} · {shown.length}
          {tag && tags.includes(tag) ? ` of ${tag}` : ""}
        </p>
        {view === "lists" && (
          // Never disabled while the form is open: Escape hands the focus back
          // to this button in the same tick, and a disabled button refuses it.
          <Button ref={newRef} size="sm" variant="outline" className="ml-auto" aria-expanded={creating}
            onClick={() => {
              setCreating(true);
              setOpenId(null);
            }}>
            <Plus aria-hidden="true" /> New list
          </Button>
        )}
      </div>

      {creating && (
        <NewList onDone={(made) => {
          setCreating(false);
          if (made) setOpenId(made.id);
          else newRef.current?.focus();
        }} />
      )}

      {q.isLoading ? (
        <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      ) : (
        <section ref={gridRef} tabIndex={-1} aria-label={view === "archived" ? "Archived lists" : "Your lists"}
          className="divide-y divide-border-subtle border-y border-border-subtle outline-none">
          {shown.map((l) =>
            l.id === openId ? (
              <ListDetail key={l.id} list={l} onOpenGroup={onOpenGroup}
                onClose={() => {
                  setOpenId(null);
                  setFocusCard(l.id);
                }}
                onGone={() => {
                  setOpenId(null);
                  gridRef.current?.focus();
                }} />
            ) : (
              <LibraryRow key={l.id} list={l} onOpenGroup={onOpenGroup}
                focusOpen={focusCard === l.id} onFocused={() => setFocusCard(null)}
                onOpen={() => {
                  setOpenId(l.id);
                  setCreating(false);
                }} />
            ),
          )}
        </section>
      )}
      {view === "lists" && !q.isLoading && <AiListCard />}
      {q.error && <p className="text-xs text-warning">Could not read your lists — {q.error.message}</p>}
      {!q.isLoading && !q.error && lists.length === 0 && (
        <p className="text-xs text-fg-subtle">
          {view === "archived"
            ? "Nothing archived."
            : "No lists yet. Make one here, let the AI write one, or keep a set's list from Make."}
        </p>
      )}
    </ProduceDock>
  );
}

/** One list of the library, closed: one row. */
function LibraryRow({
  list,
  onOpen,
  onOpenGroup,
  focusOpen,
  onFocused,
}: {
  list: PromptListRecord;
  onOpen: () => void;
  onOpenGroup: (run: string) => void;
  /** the list was just closed: give its row the focus back */
  focusOpen?: boolean;
  onFocused?: () => void;
}) {
  const qc = useQueryClient();
  const openRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (focusOpen) {
      openRef.current?.focus();
      onFocused?.();
    }
  }, [focusOpen, onFocused]);
  const check = useLooksRight();
  const unarchive = useMutation({
    mutationFn: () => promptSetsApi.unarchiveList(list.id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: LISTS_KEY });
      toast.success(`“${list.name}” is back in your lists`);
    },
  });
  const unchecked = list.origin === "ai" && !list.checked_at;
  const used = list.used && (list.used.prompts || list.used.runs) ? list.used : null;
  // the row is an element of the Lists page's Dock: a click opens it in place AND picks it
  const member = "ui:produce.lists-actions";
  const pick = useDockPick();
  const run = list.origin === "made" ? list.source_run_id : null;
  const el = useDockElement(`list:${list.id}`, { items: [
    ...(list.archived ? [{ id: "el:unarchive", icon: ArchiveRestore, member, disabled: unarchive.isPending,
      label: `Unarchive ${list.name}`, onSelect: () => unarchive.mutate() }] : []),
    ...(unchecked ? [{ id: "el:looks-right", icon: CheckCheck, member, disabled: check.isPending,
      label: `${list.name} looks right — it can run`, onSelect: () => check.mutate(list.id) }] : []),
    ...(run ? [{ id: "el:group", icon: FolderOpen, member, label: "Open its group in Made",
      onSelect: () => { pick?.clear("Its group"); onOpenGroup(run); } }] : []),
    { id: "el:open", icon: PanelTop, member, primary: true, label: `Open ${list.name}`,
      onSelect: () => { pick?.clear("Open"); onOpen(); } },
  ] }, { onOpen, shape: "tile" });
  return (
    // a named group; where it is a Dock element (a tile a click opens) its shape makes it a button (B16)
    <div role="group" {...el} ref={openRef} aria-label={`List ${list.name}`} className="flex min-w-0 cursor-pointer items-start gap-3 rounded-sm py-2">
      <div className="min-w-0 flex-1 space-y-0.5">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5">
          <p className="break-words text-sm font-medium text-fg">{list.name}</p>
          <span className="text-xs tabular-nums text-fg-muted">{plural(list.items.length, "item", "items")}</span>
          <Origin list={list} />
          {used && <span className="text-xs text-fg-muted">{usedIn(used.prompts, used.runs)}</span>}
          {list.researched && <span className="text-xs text-fg-muted">researched</span>}
          <TagChips tags={list.tags} />
        </div>
        <p className="truncate text-xs text-fg-muted" title={list.items.join(" · ")}>
          {list.items.length ? list.items.join(" · ") : "no items yet"}
        </p>
      </div>
      {check.error && <p className="text-xs text-error">{check.error.message}</p>}
      {unarchive.error && <p className="text-xs text-error">{unarchive.error.message}</p>}
    </div>
  );
}

/** "New list": POST /lists, origin yours. Escape = Cancel. */
function NewList({ onDone }: { onDone: (made: PromptListRecord | null) => void }) {
  const qc = useQueryClient();
  const headRef = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    headRef.current?.focus();
  }, []);
  const create = useMutation({
    mutationFn: (d: ListDraft) =>
      promptSetsApi.createList({ name: d.name.trim(), items: cleanLines(d.items), tags: d.tags }),
    onSuccess: (made) => {
      void qc.invalidateQueries({ queryKey: LISTS_KEY });
      toast.success(`Saved “${made.name}”`);
      onDone(made);
    },
  });
  return (
    <section aria-label="New list" onKeyDown={(e) => {
      if (escaped(e)) onDone(null);
    }}
      className="space-y-3 rounded-md border border-border bg-surface-elevated p-3">
      <h3 ref={headRef} tabIndex={-1} className="text-sm font-medium text-fg outline-none">New list</h3>
      <ListForm initial={{ name: "", items: "", tags: [] }} submitLabel="Save"
        busy={create.isPending} error={create.error?.message ?? null}
        onSubmit={(d) => create.mutate(d)} onCancel={() => onDone(null)} />
    </section>
  );
}

