// <!-- AGENT_HEADER
// role: code
// purpose: The ONE list editor of PRODUCE (moved out of lists-tab.tsx, not
//   copied): the Lists page, the Make box's list drawer and a set chip's panel
//   all open a list with ListDetail. A list opened in place: where it came
//   from (and an AI list's request and check), the form (name, items one per
//   line, tags — PUT sends only what changed; origin and the AI record are not
//   editable), where it is used, "Archive or delete" and, on an AI list,
//   "Recreate" and "Undo recreate". Owner 2026-11-04: "I need to be able to
//   delete / edit / recreate lists in okuro make." Delete is always offered;
//   the in-page ask says first how many saved prompts lose a set and that
//   runs keep their own copy — never a browser dialog. Recreate asks the AI
//   again with the list's request and count (both editable first, the same
//   path as "Make a list with AI"); its new items replace the list's, the old
//   ones stay as one step for "Undo recreate". A typed list ("yours") or one
//   from Made has no Recreate. While a list is open its functions — Close ·
//   Looks right · Archive or delete · Recreate · Undo recreate — are the page
//   Dock's line (element mode, owner 2026-11-27, Q4: useDockOpened), never a
//   strip of its own; the form keeps its Save. ListActions are the buttons a closed list
//   offers (Edit · Delete · Recreate) — the drawer's cards and the chip's
//   panel show the same ones; each opens ListDetail at that step. Every change
//   refreshes the library and the Make box's count (useListsChanged).
//   Keyboard: every action is a button with a name; Escape closes the ask,
//   then the opened list. The words live in lib/list-words.ts.
// index: ListStart | Origin | TagChips | ListForm | TagPicker | ListActions |
//   ListDetail | WhereUsed | RemoveAsk | RecreateAsk
// AGENT_HEADER_END -->
import { useEffect, useId, useRef, useState, type Ref } from "react";
import { useMutation, useQuery, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { Archive, Check, CheckCheck, Loader2, RefreshCw, Undo2, X } from "lucide-react";
import type { DockItem } from "@/components/ui/dock";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { toast } from "@/components/ui/toast";
import { crmApi } from "@/lib/crm-api";
import { promptSetsApi, type ListUses, type PromptListRecord } from "@/lib/make-api";
import { madeWhen } from "@/lib/make-words";
import {
  beforeLine, cleanLines, listChange, plural, recreateText, removeWords, sentence, usedIn, type ListDraft,
} from "@/lib/list-words";
import { wordsText } from "@/lib/set-group";
import { LIST_ORIGIN, LISTS_KEY, escaped, useListsChanged, useLooksRight } from "./lists-query";
import { useDockOpened } from "../produce-dock";

/** Where an opened list starts: the form, the delete ask, or the recreate ask. */
export type ListStart = "edit" | "remove" | "recreate";

const usesKey = (id: string) => [...LISTS_KEY, id, "uses"] as const;
/** The compact field the produce screens use for small pickers. */
const FIELD =
  "rounded-md border border-border-subtle bg-surface-elevated px-2 py-1 text-sm text-fg focus:outline-none focus:ring-1 focus:ring-border";

/** Where the list came from, in the drawer's words; an AI list's answer and
 *  check; a list saved from a run links to that run's group (where the page
 *  can open one). */
export function Origin({ list, onOpenGroup }: { list: PromptListRecord; onOpenGroup?: (run: string) => void }) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-fg-subtle">
      <span>{LIST_ORIGIN[list.origin] ?? list.origin}</span>
      {list.origin === "ai" && list.asked != null && list.got != null && (
        <span className={list.got < list.asked ? "text-warning" : undefined}>
          asked {list.asked}, got {list.got}
        </span>
      )}
      {list.origin === "ai" && (list.checked_at ? (
        <span className="inline-flex items-center gap-1">
          <Check className="size-3" aria-hidden="true" /> looks right
        </span>
      ) : (
        <span className="text-warning">not checked yet</span>
      ))}
      {list.origin === "made" && list.source_run_id && onOpenGroup && (
        <button type="button" className="text-accent underline-offset-2 hover:underline"
          onClick={() => onOpenGroup(list.source_run_id!)}>
          Open its group
        </button>
      )}
    </div>
  );
}

export function TagChips({ tags }: { tags: string[] }) {
  if (!tags.length) return null;
  return (
    <ul className="flex flex-wrap gap-1" aria-label="Project tags">
      {tags.map((t) => (
        <li key={t} className="rounded-sm border border-border-subtle px-1.5 text-xs text-fg-muted">{t}</li>
      ))}
    </ul>
  );
}

/** The form a new list and an opened list share: name, items, tags. */
export function ListForm({
  initial,
  submitLabel,
  busy,
  error,
  dirty,
  onSubmit,
  onCancel,
}: {
  initial: ListDraft;
  submitLabel: string;
  busy: boolean;
  error: string | null;
  /** whether Save has anything to send (an opened list: something changed) */
  dirty?: (draft: ListDraft) => boolean;
  onSubmit: (draft: ListDraft) => void;
  onCancel?: () => void;
}) {
  const nameId = useId();
  const itemsId = useId();
  const [draft, setDraft] = useState<ListDraft>(initial);
  const count = cleanLines(draft.items).length;
  const ready = draft.name.trim() !== "" && (dirty ? dirty(draft) : true);
  return (
    <form className="space-y-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (ready && !busy) onSubmit(draft);
      }}>
      <div className="space-y-1">
        <label htmlFor={nameId} className="text-xs text-fg-muted">Name</label>
        <Input id={nameId} value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
      </div>
      <div className="space-y-1">
        <label htmlFor={itemsId} className="text-xs text-fg-muted">
          Items, one per line · {plural(count, "item", "items")}
        </label>
        <Textarea id={itemsId} rows={6} value={draft.items}
          onChange={(e) => setDraft({ ...draft, items: e.target.value })} />
      </div>
      <TagPicker value={draft.tags} onChange={(tags) => setDraft({ ...draft, tags })} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="xs" disabled={!ready || busy}>
          {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          {submitLabel}
        </Button>
        {onCancel && <Button type="button" variant="ghost" size="xs" onClick={onCancel}>Cancel</Button>}
      </div>
      {error && <p className="text-xs text-error" role="alert">{error}</p>}
    </form>
  );
}

/** Project tags: the active projects of the registry (the same check the
 *  server makes); a tag already on the list stays removable. */
function TagPicker({ value, onChange }: { value: string[]; onChange: (tags: string[]) => void }) {
  const id = useId();
  const projects = useQuery({
    queryKey: ["crm", "projects"],
    queryFn: () => crmApi.listProjects(),
    staleTime: 5 * 60 * 1000,
  });
  const options = (projects.data?.projects ?? []).filter((p) => !value.includes(p.id));
  return (
    <div className="space-y-1">
      <label htmlFor={id} className="text-xs text-fg-muted">Project tags</label>
      <div className="flex flex-wrap items-center gap-1">
        {value.map((t) => (
          <span key={t} className="inline-flex items-center gap-1 rounded-sm border border-border-subtle px-1.5 text-xs text-fg">
            {t}
            <button type="button" aria-label={`Remove tag ${t}`} className="text-fg-subtle hover:text-fg"
              onClick={() => onChange(value.filter((x) => x !== t))}>
              <X className="size-3" aria-hidden="true" />
            </button>
          </span>
        ))}
        {/* w-full: a native select sizes to its longest option (a project name
            can be long) and would push past the page edge — measured 905 px. */}
        <select id={id} value="" className={`${FIELD} w-full min-w-0`} aria-label="Add a project tag"
          onChange={(e) => {
            if (e.target.value) onChange([...value, e.target.value]);
          }}>
          <option value="">Add a project…</option>
          {options.map((p) => (
            <option key={p.id} value={p.id}>{p.name && p.name !== p.id ? `${p.id} · ${p.name}` : p.id}</option>
          ))}
        </select>
      </div>
      {projects.error && (
        <p className="text-xs text-warning">Could not read the projects — {projects.error.message}</p>
      )}
    </div>
  );
}

/** The buttons a closed list offers — Edit · Delete · Recreate (an AI list
 *  only) — each opening ListDetail at that step. `its`: the words a set's
 *  panel uses ("Edit its list"). */
export function ListActions({
  list,
  onOpen,
  its,
  editRef,
}: {
  list: PromptListRecord;
  onOpen: (start: ListStart) => void;
  its?: boolean;
  /** the Edit button, so focus can come back to it when the list closes */
  editRef?: Ref<HTMLButtonElement>;
}) {
  const word = (verb: string) => (its ? `${verb} its list` : verb);
  const named = (verb: string) => (its ? `${verb} the list ${list.name}` : `${verb} ${list.name}`);
  return (
    <>
      <Button ref={editRef} variant="outline" size="xs" onClick={() => onOpen("edit")} aria-label={named("Edit")}>
        {word("Edit")}
      </Button>
      <Button variant="outline" size="xs" onClick={() => onOpen("remove")} aria-label={named("Delete")}>
        {word("Delete")}
      </Button>
      {list.origin === "ai" && (
        <Button variant="outline" size="xs" onClick={() => onOpen("recreate")} aria-label={named("Recreate")}>
          {word("Recreate")}
        </Button>
      )}
    </>
  );
}

/** A list opened in place: its record, the form, where it is used, "Archive
 *  or delete" and — on an AI list — "Recreate" and "Undo recreate". `start`:
 *  which step is open first (the drawer's and the chip's Delete / Recreate
 *  open their ask straight away). Escape closes the ask first, then the list. */
export function ListDetail({
  list,
  onClose,
  onGone,
  onOpenGroup,
  start = "edit",
}: {
  list: PromptListRecord;
  /** back to where it was opened from */
  onClose: () => void;
  /** the list left this view: archived, unarchived or deleted */
  onGone: () => void;
  /** open a run's group in Made — where the page can (the Lists page) */
  onOpenGroup?: (run: string) => void;
  start?: ListStart;
}) {
  const qc = useQueryClient();
  const changed = useListsChanged();
  const ref = useRef<HTMLElement>(null);
  const headRef = useRef<HTMLHeadingElement>(null);
  const isAi = list.origin === "ai";
  const [step, setStep] = useState<null | "remove" | "recreate">(
    start === "remove" ? "remove" : start === "recreate" && isAi ? "recreate" : null);
  // A block body on purpose: Chromium 155's scrollIntoView RETURNS an object
  // (measured), and an arrow that returns it hands React a "cleanup" that is
  // not a function — closing the list then broke the page. An ask opened at
  // the start takes the focus itself (its own effect runs first).
  useEffect(() => {
    ref.current?.scrollIntoView?.({ block: "nearest" });
    if (!step) headRef.current?.focus({ preventScroll: true });
    // on mount only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const uses = useQuery({ queryKey: usesKey(list.id), queryFn: () => promptSetsApi.listUses(list.id) });
  const check = useLooksRight();
  const change = useMutation({
    mutationFn: (c: ReturnType<typeof listChange>) => promptSetsApi.changeList(list.id, c),
    onSuccess: () => {
      changed();
      toast.success("Saved");
    },
  });
  const closeStep = () => {
    setStep(null);
    headRef.current?.focus({ preventScroll: true });
  };
  const gone = (words: string) => () => {
    qc.removeQueries({ queryKey: usesKey(list.id) });
    changed();
    toast.success(words);
    onGone();
  };
  const archive = useMutation({
    mutationFn: () => (list.archived ? promptSetsApi.unarchiveList(list.id) : promptSetsApi.archiveList(list.id)),
    onSuccess: gone(list.archived ? `“${list.name}” is back in your lists` : `Archived “${list.name}”`),
  });
  const remove = useMutation({
    mutationFn: () => promptSetsApi.removeList(list.id),
    onSuccess: gone(`Deleted “${list.name}”`),
  });
  const recreate = useMutation({
    mutationFn: (body: { words: string; asked: number }) => promptSetsApi.recreateList(list.id, body),
    onSuccess: (now) => {
      changed();
      toast.success(`Recreated “${now.name}” — asked ${now.asked ?? "?"}, got ${now.got ?? "?"}`);
      setStep(null);
      headRef.current?.focus({ preventScroll: true });
    },
  });
  const undo = useMutation({
    mutationFn: () => promptSetsApi.undoRecreate(list.id),
    onSuccess: (now) => {
      changed();
      toast.success(`“${now.name}” is back as it was before the recreate`);
    },
  });
  const unchecked = isAi && !list.checked_at;
  const removeLabel = list.archived ? "Unarchive or delete" : "Archive or delete";
  const before = isAi ? list.before_recreate : null;
  // THE OPENED LIST'S LINE in the page Dock (Q4): its functions while it is open (members of the
  // page's Dock target, which holds every button of the bar)
  const line: DockItem[] = [
    { id: "list:close", icon: X, label: `Close ${list.name}`, onSelect: onClose },
    ...(unchecked ? [{ id: "list:looks-right", icon: CheckCheck, primary: true, disabled: check.isPending,
      label: `${list.name} looks right — it can run`, onSelect: () => check.mutate(list.id) }] : []),
    { id: "list:remove", icon: Archive, active: step === "remove", label: removeLabel,
      onSelect: () => (step === "remove" ? closeStep() : setStep("remove")) },
    ...(isAi ? [{ id: "list:recreate", icon: RefreshCw, active: step === "recreate", label: `Recreate ${list.name}`,
      onSelect: () => (step === "recreate" ? closeStep() : setStep("recreate")) }] : []),
    ...(before ? [{ id: "list:undo-recreate", icon: Undo2, busy: undo.isPending, label: "Undo recreate",
      onSelect: () => undo.mutate() }] : []),
  ];
  useDockOpened(`list:${list.id}`, [{ id: "act", items: line }]);
  return (
    <section ref={ref} aria-label={`List ${list.name}, open`}
      onKeyDown={(e) => {
        if (!escaped(e)) return;
        if (step) closeStep();
        else onClose();
      }}
      className="col-span-full min-w-0 space-y-4 rounded-md border border-border bg-surface-elevated p-3">
      <div className="flex items-baseline justify-between gap-2">
        <h3 ref={headRef} tabIndex={-1} className="min-w-0 truncate text-sm font-medium text-fg outline-none">
          {list.name}{list.archived ? " · archived" : ""}
        </h3>
      </div>
      <div className="space-y-1">
        <Origin list={list} onOpenGroup={onOpenGroup} />
        {isAi && list.request && (
          <p className="text-xs text-fg-muted">Asked for “{list.request}”</p>
        )}
        {unchecked && <p className="text-xs text-fg-subtle">Nothing runs with it until you say it looks right.</p>}
        {check.error && <p className="text-xs text-error">{check.error.message}</p>}
      </div>
      <ListForm key={list.updated_at}
        initial={{ name: list.name, items: list.items.join("\n"), tags: list.tags }}
        submitLabel="Save" busy={change.isPending} error={change.error?.message ?? null}
        dirty={(d) => Object.keys(listChange(list, d)).length > 0}
        onSubmit={(d) => change.mutate(listChange(list, d))} />
      <WhereUsed uses={uses} onOpenGroup={onOpenGroup} />
      {before && <p className="text-xs text-fg-muted">{beforeLine(before)}</p>}
      {undo.error && <p className="text-xs text-error" role="alert">{undo.error.message}</p>}
      {step === "remove" && (
        <RemoveAsk name={list.name} archived={!!list.archived} uses={uses}
          busy={archive.isPending || remove.isPending}
          error={archive.error?.message ?? remove.error?.message ?? null}
          onArchive={() => archive.mutate()} onDelete={() => remove.mutate()} onKeep={closeStep} />
      )}
      {step === "recreate" && (
        <RecreateAsk list={list} busy={recreate.isPending} error={recreate.error?.message ?? null}
          onRecreate={(body) => recreate.mutate(body)} onKeep={closeStep} />
      )}
    </section>
  );
}

/** The stored Prompts (by name — the Make box cannot open one yet) and the
 *  runs said yes to (with their group, where the page can open one) that use
 *  this list. */
function WhereUsed({
  uses,
  onOpenGroup,
}: {
  uses: UseQueryResult<ListUses>;
  onOpenGroup?: (run: string) => void;
}) {
  const u = uses.data;
  return (
    <section aria-label="Where it is used" className="space-y-1">
      <h4 className="text-xs font-medium text-fg-muted">Where it is used</h4>
      {uses.isLoading ? (
        <p className="text-xs text-fg-subtle">Looking…</p>
      ) : uses.error ? (
        <div className="flex flex-wrap items-center gap-2">
          <p className="text-xs text-warning">Could not read where it is used — {uses.error.message}</p>
          <Button variant="outline" size="xs" onClick={() => void uses.refetch()}>Try again</Button>
        </div>
      ) : u && (u.prompts.length || u.runs.length) ? (
        <ul className="space-y-2 text-sm text-fg">
          {u.prompts.map((p) => (
            <li key={p.id} className="min-w-0">
              <p className="truncate">Prompt “{p.name || wordsText(p.prompt)}”</p>
              <p className="text-xs text-fg-muted">set {p.sets.join(", ")}</p>
            </li>
          ))}
          {u.runs.map((r) => (
            <li key={r.id} className="min-w-0">
              <p className="truncate" title={wordsText(r.prompt)}>Run “{wordsText(r.prompt)}”</p>
              <p className="flex flex-wrap items-baseline gap-x-2 text-xs text-fg-muted">
                <span>{plural(r.count, "prompt", "prompts")} · {madeWhen(r.made_at) ?? ""} · set {r.sets.join(", ")}</span>
                {onOpenGroup && (
                  <button type="button" className="text-accent underline-offset-2 hover:underline"
                    onClick={() => onOpenGroup(r.id)} aria-label={`Open the group of run “${wordsText(r.prompt)}”`}>
                    Open its group
                  </button>
                )}
              </p>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-fg-subtle">Not used in any Prompt or run.</p>
      )}
    </section>
  );
}

/** "Archive or delete", asked inside the page: what uses the list, said
 *  first (saved prompts that lose a set, runs that keep their copy); every
 *  yes waits for the uses read.
 *  Focus starts on "Keep it" — the step that changes nothing. */
function RemoveAsk({
  name,
  archived,
  uses,
  busy,
  error,
  onArchive,
  onDelete,
  onKeep,
}: {
  name: string;
  archived: boolean;
  uses: UseQueryResult<ListUses>;
  busy: boolean;
  error: string | null;
  /** archive, or for an archived list unarchive */
  onArchive: () => void;
  onDelete: () => void;
  onKeep: () => void;
}) {
  const keepRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    keepRef.current?.focus();
  }, []);
  const u = uses.data;
  const prompts = u?.prompts.length ?? 0;
  const runs = u?.runs.length ?? 0;
  const words = removeWords(archived, prompts, runs);
  return (
    <div role="group" aria-label={`${archived ? "Unarchive or delete" : "Archive or delete"} “${name}”?`}
      className="space-y-2 rounded-md border border-error bg-error-subtle p-3">
      <p className="text-sm text-fg">{archived ? "Unarchive or delete" : "Archive or delete"} “{name}”?</p>
      {u ? (
        <>
          <p className="text-xs text-fg">
            {sentence(usedIn(prompts, runs))} {words.text}
          </p>
          {words.loses && <p className="text-xs text-warning">{words.loses}</p>}
        </>
      ) : (
        <p className="text-xs text-fg-muted">
          {uses.error ? "Where it is used could not be read, so nothing can change yet." : "Looking where it is used first…"}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button size="xs" onClick={onArchive} disabled={!u || busy}>{archived ? "Unarchive" : "Archive"}</Button>
        {u && <Button variant="destructive" size="xs" onClick={onDelete} disabled={busy}>Delete</Button>}
        <Button ref={keepRef} variant="outline" size="xs" onClick={onKeep}>Keep it</Button>
      </div>
      {error && <p className="text-xs text-error" role="alert">{error}</p>}
    </div>
  );
}

/** "Recreate", asked inside the page: the request and the count the list was
 *  made with, both editable, then the same ask as "Make a list with AI".
 *  Focus starts on the request. A failed answer shows its sentence and
 *  changes nothing. */
function RecreateAsk({
  list,
  busy,
  error,
  onRecreate,
  onKeep,
}: {
  list: PromptListRecord;
  busy: boolean;
  error: string | null;
  onRecreate: (body: { words: string; asked: number }) => void;
  onKeep: () => void;
}) {
  const wordsId = useId();
  const askedId = useId();
  const wordsRef = useRef<HTMLInputElement>(null);
  const [words, setWords] = useState(list.request ?? list.name);
  const [asked, setAsked] = useState(list.asked ?? Math.max(1, list.items.length));
  useEffect(() => {
    wordsRef.current?.focus();
  }, []);
  return (
    <form role="group" aria-label={`Recreate “${list.name}”?`}
      className="space-y-2 rounded-md border border-accent bg-surface-subtle p-3"
      onSubmit={(e) => {
        e.preventDefault();
        if (words.trim() && !busy) onRecreate({ words: words.trim(), asked });
      }}>
      <p className="text-sm text-fg">Recreate “{list.name}”?</p>
      <p className="text-xs text-fg">{recreateText(list.items.length)}</p>
      <div className="space-y-1">
        <label htmlFor={wordsId} className="text-xs text-fg-muted">What the list is for</label>
        <Input ref={wordsRef} id={wordsId} value={words} onChange={(e) => setWords(e.target.value)} />
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <label className="text-xs text-fg-muted" htmlFor={askedId}>How many items</label>
        <input id={askedId} type="number" min={1} max={100} inputMode="numeric" value={asked}
          className="w-16 rounded border border-border bg-transparent px-1.5 py-0.5 text-sm text-fg"
          onChange={(e) => setAsked(Math.max(1, Math.round(Number(e.target.value)) || 1))} />
      </div>
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="xs" disabled={!words.trim() || busy}>
          {busy ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
          Recreate the list
        </Button>
        <Button type="button" variant="outline" size="xs" onClick={onKeep}>Keep it</Button>
      </div>
      {error && <p className="text-xs text-error" role="alert">{error}</p>}
    </form>
  );
}
