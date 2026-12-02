// <!-- AGENT_HEADER
// role: code
// purpose: The Make box's words with chips (okuro-produce plan 98062cf7
//   Screen 1). With NO sets it IS today's Textarea — same element, value and
//   submit path. Mark words -> "Make a set": the marked words become a set
//   whose new list starts with them, so the prompt still reads as a sentence.
//   A list card dropped on a chip points that set at the list; dropped on a
//   word it makes that word a set of the list; "Use" does the same without a
//   drag. With sets, the words are a CodeMirror 6 field whose sets are atomic
//   widgets (Backspace removes a whole chip, arrows jump over it); the chips
//   are React (set-chip) rendered into the widgets. A chip opens the one rule
//   editor. Every edit goes through lib/prompt-sets on the ONE Prompt.
//   Without a pointer: mark words with the keyboard -> Ctrl+E / Cmd+E (or the
//   button) makes the set; Tab reaches each chip by its name; Enter opens its
//   rule editor, Backspace / Delete takes it back to words; Escape closes the
//   editor and the words take the focus again. A set whose list was deleted
//   (`gone`; owner 2026-10-19 "B: Prompts never block") says so on its chip,
//   with "pick another list" (the drawer, bound to that set — onPickList) and
//   "remove the set"; pointing it at a list keeps only the weights and
//   exclusions the new list holds (lib/prompt-sets bindList). The open
//   chip's panel offers "Edit its list" · "Delete its list" · "Recreate its
//   list" (an AI list) for a library list — the ONE list editor
//   (list-editor.tsx ListDetail) opens in the panel (owner 2026-11-04).
//   ANY NUMBER OF SETS: the drawer's "Use" always ADDS a set (marked words,
//   the cursor, the end); an open rule editor is never its target. An
//   existing set reads another list only when the person names it: a list
//   dropped on its chip, the drawer bound by "pick another list" (a set whose
//   list was deleted), or "Choose another list" in its panel ("Use for
//   “<set>”" on each other list).
// index: SetsState | FieldList | PromptFieldHandle | isMakeSetKey | PromptField | SetPanel | OtherLists |
//   ChipEditor | WidgetHosts
// AGENT_HEADER_END -->
import {
  forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState, useSyncExternalStore,
  type DragEvent, type ReactNode, type SyntheticEvent,
} from "react";
import { createPortal } from "react-dom";
import { useQueryClient } from "@tanstack/react-query";
import { Annotation, EditorState } from "@codemirror/state";
import {
  Decoration, EditorView, MatchDecorator, ViewPlugin, WidgetType, keymap,
  type DecorationSet, type ViewUpdate,
} from "@codemirror/view";
import { defaultKeymap, history, historyKeymap } from "@codemirror/commands";
import { Loader2, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import {
  promptSetsApi, type ListOrigin, type PromptListBody, type PromptListRecord, type PromptModel,
} from "@/lib/make-api";
import {
  MARK, appendSet, bindList, docOf, makeSet, newPickSeed, newSetId, plainPrompt, setSlot, touchesSet,
  trimRange, unsetSet, withDoc, wordAt, WORD_CHAR,
} from "@/lib/prompt-sets";
import { LIST_DELETED } from "@/lib/make-words";
import { LIST_DRAG, SetChip, hasListDrag } from "./set-chip";
import { RuleEditor } from "./rule-editor";
import { ListActions, ListDetail, type ListStart } from "./list-editor";
import { LISTS_KEY } from "./lists-query";
import { errorParts } from "@/lib/error-toast";

/** The Make box's Prompt while it has sets, and the lists made from marked
 *  words that are not in the library yet (sent with the request). */
export interface SetsState {
  prompt: PromptModel;
  drafts: Record<string, PromptListBody>;
}

/** A list as the field shows it: the library's, or a draft. */
export interface FieldList {
  name: string;
  items: string[];
  origin: ListOrigin | "draft";
  /** an AI list said "Looks right" to (always true for the others) */
  checked: boolean;
  /** a library list (live or archived): its record, which the list editor opens */
  record?: PromptListRecord;
}

export interface PromptFieldHandle {
  /** "Use" on a list card: a NEW set — on the marked words, at the cursor,
   *  else at the end. Only an explicit `setId` (the drawer bound by "pick
   *  another list") points an existing set at the list. An open rule editor
   *  is never a target. */
  place: (listId: string, setId?: string) => void;
  /** a set back to plain words (the canvas's "remove the set" goes here too) */
  unset: (setId: string) => void;
}

/** The lists a field reads: the library's and the drafts, by id. */
export function fieldLists(library: PromptListRecord[], drafts: Record<string, PromptListBody>): Record<string, FieldList> {
  const out: Record<string, FieldList> = {};
  for (const l of library) {
    out[l.id] = { name: l.name, items: l.items, origin: l.origin, checked: l.origin !== "ai" || !!l.checked_at, record: l };
  }
  for (const d of Object.values(drafts)) out[d.id] = { name: d.name, items: d.items, origin: "draft", checked: true };
  return out;
}

/** Ctrl+E / Cmd+E: the marked words become a set. Only while words are
 *  marked — otherwise the key is left alone (a shortcut never steals typing). */
export function isMakeSetKey(e: { key: string; metaKey: boolean; ctrlKey: boolean; altKey: boolean; shiftKey: boolean }): boolean {
  return (e.metaKey || e.ctrlKey) && !e.altKey && !e.shiftKey && e.key.toLowerCase() === "e";
}

function newDraftId(drafts: Record<string, PromptListBody>): string {
  let i = Object.keys(drafts).length + 1;
  while (drafts[`draft-${i}`]) i++;
  return `draft-${i}`;
}

/** The character a point over a textarea falls on (null where the browser cannot say). */
function textareaOffsetAt(el: HTMLTextAreaElement, x: number, y: number): number | null {
  const doc = el.ownerDocument as Document & {
    caretPositionFromPoint?: (x: number, y: number) => { offsetNode: Node; offset: number } | null;
  };
  const p = doc.caretPositionFromPoint?.(x, y);
  return p && p.offsetNode === el ? p.offset : null;
}

export const PromptField = forwardRef<PromptFieldHandle, {
  words: string;
  onWords: (words: string) => void;
  sets: SetsState | null;
  onSets: (sets: SetsState | null) => void;
  library: PromptListRecord[];
  /** ids of lists that were deleted: their sets say so and offer a fix */
  gone?: ReadonlySet<string>;
  /** "pick another list" on a set whose list was deleted */
  onPickList?: (setId: string) => void;
  placeholder: string;
  label: string;
}>(function PromptField({ words, onWords, sets, onSets, library, gone, onPickList, placeholder, label }, ref) {
  const [sel, setSel] = useState<[number, number]>([0, 0]);
  // Where the person last put the cursor (a collapsed selection), so "Use" can
  // place a list there — touch has no drag (class fix 2026-11-01); null = none yet.
  const caret = useRef<number | null>(null);
  const noteSel = (from: number, to: number) => {
    setSel([from, to]);
    caret.current = from === to ? from : null;
  };
  const [openSet, setOpenSet] = useState<string | null>(null);
  const box = useRef<HTMLDivElement | null>(null);
  const area = useRef<HTMLTextAreaElement | null>(null);
  // CO-PRESENCE: the words are a step of okuro's guide ("Describe what you want"); the
  // field keeps its own ref (the handle), the target rides on the same element.
  const { ref: coWordsRef } = useCopresenceTarget("ui:produce.words", label);
  const areaRef = useCallback((el: HTMLTextAreaElement | null) => {
    area.current = el;
    return coWordsRef(el);
  }, [coWordsRef]);
  // THE MARKED WORDS OF THE TEXTAREA, read from the browser's own events. A
  // touch selection (long-press, handles) fires `select` / `selectionchange`
  // but no mouseup or keyup, and React's onSelect missed it in a touch run
  // (MEASURED, Chromium 155 at 390): "Make a set" never appeared.
  const plain = !sets;
  useEffect(() => {
    const ta = area.current;
    if (!plain || !ta) return;
    const read = () => noteSel(ta.selectionStart, ta.selectionEnd);
    const fromDocument = () => {
      if (document.activeElement === ta) read();
    };
    ta.addEventListener("select", read);
    ta.addEventListener("selectionchange", read);
    document.addEventListener("selectionchange", fromDocument);
    return () => {
      ta.removeEventListener("select", read);
      ta.removeEventListener("selectionchange", read);
      document.removeEventListener("selectionchange", fromDocument);
    };
  }, [plain]);
  /** back to the words (after a chip went, or the panel closed by key) */
  const focusWords = () => requestAnimationFrame(() =>
    box.current?.querySelector<HTMLElement>(".cm-content, textarea")?.focus());
  const lists = useMemo(() => fieldLists(library, sets?.drafts ?? {}), [library, sets?.drafts]);
  const doc = sets ? docOf(sets.prompt) : words;
  const [a, b] = trimRange(doc, sel[0], sel[1]);
  const marked = b > a && !touchesSet(doc, a, b) ? doc.slice(a, b) : "";

  /** The Prompt after an edit: chips while it has sets, plain words again without. */
  function commit(p: PromptModel, drafts: Record<string, PromptListBody> = sets?.drafts ?? {}) {
    if (p.sets.length) {
      const used = new Set(p.sets.map((s) => s.list));
      onSets({ prompt: p, drafts: Object.fromEntries(Object.entries(drafts).filter(([id]) => used.has(id))) });
    } else {
      onSets(null);
      onWords(docOf(p));
    }
    if (openSet && !p.sets.some((s) => s.id === openSet)) setOpenSet(null);
  }

  const start = () => sets?.prompt ?? plainPrompt(words, newPickSeed());

  /** The marked range [from, to) of the field text becomes a set whose new list starts with it. */
  function makeSetFrom(from: number, to: number): boolean {
    const [x, y] = trimRange(doc, from, to);
    if (!(y > x) || touchesSet(doc, x, y)) return false;
    const word = doc.slice(x, y);
    const p = start();
    const drafts = { ...(sets?.drafts ?? {}) };
    const list = newDraftId(drafts);
    drafts[list] = { id: list, name: word, items: [word] };
    const id = newSetId(p);
    commit(makeSet(p, x, y, { id, name: word, list }), drafts);
    setSel([0, 0]);
    setOpenSet(id);
    return true;
  }
  const makeSetFromMarked = () => makeSetFrom(a, b);

  /** A list placed on a set (only when the person named it: a drop on its
   *  chip, the drawer bound to it), on the word at `pos`, between words, or —
   *  as a new set every time — on the marked words, at the cursor, at the end.
   *  A set's open rule editor is not a target (owner 2026-11-04: it made the
   *  third list REPLACE one, "only two lists per prompt"). */
  function place(listId: string, at?: { setId: string } | { pos: number | null }) {
    const items = lists[listId]?.items ?? [];
    const name = lists[listId]?.name ?? "list";
    const p = start();
    const d = docOf(p);
    if (at && "setId" in at) return commit(bindList(p, at.setId, listId, items));
    const id = newSetId(p);
    if (at && "pos" in at && at.pos !== null) {
      const w = wordAt(d, at.pos);
      return commit(w
        ? makeSet(p, w[0], w[1], { id, name: d.slice(w[0], w[1]), list: listId })
        : makeSet(p, at.pos, at.pos, { id, name, list: listId }));
    }
    if (!at && marked) {
      setSel([0, 0]);
      return commit(makeSet(p, a, b, { id, name: marked, list: listId }));
    }
    if (!at && caret.current !== null && caret.current <= d.length) {
      // "Use" with the cursor in the words (touch has no drag): inside a word,
      // that word becomes the set, as a drop on it does; between words, the set
      // goes in there, spaced off its neighbours
      const pos = caret.current;
      caret.current = null;
      const word = (i: number) => i >= 0 && i < d.length && WORD_CHAR.test(d[i]!);
      if (word(pos - 1) && word(pos)) return place(listId, { pos });
      const before = word(pos - 1) ? " " : "";
      const after = word(pos) ? " " : "";
      const q = withDoc(p, d.slice(0, pos) + before + after + d.slice(pos));
      const at2 = pos + before.length;
      return commit(makeSet(q, at2, at2, { id, name, list: listId }));
    }
    commit(appendSet(p, { name, list: listId }));
  }

  useImperativeHandle(ref, () => ({
    place: (listId, setId) => place(listId, setId ? { setId } : undefined),
    unset: (setId) => unset(setId),
  }));

  function unset(setId: string) {
    if (!sets) return;
    const s = sets.prompt.sets.find((x) => x.id === setId);
    if (!s) return;
    const back = s.rule === "fixed" && s.fixed ? s.fixed : lists[s.list]?.items[0] ?? s.name;
    commit(unsetSet(sets.prompt, setId, back));
    focusWords();
  }

  const readSel = (e: SyntheticEvent<HTMLTextAreaElement>) =>
    noteSel(e.currentTarget.selectionStart, e.currentTarget.selectionEnd);

  return (
    <div className="space-y-2" ref={box}>
      {sets ? (
        <ChipEditor
          doc={doc}
          label={label}
          onMakeSetKey={makeSetFromMarked}
          onDoc={(next) => commit(withDoc(sets.prompt, next))}
          onSelection={(from, to) => noteSel(from, to)}
          onDropAt={(listId, pos) => place(listId, { pos })}
          chip={(setId) => {
            const s = sets.prompt.sets.find((x) => x.id === setId);
            if (!s) return null;
            const L = lists[s.list];
            return (
              <SetChip
                set={s}
                listName={L?.name ?? "—"}
                size={L?.items.length ?? 0}
                slot={setSlot(sets.prompt, s.id)}
                open={openSet === s.id}
                waiting={!!L && !L.checked}
                lost={!!gone?.has(s.list)}
                onPick={onPickList ? () => onPickList(s.id) : undefined}
                onOpen={() => setOpenSet((o) => (o === s.id ? null : s.id))}
                onUnset={() => unset(s.id)}
                onDropList={(listId) => place(listId, { setId: s.id })}
              />
            );
          }}
        />
      ) : (
        <Textarea
          ref={areaRef}
          value={words}
          onChange={(e) => onWords(e.target.value)}
          onMouseUp={readSel}
          onKeyUp={readSel}
          onKeyDown={(e) => {
            if (!isMakeSetKey(e)) return;
            // the selection as it is now, not as the last key-up saw it
            if (makeSetFrom(e.currentTarget.selectionStart, e.currentTarget.selectionEnd)) e.preventDefault();
          }}
          onDragOver={(e: DragEvent<HTMLTextAreaElement>) => {
            if (hasListDrag(e)) e.preventDefault();
          }}
          onDrop={(e: DragEvent<HTMLTextAreaElement>) => {
            const listId = e.dataTransfer.getData(LIST_DRAG);
            if (!listId) return;
            e.preventDefault();
            // the word under the pointer; where the browser cannot say, at the end
            place(listId, { pos: textareaOffsetAt(e.currentTarget, e.clientX, e.clientY) });
          }}
          rows={4}
          placeholder={placeholder}
          aria-label={label}
          className="min-h-32 text-base"
        />
      )}
      {marked && (
        <Button variant="outline" size="xs" onMouseDown={(e) => e.preventDefault()} onClick={makeSetFromMarked}
          aria-keyshortcuts="Control+E Meta+E"
          title="The marked words become a set; its list starts with them (Ctrl+E · ⌘E)">
          <Plus aria-hidden="true" /> Make a set from “{marked}”
        </Button>
      )}
      {sets && openSet && (
        <SetPanel
          key={openSet}
          sets={sets}
          setId={openSet}
          lists={lists}
          gone={gone}
          onPrompt={(p) => commit(p)}
          onSets={(s) => commit(s.prompt, s.drafts)}
          onClose={(byKey) => {
            setOpenSet(null);
            if (byKey) focusWords();
          }}
        />
      )}
    </div>
  );
});

/** The open chip: its list (a draft's items are written here) and the rule
 *  editor. The canvas (P7) opens the same panel from a set's port.
 *  "Choose another list" lists the other lists right here, each with "Use for
 *  “<set>”" — the explicit way an existing set reads another list (the
 *  drawer's Use always adds a set). */
export function SetPanel({
  sets,
  setId,
  lists,
  gone,
  onPrompt,
  onSets,
  onClose,
}: {
  sets: SetsState;
  setId: string;
  lists: Record<string, FieldList>;
  /** ids of lists that were deleted */
  gone?: ReadonlySet<string>;
  onPrompt: (p: PromptModel) => void;
  onSets: (s: SetsState) => void;
  /** byKey: closed with Escape — the words take the focus back */
  onClose: (byKey?: boolean) => void;
}) {
  const qc = useQueryClient();
  const set = sets.prompt.sets.find((s) => s.id === setId);
  const draft = set ? sets.drafts[set.list] : undefined;
  const [lines, setLines] = useState(draft ? draft.items.join("\n") : "");
  const [listName, setListName] = useState(draft?.name ?? "");
  const [keeping, setKeeping] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // its library list opened in the list editor, at which step
  const [editing, setEditing] = useState<ListStart | null>(null);
  const [choosing, setChoosing] = useState(false);
  if (!set) return null;
  const L = lists[set.list];
  const record = !draft && !gone?.has(set.list) ? L?.record : undefined;
  const itemsById = Object.fromEntries(Object.entries(lists).map(([id, l]) => [id, l.items]));

  function writeItems(text: string) {
    setLines(text);
    if (!draft) return;
    const items = text.split("\n").map((t) => t.trim()).filter(Boolean);
    onSets({ ...sets, drafts: { ...sets.drafts, [draft.id]: { ...draft, items } } });
  }

  async function keep() {
    if (!draft) return;
    setKeeping(true);
    setError(null);
    try {
      const rec = await promptSetsApi.createList({ name: listName.trim() || draft.name, items: draft.items });
      const prompt = { ...sets.prompt, sets: sets.prompt.sets.map((s) => (s.list === draft.id ? { ...s, list: rec.id } : s)) };
      const drafts = { ...sets.drafts };
      delete drafts[draft.id];
      await qc.invalidateQueries({ queryKey: LISTS_KEY });
      onSets({ prompt, drafts });
    } catch (e) {
      setError(errorParts(e).message);
    } finally {
      setKeeping(false);
    }
  }

  return (
    <section className="space-y-4 rounded-md border border-border-subtle bg-surface-elevated p-4" aria-label={`Set ${set.name}`}
      onKeyDown={(e) => {
        if (e.key !== "Escape") return;
        e.stopPropagation();
        onClose(true);
      }}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-sm text-fg">
          <span className="font-medium" style={{ color: `var(--${setSlot(sets.prompt, set.id)})` }}>{set.name}</span>
          {gone?.has(set.list)
            ? <span className="text-warning"> · {LIST_DELETED}</span>
            : <span className="text-fg-muted"> · from {L?.name ?? "a list that is not there"} · {L?.items.length ?? 0}</span>}
        </p>
        <Button variant="ghost" size="xs" onClick={() => onClose()}>Done</Button>
      </div>
      {!editing && (
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" size="xs" aria-expanded={choosing} onClick={() => setChoosing((c) => !c)}
            aria-label={`Choose another list for ${set.name}`}>
            Choose another list
          </Button>
          {record && <ListActions list={record} its onOpen={setEditing} />}
        </div>
      )}
      {choosing && !editing && (
        <OtherLists setName={set.name} current={set.list} lists={lists}
          onUse={(id) => {
            onPrompt(bindList(sets.prompt, set.id, id, lists[id]?.items ?? []));
            setChoosing(false);
          }}
          onCancel={() => setChoosing(false)} />
      )}
      {record && editing && (
        <ListDetail key={`${record.id}:${editing}`} list={record} start={editing}
          onClose={() => setEditing(null)} onGone={() => setEditing(null)} />
      )}
      {draft ? (
        <div className="space-y-2">
          <label className="block text-xs text-fg-muted" htmlFor={`items-${draft.id}`}>
            Its list — one item per line
          </label>
          <Textarea id={`items-${draft.id}`} rows={4} value={lines} onChange={(e) => writeItems(e.target.value)}
            className="text-sm" />
          <div className="flex flex-wrap items-center gap-2">
            <Input value={listName} onChange={(e) => setListName(e.target.value)} className="max-w-56"
              aria-label="Name of the list" />
            <Button variant="outline" size="xs" onClick={keep} disabled={keeping || !draft.items.length}>
              {keeping ? <Loader2 className="animate-spin" aria-hidden="true" /> : null}
              Keep in your lists
            </Button>
          </div>
          {error && <p className="text-xs text-error" role="alert">{error}</p>}
        </div>
      ) : L && !L.checked ? (
        <p className="text-sm text-warning">
          The AI wrote this list and nobody said it looks right yet — nothing runs with it until then.
        </p>
      ) : null}
      <RuleEditor prompt={sets.prompt} setId={set.id} lists={itemsById} onChange={onPrompt} />
    </section>
  );
}

/** "Choose another list" in a set's panel: every other list the field reads,
 *  each with "Use for “<set>”" — the one place an existing set is pointed at
 *  another list without a drag. */
function OtherLists({
  setName,
  current,
  lists,
  onUse,
  onCancel,
}: {
  setName: string;
  current: string;
  lists: Record<string, FieldList>;
  onUse: (listId: string) => void;
  onCancel: () => void;
}) {
  const others = Object.entries(lists).filter(([id]) => id !== current);
  return (
    <div role="group" aria-label={`Another list for “${setName}”`} className="space-y-1">
      {others.length ? (
        <ul className="space-y-1">
          {others.map(([id, l]) => (
            <li key={id} className="flex min-w-0 items-baseline gap-2">
              <Button variant="outline" size="xs" onClick={() => onUse(id)}
                aria-label={`Use ${l.name} for ${setName}`}>
                Use for “{setName}”
              </Button>
              <span className="min-w-0 truncate text-sm text-fg">{l.name}</span>
              <span className="shrink-0 text-xs tabular-nums text-fg-subtle">{l.items.length}</span>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-xs text-fg-subtle">No other list yet.</p>
      )}
      <Button variant="ghost" size="xs" onClick={onCancel}>Cancel</Button>
    </div>
  );
}

// ── the CodeMirror field ─────────────────────────────────────────────────────────

/** Elements CodeMirror made for chips, so React can render a chip into each. */
export class WidgetHosts {
  private els = new Map<HTMLElement, { id: string; key: string }>();
  private snap: Array<readonly [HTMLElement, string, string]> = [];
  private listeners = new Set<() => void>();
  private n = 0;
  add(el: HTMLElement, id: string) {
    this.els.set(el, { id, key: `chip-${++this.n}` });
    this.emit();
  }
  remove(el: HTMLElement) {
    if (this.els.delete(el)) this.emit();
  }
  subscribe = (l: () => void) => {
    this.listeners.add(l);
    return () => {
      this.listeners.delete(l);
    };
  };
  get = () => this.snap;
  private emit() {
    this.snap = [...this.els].map(([el, v]) => [el, v.id, v.key] as const);
    this.listeners.forEach((l) => l());
  }
}

class ChipWidget extends WidgetType {
  constructor(readonly id: string, readonly hosts: WidgetHosts) {
    super();
  }
  eq(other: ChipWidget) {
    return other.id === this.id;
  }
  toDOM() {
    const el = document.createElement("span");
    el.className = "cm-set-chip";
    el.dataset.chip = this.id;
    this.hosts.add(el, this.id);
    return el;
  }
  destroy(el: HTMLElement) {
    this.hosts.remove(el);
  }
  /** the chip's own buttons and drops are React's, not the editor's */
  ignoreEvent() {
    return true;
  }
}

/** set by the field when it writes the Prompt's words into the editor */
const FromPrompt = Annotation.define<boolean>();

const fieldTheme = EditorView.theme({
  "&": { backgroundColor: "transparent", color: "inherit", fontSize: "inherit" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "inherit", lineHeight: "inherit" },
  ".cm-content": { padding: "0", minHeight: "6rem", caretColor: "var(--color-accent)", fontFamily: "inherit" },
  ".cm-line": { padding: "0" },
  ".cm-cursor": { borderLeftColor: "var(--color-accent)" },
});

const TOKEN = new RegExp(`${MARK}([^${MARK}]+)${MARK}`, "g");

export function ChipEditor({
  doc,
  label,
  onMakeSetKey,
  onDoc,
  onSelection,
  onDropAt,
  chip,
}: {
  doc: string;
  label: string;
  /** Ctrl+E / Cmd+E: true when it made a set (else the key is left alone) */
  onMakeSetKey: () => boolean;
  onDoc: (doc: string) => void;
  onSelection: (from: number, to: number) => void;
  /** a list dropped on the words: the position under the pointer (null = unknown) */
  onDropAt: (listId: string, pos: number | null) => void;
  chip: (setId: string) => ReactNode;
}) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const viewRef = useRef<EditorView | null>(null);
  const cb = useRef({ onDoc, onSelection, onDropAt, onMakeSetKey });
  cb.current = { onDoc, onSelection, onDropAt, onMakeSetKey };
  const hosts = useMemo(() => new WidgetHosts(), []);
  const placed = useSyncExternalStore(hosts.subscribe, hosts.get, hosts.get);

  useEffect(() => {
    if (!hostRef.current) return;
    const matcher = new MatchDecorator({
      regexp: TOKEN,
      decoration: (m) => Decoration.replace({ widget: new ChipWidget(m[1]!, hosts) }),
    });
    const chips = ViewPlugin.fromClass(class {
      decorations: DecorationSet;
      constructor(v: EditorView) {
        this.decorations = matcher.createDeco(v);
      }
      update(u: ViewUpdate) {
        this.decorations = matcher.updateDeco(u, this.decorations);
      }
    }, {
      decorations: (p) => p.decorations,
      provide: (p) => EditorView.atomicRanges.of((v) => v.plugin(p)?.decorations ?? Decoration.none),
    });
    const view = new EditorView({
      parent: hostRef.current,
      state: EditorState.create({
        doc,
        extensions: [
          history(),
          keymap.of([{ key: "Mod-e", run: () => cb.current.onMakeSetKey() }, ...defaultKeymap, ...historyKeymap]),
          EditorView.lineWrapping,
          fieldTheme,
          chips,
          EditorView.contentAttributes.of({ "aria-label": label, "aria-multiline": "true", spellcheck: "true" }),
          EditorView.domEventHandlers({
            dragover(e) {
              if (!hasListDrag(e)) return false;
              e.preventDefault();
              return true;
            },
            drop(e, v) {
              // a file is the Make box's (it uploads it); never read into the words
              if (e.dataTransfer?.files?.length) return true;
              const listId = e.dataTransfer?.getData(LIST_DRAG);
              if (!listId) return false;
              e.preventDefault();
              cb.current.onDropAt(listId, v.posAtCoords({ x: e.clientX, y: e.clientY }));
              return true;
            },
          }),
          EditorView.updateListener.of((u) => {
            if (u.docChanged && !u.transactions.some((t) => t.annotation(FromPrompt))) {
              cb.current.onDoc(u.state.doc.toString());
            }
            if (u.selectionSet || u.docChanged) {
              const r = u.state.selection.main;
              cb.current.onSelection(r.from, r.to);
            }
          }),
        ],
      }),
    });
    viewRef.current = view;
    view.focus();
    view.dispatch({ selection: { anchor: view.state.doc.length } });
    return () => {
      view.destroy();
      viewRef.current = null;
    };
    // the view is made once; the words follow below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const v = viewRef.current;
    if (!v) return;
    const now = v.state.doc.toString();
    if (now === doc) return;
    v.dispatch({ changes: { from: 0, to: now.length, insert: doc }, annotations: FromPrompt.of(true) });
  }, [doc]);

  return (
    <>
      <div
        ref={hostRef}
        className="min-h-32 w-full rounded-md border border-input bg-transparent px-3 py-2 text-base shadow-xs"
        data-field="chips"
      />
      {placed.map(([el, id, key]) => createPortal(chip(id), el, key))}
    </>
  );
}
