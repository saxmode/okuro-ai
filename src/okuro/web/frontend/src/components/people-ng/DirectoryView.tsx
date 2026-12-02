/**
 * DIRECTORY — search first, a list you can scan, a peek beside it (r1 FINAL
 * §7; R1-D1 = C).
 *
 *   locked     the agent rows (`GET /map`): name, active hats, relation word,
 *              scope — searched here, over exactly those fields
 *   unlocked   the owner rows (`GET /owner/persons?q=`): + how you know them,
 *              last touch, profile state — searched on the server, notes
 *              included (notes are never sent in the list)
 *
 * Row slots are fixed: initials · name · how you know them · last touch ·
 * profile state in one word. Groups: Work by company, then Private and Test
 * records collapsed (B2 `scope()`). Filters: All · Work · Private · Test ·
 * Possible duplicates.
 *
 * Unlocked, one line under the toolbar says how much the retired People page
 * still stores (owner-only counts, W2b) and where each person's list is.
 *
 * KEYS, AND WHERE THEY LISTEN. `/` focuses the search — bound on this leaf's
 * root, so only with focus inside it, and never from inside a field. j/k (or
 * the arrows), Enter (peek), Shift+Enter
 * (the page) and Esc are bound on the list itself, so they can never collide
 * with typing (the owner removed Shift+A/D for exactly that, `shell/App.tsx`).
 */

import { useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useNavigate } from "react-router";
import { ChevronDown, ChevronRight, FileInput, FilePlus, Search, UserPlus, Users } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { Segmented } from "@/components/ui/segmented";
import { SidePanel } from "@/components/ui/side-panel";
import { toast } from "@/components/ui/toast";
import { peopleApi } from "@/lib/people-api";
import { RELATION_TYPES, type RelationTypeEnum } from "@/lib/people-ng-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { legacyNotice } from "./capture/words";
import { useOwnerMutation, useOwnerSession } from "./owner/session";
import { Choice, ErrorBox, Field, Loading, errorText, useInvalidateNg } from "./parts";
import { PersonPeek } from "./person/PersonPage";
import { groupRows, knowsLine, possibleDuplicates, type DirRow } from "./person/directory-model";
import { initials, lastTouchList, personPath, profileState } from "./person/model";
import { ImportAnswersDialog } from "./profile/ImportAnswersDialog";
import { SelfformSend } from "./profile/SelfformSend";
import { useLegacySourceCounts, useOwnerDirectory, useRoleMap } from "./queries";
import { filterPersons } from "./words";

type Filter = "all" | "work" | "private" | "test" | "duplicates";

/** The search value, settled for 250 ms before the server sees it. */
function useSettled(value: string, ms = 250): string {
  const [v, setV] = useState(value);
  useEffect(() => {
    const id = window.setTimeout(() => setV(value), ms);
    return () => window.clearTimeout(id);
  }, [value, ms]);
  return v;
}

/**
 * `/` → search, bound on the leaf root's onKeyDown: only with focus inside
 * this leaf, never in a field. No window-level single key (review m6; the
 * owner's ruling in shell/App.tsx) — on a CH layout `/` is Shift+7.
 */
function slashToSearch(e: KeyboardEvent<HTMLElement>, input: HTMLInputElement | null): void {
  if (e.key !== "/" || e.metaKey || e.ctrlKey || e.altKey) return;
  const t = e.target as HTMLElement;
  if (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable) return;
  e.preventDefault();
  input?.focus();
}


function AddPersonDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (o: boolean) => void }) {
  const navigate = useNavigate();
  const invalidate = useInvalidateNg();
  const [name, setName] = useState("");
  const [relation, setRelation] = useState<string>("professional");
  // CO-PRESENCE: the form's steps of okuro's guide ("how do I add a person?").
  const { ref: coNameRef } = useCopresenceTarget("ui:people.add-name", "Name");
  const { ref: coConfirmRef } = useCopresenceTarget("ui:people.add-confirm", "Add person");
  const create = useOwnerMutation({
    mutationFn: () => peopleApi.create({ display_name: name.trim(), relation_type: relation as RelationTypeEnum }),
    onSuccess: (p) => {
      toast.success(`${p.display_name} added`);
      invalidate();
      onOpenChange(false);
      setName("");
      navigate(personPath(p.id));
    },
  });
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="sm:max-w-md" data-testid="add-person">
        <DialogHeader>
          <DialogTitle>Add a person</DialogTitle>
          <DialogDescription>Their page opens next: add hats, channels and what you know there.</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (name.trim() && !create.isPending) create.mutate();
          }}
        >
          <Field label="Name">
            <Input ref={coNameRef} className="h-8" value={name} onChange={(e) => setName(e.target.value)} autoFocus required />
          </Field>
          <Field label="Relation to you">
            <Choice value={relation} onChange={setRelation} options={RELATION_TYPES.map((t) => ({ value: t, label: t }))} ariaLabel="Relation to you" />
          </Field>
          {create.isError && (
            <p role="alert" className="text-xs text-error">
              {errorText(create.error)}
            </p>
          )}
        </form>
        <DialogFooter>
          <Button variant="ghost" size="sm" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button ref={coConfirmRef} size="sm" disabled={!name.trim() || create.isPending} onClick={() => create.mutate()}>
            <UserPlus className="h-3.5 w-3.5" />
            Add person
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

function Row({ r, selected, dup, onSelect }: { r: DirRow; selected: boolean; dup: boolean; onSelect: () => void }) {
  const state = r.profile !== undefined ? profileState(r.profile) : null;
  // CO-PRESENCE: okuro's blob can come to this person (`person:<id>`, the key its tools produce).
  const { ref: coRef } = useCopresenceTarget(`person:${r.id}`);
  return (
    <li>
      <button
        ref={coRef}
        type="button"
        data-row={r.id}
        onClick={onSelect}
        aria-current={selected ? "true" : undefined}
        className={cn(
          "flex w-full items-center gap-2.5 rounded-md px-2.5 py-2 text-left transition-colors focus-visible:outline-2 focus-visible:outline-offset-[-2px]",
          selected ? "bg-accent-subtle" : "hover:bg-surface-elevated",
        )}
      >
        <span
          aria-hidden
          className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full border border-border text-xs font-semibold text-fg"
        >
          {initials(r.display_name)}
        </span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-sm font-medium text-fg">{r.display_name}</span>
            {r.last_touch !== undefined && <span className="shrink-0 text-xs text-fg-muted">{lastTouchList(r.last_touch)}</span>}
          </span>
          <span className="flex items-center gap-2">
            <span className="min-w-0 flex-1 truncate text-xs text-fg-muted">{knowsLine(r)}</span>
            {state && (
              <span className="shrink-0 text-xs text-fg-muted">
                {state.word}
                {state.count > 0 ? ` · ${state.count}` : ""}
              </span>
            )}
          </span>
          {dup && <span className="text-xs text-fg-muted">possible duplicate</span>}
        </span>
      </button>
    </li>
  );
}

export function DirectoryView({
  selectedId,
  onSelect,
}: {
  selectedId: string | null;
  onSelect: (id: string | null) => void;
}) {
  const navigate = useNavigate();
  const { unlocked, requestUnlock } = useOwnerSession();
  const mapQ = useRoleMap();
  const [query, setQuery] = useState("");
  const settled = useSettled(query);
  const ownerQ = useOwnerDirectory(settled);
  // The owner-only counts of the retired People page's data (W2b), said once, here.
  const legacy = legacyNotice(useLegacySourceCounts().data);
  const [filter, setFilter] = useState<Filter>("all");
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});
  const [blankOpen, setBlankOpen] = useState(false);
  const [importing, setImporting] = useState(false);
  const [adding, setAdding] = useState(false);
  const search = useRef<HTMLInputElement>(null);
  // CO-PRESENCE: the controls okuro can SHOW here (ui_point) — v1's names, so
  // the chat agent's "how do I add a person" points keep landing.
  const { ref: coAddRef } = useCopresenceTarget("ui:people.add", "Add a person");
  const { ref: coSearchRef } = useCopresenceTarget("ui:people.search", "Search people");
  const { ref: coSurveyRef } = useCopresenceTarget("ui:people.survey", "Download a blank form");
  const { ref: coImportRef } = useCopresenceTarget("ui:people.import", "Import returned answers");
  const list = useRef<HTMLDivElement>(null);

  // Locked: the agent rows, filtered here. Unlocked: the owner rows, searched on the server.
  const all: DirRow[] = useMemo(() => {
    if (unlocked && ownerQ.data) return ownerQ.data.people;
    return filterPersons(mapQ.data?.persons ?? [], query);
  }, [unlocked, ownerQ.data, mapQ.data, query]);
  const total = mapQ.data?.persons.length ?? 0;
  const dups = useMemo(() => possibleDuplicates(all), [all]);
  const shown = useMemo(() => {
    switch (filter) {
      case "work":
        return all.filter((r) => r.scope === "professional");
      case "private":
        return all.filter((r) => r.scope === "private");
      case "test":
        return all.filter((r) => r.scope === "synthetic");
      case "duplicates":
        return all.filter((r) => dups.has(r.id));
      default:
        return all;
    }
  }, [all, filter, dups]);
  const groups = useMemo(() => groupRows(shown), [shown]);
  const isOpen = (g: { key: string; collapsed: boolean }) => openGroups[g.key] ?? (!g.collapsed || filter !== "all");
  const loading = unlocked ? ownerQ.isLoading && !ownerQ.data : mapQ.isLoading;
  const error = unlocked ? ownerQ.error : mapQ.error;

  const ownerOnly = (fn: () => void) => () => (unlocked ? fn() : requestUnlock());

  const onListKey = (e: KeyboardEvent<HTMLDivElement>) => {
    const rows = Array.from(list.current?.querySelectorAll<HTMLButtonElement>("button[data-row]") ?? []);
    const i = rows.indexOf(document.activeElement as HTMLButtonElement);
    if (e.key === "j" || e.key === "ArrowDown") {
      e.preventDefault();
      rows[Math.min(rows.length - 1, i + 1)]?.focus();
    } else if (e.key === "k" || e.key === "ArrowUp") {
      e.preventDefault();
      if (i <= 0) search.current?.focus();
      else rows[i - 1]?.focus();
    } else if (e.key === "Enter" && e.shiftKey && i >= 0) {
      e.preventDefault();
      navigate(personPath(rows[i]!.dataset.row!));
    } else if (e.key === "Escape") {
      onSelect(null);
      search.current?.focus();
    }
  };

  const counts = {
    all: all.length,
    work: all.filter((r) => r.scope === "professional").length,
    private: all.filter((r) => r.scope === "private").length,
    test: all.filter((r) => r.scope === "synthetic").length,
    duplicates: dups.size,
  };

  return (
    // `.sh-bounded`: the frame's leaf box, not `h-full` (see RoleMapView).
    <div onKeyDown={(e) => slashToSearch(e, search.current)} className="@container sh-bounded flex min-h-0 overflow-hidden">
      <div className="flex w-full min-w-0 flex-col border-r border-border md:w-96 md:shrink-0">
        <div className="flex flex-col gap-2 border-b border-border p-3">
          <div ref={coSearchRef} className="relative">
            <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-fg-subtle" />
            <Input
              ref={search}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "ArrowDown") {
                  e.preventDefault();
                  list.current?.querySelector<HTMLButtonElement>("button[data-row]")?.focus();
                }
              }}
              placeholder={unlocked ? "Search people, hats, notes" : "Search people and hats"}
              aria-label="Search people"
              aria-keyshortcuts="/"
              className="h-8 pr-8 pl-8"
            />
            <kbd className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-xs text-fg-muted">/</kbd>
          </div>
          <Segmented
            ariaLabel="Which people"
            value={filter}
            onChange={(v) => setFilter(v as Filter)}
            options={[
              { label: "All", value: "all", count: counts.all },
              { label: "Work", value: "work", count: counts.work },
              { label: "Private", value: "private", count: counts.private },
              { label: "Test", value: "test", count: counts.test },
              { label: "Possible duplicates", value: "duplicates", count: counts.duplicates },
            ]}
          />
          <div className="flex flex-wrap items-center gap-1">
            {total > 0 && (
              <span className="text-xs text-fg-muted">
                {shown.length === total ? `${total} people` : `${shown.length} of ${total} people`}
              </span>
            )}
            <span className="flex-1" />
            <Button ref={coAddRef} size="xs" variant="ghost" onClick={ownerOnly(() => setAdding(true))}>
              <UserPlus className="h-3 w-3" />
              Add person
            </Button>
            <Button ref={coSurveyRef} size="xs" variant="ghost" aria-expanded={blankOpen} onClick={ownerOnly(() => setBlankOpen((o) => !o))}>
              <FilePlus className="h-3 w-3" />
              Blank form
            </Button>
            <Button ref={coImportRef} size="xs" variant="ghost" onClick={ownerOnly(() => setImporting(true))}>
              <FileInput className="h-3 w-3" />
              Import answers
            </Button>
          </div>
          {legacy && (
            <p role="note" className="text-2xs text-fg-muted" data-testid="legacy-notice">
              {legacy}
            </p>
          )}
          {blankOpen && <SelfformSend target={{ kind: "blank" }} onDone={() => setBlankOpen(false)} />}
          <ImportAnswersDialog open={importing} onOpenChange={setImporting} onOpenPerson={(id) => onSelect(id)} />
          <AddPersonDialog open={adding} onOpenChange={setAdding} />
        </div>
        <div ref={list} onKeyDown={onListKey} className="sh-bounded-scroll min-h-0 flex-1 overflow-y-auto p-2" data-testid="directory-list">
          {loading ? (
            <Loading label="Loading people…" />
          ) : error ? (
            <ErrorBox what="people" error={error} onRetry={() => (unlocked ? ownerQ.refetch() : mapQ.refetch())} />
          ) : total === 0 ? (
            <EmptyState
              bare
              icon={<Users className="h-8 w-8" />}
              title="No people yet"
              description="Add the people you work and live with; their page holds hats, channels and what you know."
              action={
                <Button size="sm" variant="outline" onClick={ownerOnly(() => setAdding(true))}>
                  <UserPlus className="h-3.5 w-3.5" />
                  Add person
                </Button>
              }
            />
          ) : shown.length === 0 ? (
            <p className="px-2 py-6 text-center text-xs text-fg-muted">
              {query ? `No one matches “${query}”.` : "No one here."} Clear the search or the filter to see all {total}.
            </p>
          ) : (
            <div className="flex flex-col gap-3">
              {groups.map((g) => (
                <section key={g.key} aria-label={g.title}>
                  <button
                    type="button"
                    className="flex w-full items-center gap-1 px-1 py-1 text-left text-xs font-semibold text-fg-muted"
                    aria-expanded={isOpen(g)}
                    onClick={() => setOpenGroups((o) => ({ ...o, [g.key]: !isOpen(g) }))}
                  >
                    {isOpen(g) ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
                    {g.title}
                    <span className="font-normal text-fg-muted">{g.rows.length}</span>
                  </button>
                  {isOpen(g) && (
                    <ul className="flex flex-col gap-0.5">
                      {g.rows.map((r) => (
                        <Row key={r.id} r={r} selected={r.id === selectedId} dup={dups.has(r.id)} onSelect={() => onSelect(r.id)} />
                      ))}
                    </ul>
                  )}
                </section>
              ))}
            </div>
          )}
        </div>
        <p className="hidden border-t border-border px-3 py-1.5 text-xs text-fg-muted md:block">
          j / k move · Enter peek · Shift+Enter page · Esc close · / search
        </p>
      </div>

      <SidePanel
        side="right"
        desktopClassName="flex min-w-0 flex-1 flex-col overflow-hidden bg-surface"
        contentClassName="p-0"
        sheetClassName="w-[min(560px,94vw)]"
        open={selectedId != null}
        onOpenChange={(open) => !open && onSelect(null)}
        title="Person"
      >
        {selectedId ? (
          <PersonPeek personId={selectedId} onClose={() => onSelect(null)} />
        ) : (
          <div className="flex h-full items-center justify-center p-6 text-center text-sm text-fg-muted">
            {total > 0 ? "Select a person to peek. Shift+Enter, or Open page, reads them in full." : ""}
          </div>
        )}
      </SidePanel>
    </div>
  );
}
