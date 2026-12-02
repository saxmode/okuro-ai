import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, ArrowRight, ArrowDownUp, Check, ChevronDown, FilePlus, FileText, Folder, FolderPlus, Languages, Mic, MoreHorizontal, PanelLeft, Pencil, Plus, Search, Share2, Shrink, Trash2, Network, PenTool } from "lucide-react";
import "./notes.css";
import {
  notesApi,
  type NoteDetail,
  type NoteFolder,
  type NoteSummary,
  type NoteSearchHit,
  type NoteSavePayload,
} from "@/lib/api";
import { NoteTree } from "@/components/notes/note-tree";
import { dmy } from "@/lib/note-dates";
import { useStreamingDictation } from "@/lib/dictation";
import { MarkdownContent } from "@/components/ui/markdown-content";
import { NoteEditor, type NoteEditorHandle } from "@/components/notes/note-editor";
import { WysiwygEditor, type WysiwygEditorHandle } from "@/components/notes/wysiwyg-editor";
import { NoteGraph, type NoteGraphZoom } from "@/components/notes/note-graph";
import { formatDockItems } from "@/components/notes/note-format-toolbar";
import {
  Dock,
  dockZoomItem,
  useDockSelection,
  useDockToast,
  type DockAnchor,
  type DockGroup,
  type DockItem,
  type DockLevel,
  type DockSelection,
} from "@/components/ui/dock";
import { ScribbleWindow } from "@/components/notes/scribble-block";
import { sectionSlugs } from "@/shell/views/sections";
import type { LeafViewProps } from "@/shell/views/registry";
import { HandoverDialog } from "@/components/handover/handover-dialog";
import type { ContentIR } from "@/lib/handover-api";
import { registerHandoverSource, registerSnapshotContext } from "@/lib/handover-context";
import { useSearchParams } from "react-router";
import { useDrillStep } from "@/hooks/use-drill-step";
import { LiveDraft } from "@/components/notes/live-draft";
import { LEAF_SCOPES, usePublishViewContext } from "@/shell/chat/view-context";
import { coTargetRef, textEndRect, useCopresenceEditor, useCopresenceTarget } from "@/shell/chat/copresence";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { cn } from "@/lib/utils";

type Mode = "edit" | "wysiwyg" | "split";

// The list's order — the Dock's order tool (plan e4390f7c §2.6: Newest · Title ·
// Longest). Persisted so the order is a user choice, not an edit-driven
// reshuffle. Pinned notes always float to the top regardless. A saved "created"
// (the retired Date created) reads as Newest.
type SortKey = "updated" | "title" | "longest";
const SORT_STORAGE_KEY = "notes-sort";
const SORT_OPTIONS: { key: SortKey; label: string }[] = [
  { key: "updated", label: "Newest" },
  { key: "title", label: "Title" },
  { key: "longest", label: "Longest" },
];
function readSort(): SortKey {
  try {
    const v = localStorage.getItem(SORT_STORAGE_KEY);
    if (v === "updated" || v === "title" || v === "longest") return v;
  } catch {
    /* ignore */
  }
  return "updated";
}

// Editor content measure (readable line length). Persisted; applied via a
// data-measure attribute on the editor <main> (see notes.css). "wide" = full.
type Measure = "narrow" | "med" | "wide";
const MEASURE_STORAGE_KEY = "notes-measure";
const MEASURE_OPTIONS: { key: Measure; label: string }[] = [
  { key: "narrow", label: "Narrow" },
  { key: "med", label: "Medium" },
  { key: "wide", label: "Wide" },
];
function readMeasure(): Measure {
  try {
    const v = localStorage.getItem(MEASURE_STORAGE_KEY);
    if (v === "narrow" || v === "med" || v === "wide") return v;
  } catch {
    /* ignore */
  }
  return "med";
}

// Right backlinks/links rail — user-toggleable, persisted open by default.
const RAIL_STORAGE_KEY = "notes-rail-open";
function readRailOpen(): boolean {
  try {
    return localStorage.getItem(RAIL_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}

// Left folder/list rail — hidable; persisted open by default.
const SIDEBAR_STORAGE_KEY = "notes-sidebar-open";
function readSidebarOpen(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}
// Zen mode — hides both rails + the editor chrome, leaving just the note sheet.
const ZEN_STORAGE_KEY = "notes-zen";
function readZen(): boolean {
  try {
    return localStorage.getItem(ZEN_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/**
 * okuro·notes — Obsidian-inspired note surface. Markdown format, DB storage,
 * RAG-native (every save embeds into vec_note_chunks). List + CodeMirror editor
 * with [[ ]] autocomplete + semantic search + backlinks + voice dictation.
 */
function todayStr(): string {
  const d = new Date();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${m}-${day}`;
}

interface NoteTemplate {
  label: string;
  title: () => string;
  body: string;
}

const TEMPLATES: NoteTemplate[] = [
  { label: "Blank", title: () => "Untitled", body: "" },
  {
    label: "Daily note",
    title: () => todayStr(),
    body: "## Today\n\n## Notes\n\n## Tasks\n- [ ] ",
  },
  {
    label: "Meeting",
    title: () => "Meeting — ",
    body: "**Date:** \n**Attendees:** \n\n## Agenda\n\n## Decisions\n\n## Actions\n- [ ] ",
  },
  { label: "Idea", title: () => "Idea — ", body: "## Idea\n\n## Why it matters\n\n## Next\n" },
];

// First body line that carries text, sanitised, as the note title.
// Mirrors _derive_title / _sanitize_title_line in notes/storage.py so the label
// the user watches while typing is the one the backend persists on save. The
// pytest vectors in tests/notes/test_title_derivation.py and the vitest ones in
// notes.test.tsx are the same list on purpose — keep them in lockstep.
const TITLE_STRIP = /^\s*(?:#{1,6}\s+|>\s+|[-*+]\s+(?:\[[ xX]\]\s+)?|\d+[.)]\s+)/;
const HTML_COMMENT = /<!--[\s\S]*?-->/g;
// An opener with no closer on the same line — a note starting with an
// AGENT_HEADER block is the live case.
const HTML_COMMENT_OPEN = /<!--[\s\S]*$/;
const HTML_TAG = /<[^>]*>/g;
const MD_IMAGE = /!\[([^\]]*)\]\([^)]*\)/g;
const MD_LINK = /\[([^\]]*)\]\([^)]*\)/g;
const MD_WIKILINK = /!?\[\[([^\]\n]+?)\]\]/g;
// Emphasis markers must hug their text (CommonMark), so `2 * 3 * 4` keeps its
// stars while `*emphasis*` loses them. `_` additionally refuses to fire
// intra-word, which is what keeps snake_case identifiers intact.
const MD_EMPHASIS = [
  /\*\*(?!\s)(.+?)(?<!\s)\*\*/g,
  /__(?!\s)(.+?)(?<!\s)__/g,
  /\*(?!\s)(.+?)(?<!\s)\*/g,
  /(?<!\w)_(?!\s)(.+?)(?<!\s)_(?!\w)/g,
  /`(.+?)`/g,
];
// Unpaired markers left at either end — '*Written 2026-04-15' opens emphasis it
// never closes. '_' stays out: a leading underscore reads as an identifier.
const MD_DANGLING = /^[*`]+|[*`]+$/g;

// Python's html.unescape, without the innerHTML round-trip that would make this
// an XSS sink. DOMParser builds a detached document that never runs scripts or
// loads resources, and every remaining `<` is escaped first so the parser is
// doing entity decoding only — no tag semantics, which is what keeps this
// identical to the backend's decode-after-tag-strip order.
function decodeEntities(text: string): string {
  if (!text.includes("&")) return text;
  try {
    const doc = new DOMParser().parseFromString(
      text.replace(/</g, "&lt;"),
      "text/html",
    );
    return doc.documentElement.textContent ?? text;
  } catch {
    return text;
  }
}

// Reduce one body line to the plain text a title should show. Returns "" when
// the line carried no text of its own (a lone `<br />`, an unclosed `<!--`),
// which is the signal to try the next line rather than name a note after markup.
function sanitizeTitleLine(line: string): string {
  let text = line.replace(TITLE_STRIP, "");
  text = text.replace(HTML_COMMENT, "");
  text = text.replace(HTML_COMMENT_OPEN, "");
  text = text.replace(HTML_TAG, "");
  // After tag removal on purpose: an ESCAPED tag (&lt;b&gt;) is text the author
  // meant to show, and decoding first would let the next pass eat it as markup.
  text = decodeEntities(text);
  text = text.replace(MD_WIKILINK, (_m, inner: string) =>
    (inner.split("|").pop() ?? "").trim(),
  );
  text = text.replace(MD_IMAGE, "$1");
  text = text.replace(MD_LINK, "$1");
  for (const rx of MD_EMPHASIS) {
    let prev = "";
    while (prev !== text) {
      prev = text;
      text = text.replace(rx, "$1");
    }
  }
  text = text.replace(/\s+/g, " ").trim();
  return text.replace(MD_DANGLING, "").trim();
}

// Exported for the vector tests that hold it to parity with the backend.
export function deriveTitle(body: string): string {
  for (const line of body.split("\n")) {
    const s = sanitizeTitleLine(line);
    if (s) return s.slice(0, 120);
  }
  return "Untitled";
}

function renderBody(md: string): string {
  if (!md) return "*Nothing to preview.*";
  // Inline drawing embeds: ![[drawing:<id>]] -> the flattened PNG the backend serves.
  return md.replace(
    /!\[\[drawing:([a-f0-9-]+)\]\]/gi,
    (_m, id) => `![drawing](/api/notes/drawings/${id}/png)`,
  );
}

/**
 * THE EDITOR SURFACE IS A SECTION — the same conversion the other four KNOW
 * leaves got, and here it closes N10 as well: the leaf declared ARCHIVED, which
 * has no implementation at all.
 *
 * `mode` and `showGraph` were two independent `useState`s that together named
 * four mutually exclusive surfaces, so neither a split view nor the backlink
 * graph could be linked, and a reload always landed on Live. They are one
 * value now, and that value is the address.
 *
 * `?tab=` resolves here too, through `routes.ts:605`, without this file's help.
 */
type Surface = Mode | "graph";
const SURFACE_OF_SLUG: Record<string, Surface> = {
  live: "wysiwyg",
  source: "edit",
  split: "split",
  graph: "graph",
};
const NOTES_SLUGS = sectionSlugs("know", "notes");
const SLUG_OF_SURFACE: Record<Surface, string> = {
  wysiwyg: "live",
  edit: "source",
  split: "split",
  graph: "graph",
};
const SECTION_OF = (surface: Surface): number =>
  Math.max(0, NOTES_SLUGS.indexOf(SLUG_OF_SURFACE[surface]));
const SURFACE_AT = (index: number): Surface =>
  SURFACE_OF_SLUG[NOTES_SLUGS[index] ?? "live"] ?? "wysiwyg";

export function NotesPage({ view, onSelectView }: Partial<LeafViewProps> = {}) {
  const qc = useQueryClient();
  const [activeId, setActiveId] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  /* Local fallback for every context without the shell — `?embed=1`, a test. */
  const [localSection, setLocalSection] = useState(0);
  const current = view ?? localSection;
  const surface = SURFACE_AT(current);
  const selectSurface = (next: Surface) => {
    const index = SECTION_OF(next);
    if (index === current) return;
    if (onSelectView) onSelectView(index);
    else setLocalSection(index);
  };
  const mode: Mode = surface === "graph" ? "wysiwyg" : surface;
  const setMode = (m: Mode) => selectSurface(m);
  const showGraph = surface === "graph";
  const setShowGraph = (
    next: boolean | ((v: boolean) => boolean),
  ) => {
    const want = typeof next === "function" ? next(showGraph) : next;
    selectSurface(want ? "graph" : "wysiwyg");
  };
  const [drawOpen, setDrawOpen] = useState(false);
  // Which drawing the canvas is editing: null = a fresh one to insert at the
  // caret; an id = re-opening an embedded drawing the user clicked.
  const [drawEditId, setDrawEditId] = useState<string | null>(null);
  // Mobile master-detail: below `md` only one pane shows at a time. The list
  // rail is the "master"; opening/creating a note drills into the "editor".
  // Ignored at md+ where both panes are always visible via CSS.
  const [mobileView, setMobileView] = useState<"list" | "editor">("list");
  // The open note lives in `?note=` so the drill-in is a history step: on a
  // phone, Back returns to the list instead of leaving Notes (C5, measured
  // 2026-09-27). "new" marks an unsaved note; create replaces it with the id.
  const drill = useDrillStep("note");
  // Select a note AND drill to the editor pane on mobile.
  const openNote = useCallback((id: string | null) => {
    setActiveId(id);
    setMobileView("editor");
    drill.open(id ?? "new");
  }, [drill]);

  // Local editor buffer — kept separate from the fetched note so typing is
  // never clobbered by a refetch; flushed to the backend by a debounced save.
  // No title field: the first body line IS the title (derived on save).
  const [body, setBody] = useState("");
  // Always-fresh mirror of body — scribble insert/remove run from window
  // callbacks whose closures can otherwise capture a stale body.
  const bodyRef = useRef("");
  bodyRef.current = body;
  const dirtyRef = useRef(false);
  const saveTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  // One save in flight at a time. Without this, every debounce tick that fires
  // before the first create responds re-enters the create branch and inserts
  // another row — N typing pauses during a slow create = N notes. Same guard
  // flow-designer already uses; see scheduleSave below.
  const savingRef = useRef(false);
  // activeId as a ref: the debounce callback closes over its scope, so reading
  // state directly would see a stale null even after the create resolved.
  // Mirrored on every render (like bodyRef) so every setActiveId site — note
  // switch, create success, delete, template — stays in sync without patching
  // each call site. createMut.onSuccess also sets it eagerly, before React
  // re-renders, so a debounce tick firing in that gap still sees the new id.
  const activeIdRef = useRef<string | null>(null);
  activeIdRef.current = activeId;

  // The URL drives the drill: a deep link or Forward opens the note, Back
  // (the param gone) returns a phone to the list. Desktop shows both panes,
  // so there it only follows the selection.
  const drilledRef = useRef<string | null>(drill.value);
  useEffect(() => {
    const v = drill.value;
    if (v && v !== "new" && v !== activeIdRef.current) setActiveId(v);
    if (v) setMobileView("editor");
    else if (drilledRef.current) setMobileView("list");
    drilledRef.current = v;
  }, [drill.value]);
  const editorRef = useRef<NoteEditorHandle | null>(null);
  const wysiwygRef = useRef<WysiwygEditorHandle | null>(null);
  // Id of the scribble the window last created — lets "delete" target a
  // freshly-drawn scribble that has no drawEditId yet.
  const createdScribbleId = useRef<string | null>(null);

  // Folder context menu's "New note" — set right before newNote() resets the
  // buffer, read once the debounced save actually creates the row (empty
  // notes are never persisted; see scheduleSave), then cleared so the next
  // plain "New" defaults back to root.
  const pendingFolderIdRef = useRef<string | null>(null);

  // Hand-over: "Hand over →" is only live while the user has a live text
  // selection in the document (the editor surfaces are plain contenteditable /
  // CodeMirror DOM, so the native selection already carries what we need).
  const [hasSelection, setHasSelection] = useState(false);
  // The selection's LENGTH for the chat's view packet — never its text.
  const [selectionChars, setSelectionChars] = useState(0);
  const [handoverContent, setHandoverContent] = useState<ContentIR | null>(null);
  useEffect(() => {
    const onSelectionChange = () => {
      const text = window.getSelection()?.toString() ?? "";
      setHasSelection(!!text.trim());
      setSelectionChars(text.trim().length);
    };
    document.addEventListener("selectionchange", onSelectionChange);
    return () => document.removeEventListener("selectionchange", onSelectionChange);
  }, []);
  const openHandover = () => {
    // Prefer a live selection; with none, hand over the whole note.
    const selected = (window.getSelection()?.toString() || "").trim();
    const payload = selected || body.trim();
    if (!payload) return;
    const title = selected
      ? selected.split("\n").find((l) => l.trim())?.trim().slice(0, 120) || "Note selection"
      : deriveTitle(body);
    setHandoverContent({
      kind: "text",
      title,
      body_md: payload,
      project: activeData?.note?.project ?? undefined,
      source: { tool: "notes", id: activeId ?? undefined, label: deriveTitle(body) },
    });
  };

  // --- list (poll for cross-process / agent edits) ---
  const { data: listData } = useQuery({
    queryKey: ["notes", "list"],
    queryFn: () => notesApi.list(),
    refetchInterval: 4000,
  });
  const notes: NoteSummary[] = listData?.notes ?? [];

  // User-selected sidebar order. Pinned first, then the chosen key. Titles use
  // locale compare; dates compare the raw SQLite strings (lexicographic ==
  // chronological for a fixed "YYYY-MM-DD HH:MM:SS" format), newest first.
  const [sort, setSort] = useState<SortKey>(readSort);
  const chooseSort = useCallback((k: SortKey) => {
    setSort(k);
    try {
      localStorage.setItem(SORT_STORAGE_KEY, k);
    } catch {
      /* ignore */
    }
  }, []);
  // Deleted notes wait out their Undo hidden here (deleteNotes below).
  const [hidden, setHidden] = useState<ReadonlySet<string>>(() => new Set());
  const sortedNotes = useMemo(() => {
    const arr = notes.filter((n) => !hidden.has(n.id));
    // Newest first, titles A→Z, the longest body first. Pinned notes always float.
    arr.sort((a, b) => {
      const pa = a.pinned ? 1 : 0;
      const pb = b.pinned ? 1 : 0;
      if (pa !== pb) return pb - pa;
      if (sort === "title") return (a.title || "Untitled").localeCompare(b.title || "Untitled");
      if (sort === "longest") return (b.chars ?? 0) - (a.chars ?? 0);
      return (b.updated_at || "").localeCompare(a.updated_at || "");
    });
    return arr;
  }, [notes, sort, hidden]);
  const [measure, setMeasure] = useState<Measure>(readMeasure);
  const chooseMeasure = useCallback((m: Measure) => {
    setMeasure(m);
    try {
      localStorage.setItem(MEASURE_STORAGE_KEY, m);
    } catch {
      /* ignore */
    }
  }, []);
  const [railOpen, setRailOpen] = useState<boolean>(readRailOpen);
  const toggleRail = useCallback(() => {
    setRailOpen((o) => {
      const next = !o;
      try {
        localStorage.setItem(RAIL_STORAGE_KEY, next ? "1" : "0");
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);
  const [sidebarOpen, setSidebarOpen] = useState<boolean>(readSidebarOpen);
  const toggleSidebar = useCallback(() => {
    setSidebarOpen((o) => {
      const next = !o;
      try {
        localStorage.setItem(SIDEBAR_STORAGE_KEY, next ? "1" : "0");
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);
  const [zen, setZen] = useState<boolean>(readZen);
  const toggleZen = useCallback(() => {
    setZen((z) => {
      const next = !z;
      try {
        localStorage.setItem(ZEN_STORAGE_KEY, next ? "1" : "0");
      } catch {
        /* ignore */
      }
      return next;
    });
  }, []);

  // --- folder tree (polled with the list so agent-side moves show up) ---
  const { data: foldersData } = useQuery({
    queryKey: ["notes", "folders"],
    queryFn: () => notesApi.folders(),
    refetchInterval: 4000,
  });
  const folders: NoteFolder[] = foldersData?.folders ?? [];

  // --- semantic search (only when a query is present) ---
  const { data: searchData } = useQuery({
    queryKey: ["notes", "search", query],
    queryFn: () => notesApi.search(query),
    enabled: query.trim().length > 0,
  });
  const hits: NoteSearchHit[] = (searchData?.results ?? []).filter((h) => !hidden.has(h.id));

  // --- active note detail ---
  const { data: activeData } = useQuery({
    queryKey: ["notes", "detail", activeId],
    queryFn: () => notesApi.get(activeId as string),
    enabled: !!activeId,
  });
  // THE CHAT'S VIEW (packet v2, owner ruling 3): the open note, its folder,
  // how much is selected — ids, titles and a count, never the body.
  const openFolderId = activeData?.note?.folder_id ?? null;
  const openFolder = openFolderId ? folders.find((f) => f.id === openFolderId) : undefined;
  usePublishViewContext(LEAF_SCOPES.notes, {
    notes: {
      ...(activeId ? { note: { id: activeId, title: activeData?.note?.title } } : {}),
      ...(openFolder ? { folder: { id: openFolder.id, title: openFolder.name } } : {}),
      ...(selectionChars ? { selection_chars: selectionChars } : {}),
    },
    ...(activeId
      ? { focus: { kind: "note", id: activeId, title: activeData?.note?.title, rel: "open" } }
      : {}),
  });
  // CO-PRESENCE SPIKE: the controls okuro can SHOW here (ui_point targets).
  const { ref: coNewRef } = useCopresenceTarget("ui:notes.new", "New note");
  const { ref: coFolderRef } = useCopresenceTarget("ui:notes.new-folder", "New folder");
  const { ref: coSortRef } = useCopresenceTarget("ui:notes.sort", "Sort notes");
  const { ref: coSearchRef } = useCopresenceTarget("ui:notes.search", "Search notes");
  // CO-PRESENCE: the editor is where okuro WRITES (and where it reads a note
  // that has no row here, e.g. an archived one) — beside the end of the text,
  // the live draft's while the chat writes, else the editor's own.
  // Its text is where okuro points at lines (ui_point with a quote).
  const coEditorRef = useCopresenceEditor(
    "note",
    activeId ? `note:${activeId}` : "note:new",
    (el) =>
      textEndRect(
        el.querySelector('[data-testid="note-live-draft"] .note-prose') ?? el.querySelector(".ProseMirror, .cm-content") ?? el,
      ),
    (el) => el.querySelector(".ProseMirror, .cm-content"),
  );
  // …and where the USER writes, for okuro's guide ("how do I make a new
  // note?" ends here): the same region, as a control the guide waits at.
  const { ref: coTextRef } = useCopresenceTarget("ui:notes.editor", "The note's text");
  const editorAreaRef = useCallback(
    (el: HTMLDivElement | null) => {
      const a = coEditorRef(el);
      const b = coTextRef(el);
      return () => {
        a();
        b();
      };
    },
    [coEditorRef, coTextRef],
  );
  // The template menu (both New buttons) is a pick of the guide's.
  const { ref: coTemplatesRef } = useCopresenceTarget("ui:notes.templates", "Blank or a template");
  const { data: linksData } = useQuery({
    queryKey: ["notes", "links", activeId],
    queryFn: () => notesApi.backlinks(activeId as string),
    enabled: !!activeId,
    refetchInterval: 4000,
  });
  const { data: graphData } = useQuery({
    queryKey: ["notes", "graph"],
    queryFn: () => notesApi.graph(),
    enabled: showGraph,
  });

  // Load fetched note into the buffer when switching notes (not on every
  // refetch — only when the id changes or the buffer is clean).
  const loadedId = useRef<string | null>(null);
  useEffect(() => {
    const n: NoteDetail | undefined = activeData?.note;
    if (!n) return;
    if (loadedId.current !== n.id || !dirtyRef.current) {
      setBody(n.body);
      loadedId.current = n.id;
      dirtyRef.current = false;
    }
  }, [activeData]);

  // Declare this page as the ambient hand-over source (Cmd+K → "Hand over…"),
  // re-registered whenever the active note changes so the builder always sees
  // the current note's id/project. Same logic as the header's openHandover.
  useEffect(() => {
    return registerHandoverSource((): ContentIR | null => {
      const b = bodyRef.current;
      const selected = (window.getSelection()?.toString() || "").trim();
      const payload = selected || b.trim();
      if (!payload) return null;
      const title = selected
        ? selected.split("\n").find((l) => l.trim())?.trim().slice(0, 120) || "Note selection"
        : deriveTitle(b);
      return {
        kind: "text",
        title,
        body_md: payload,
        project: activeData?.note?.project ?? undefined,
        source: { tool: "notes", id: activeId ?? undefined, label: deriveTitle(b) },
      };
    });
  }, [activeId, activeData]);

  // L2 snapshot context — expose the loaded note record so a captured snapshot of
  // this page hands over the note's DATA (title, body, frontmatter, project), not
  // just pixels. Absent on the empty state; re-registered per active note.
  useEffect(() => {
    const note = activeData?.note;
    if (!note) return;
    return registerSnapshotContext(() => ({
      entity: { type: "note", id: note.id, title: deriveTitle(note.body) },
      data: note,
    }));
  }, [activeData]);

  // The Dock's New note and its Undo: `newMark` is the new note (its id once the first
  // save created it); `discardNew` = Undo came while that create was in flight.
  const newMark = useRef<{ seq: number; id: string | null } | null>(null);
  const discardNew = useRef(false);
  const createMut = useMutation({
    mutationFn: (data: NoteSavePayload) => notesApi.create(data),
    onSuccess: (res, vars) => {
      if (discardNew.current) {
        // the new note was taken back before its first save landed: it goes again
        discardNew.current = false;
        void notesApi.remove(res.note.id).then(() => qc.invalidateQueries({ queryKey: ["notes", "list"] }));
        return;
      }
      if (newMark.current && newMark.current.id === null && activeIdRef.current === null) newMark.current.id = res.note.id;
      setActiveId(res.note.id);
      activeIdRef.current = res.note.id;
      if (drill.value) drill.open(res.note.id);
      setMobileView("editor");
      loadedId.current = res.note.id;
      // Only mark clean if nothing was typed since this request was dispatched.
      // Clearing unconditionally lets the load effect below rewind the editor to
      // the server snapshot — which is how a note ends up holding one letter.
      if (bodyRef.current === vars.body) dirtyRef.current = false;
      pendingFolderIdRef.current = null;
      void qc.invalidateQueries({ queryKey: ["notes", "list"] });
    },
    onSettled: () => {
      savingRef.current = false;
    },
  });

  // Cmd+K "New note" convention: a `?new=1` intent creates a blank note, then
  // consumes the param so a refresh / back-nav doesn't re-create. Matches how
  // flow/prism honor ?new=1 — one shared entry-point convention across tools.
  const [searchParams, setSearchParams] = useSearchParams();
  const newHandledRef = useRef(false);
  useEffect(() => {
    if (newHandledRef.current || searchParams.get("new") !== "1") return;
    newHandledRef.current = true;
    createMut.mutate({ body: "" });
    const next = new URLSearchParams(searchParams);
    next.delete("new");
    setSearchParams(next, { replace: true });
  }, [searchParams, createMut, setSearchParams]);

  const updateMut = useMutation({
    mutationFn: (data: { id: string; body: string }) =>
      notesApi.update(data.id, { body: data.body }),
    onSuccess: (_res, vars) => {
      if (bodyRef.current === vars.body) dirtyRef.current = false;
      void qc.invalidateQueries({ queryKey: ["notes", "list"] });
      if (activeId) void qc.invalidateQueries({ queryKey: ["notes", "links", activeId] });
    },
    onSettled: () => {
      savingRef.current = false;
    },
  });

  // Rename. TITLE ONLY in the payload — including folder_id would send a filed
  // note back to the vault root (storage's _UNSET sentinel decides by key
  // presence). An empty title is not a no-op: it hands the note back to the
  // first-body-line rule, which is how a user undoes a name.
  const renameMut = useMutation({
    mutationFn: (v: { id: string; title: string }) =>
      notesApi.update(v.id, { title: v.title }),
    onSuccess: (_res, vars) => {
      void qc.invalidateQueries({ queryKey: ["notes", "list"] });
      void qc.invalidateQueries({ queryKey: ["notes", "detail", vars.id] });
    },
  });

  // The editor lets go of its note (it was deleted, or a new note was taken back): a
  // save still waiting for it is dropped, so it cannot bring the note back as a new one.
  const closeEditor = () => {
    if (saveTimer.current) clearTimeout(saveTimer.current);
    dirtyRef.current = false;
    setActiveId(null);
    activeIdRef.current = null;
    setMobileView("list");
    if (drill.value) drill.back();
    loadedId.current = null;
    setBody("");
  };

  // DELETE WITH UNDO — one path for every delete on the page (the Dock's Delete note, the
  // header's More, the list's context menu). Owner choice at M4 (plan e4390f7c §2.7):
  // an Undo toast instead of the confirm. The store's delete is final
  // (storage.delete_note), so the note leaves the list at once and the DELETE is sent
  // when the Dock's toast is gone "ended" — "undone" brings it back untouched.
  const dockToast = useDockToast();
  const pendingDeletes = useRef(new Map<string, string[]>());
  const deleteSeq = useRef(0);
  const unhide = useCallback((ids: string[]) => setHidden((h) => {
    const next = new Set(h);
    ids.forEach((i) => next.delete(i));
    return next;
  }), []);
  const commitDelete = useCallback((tid: string) => {
    const ids = pendingDeletes.current.get(tid);
    if (!ids) return;
    pendingDeletes.current.delete(tid);
    void Promise.allSettled(ids.map((i) => notesApi.remove(i))).then(async (res) => {
      await qc.invalidateQueries({ queryKey: ["notes", "list"] });
      unhide(ids);
      if (res.some((r) => r.status === "rejected")) dockToast("A note could not be deleted — it is back in the list");
    });
  }, [qc, unhide, dockToast]);
  const deleteNotes = (ids: string[]) => {
    if (!ids.length) return;
    const first = notes.find((n) => n.id === ids[0])?.title || "Untitled";
    if (activeIdRef.current && ids.includes(activeIdRef.current)) closeEditor();
    setHidden((h) => new Set([...h, ...ids]));
    const tid = `notes-delete-${++deleteSeq.current}`;
    pendingDeletes.current.set(tid, ids);
    dockToast(ids.length === 1 ? `Deleted “${first}”` : `Deleted ${ids.length} notes`, {
      action: { label: "Undo", onClick: () => unhide(ids) },
      onGone: (how) => {
        if (how === "ended") commitDelete(tid);
        else pendingDeletes.current.delete(tid);
      },
    });
  };
  // The page leaving (or the tab closing): what waits is deleted now — never left half-done
  // (its toast, if still up, then finds nothing left to send).
  useEffect(() => {
    const pending = pendingDeletes.current;
    const flush = () => { for (const tid of [...pending.keys()]) commitDelete(tid); };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, [commitDelete]);

  // --- folder tree mutations ---
  const invalidateTree = () => {
    void qc.invalidateQueries({ queryKey: ["notes", "folders"] });
    void qc.invalidateQueries({ queryKey: ["notes", "list"] });
  };
  // Id of a just-created folder, so the tree drops straight into rename mode
  // (no more piles of literal "New folder"s).
  const [newFolderId, setNewFolderId] = useState<string | null>(null);
  const folderCreateMut = useMutation({
    mutationFn: (parentId: string | null) => notesApi.folderCreate("New folder", parentId),
    onSuccess: (res) => {
      invalidateTree();
      setNewFolderId(res.folder?.id ?? null);
    },
  });
  const folderUpdateMut = useMutation({
    mutationFn: (v: { id: string; name?: string; parent_id?: string | null }) =>
      notesApi.folderUpdate(v.id, { name: v.name, parent_id: v.parent_id }),
    onSuccess: invalidateTree,
  });
  const folderDeleteMut = useMutation({
    mutationFn: (id: string) => notesApi.folderDelete(id),
    onSuccess: invalidateTree,
  });
  // DELETE A FOLDER WITH UNDO — the Dock's Delete folder and the row's context menu: the folder
  // (and what is in it) leaves the tree at once, the DELETE is sent when the toast is gone
  // "ended" (its notes then fall back to the top, as before); "undone" brings it back untouched.
  const [hiddenFolders, setHiddenFolders] = useState<ReadonlySet<string>>(() => new Set());
  const unhideFolder = useCallback((id: string) => setHiddenFolders((h) => {
    const next = new Set(h);
    next.delete(id);
    return next;
  }), []);
  const deleteFolderWithUndo = (id: string) => {
    const name = folders.find((f) => f.id === id)?.name ?? "folder";
    setHiddenFolders((h) => new Set([...h, id]));
    const send = () => folderDeleteMut.mutate(id, {
      onSettled: async () => {
        await qc.invalidateQueries({ queryKey: ["notes", "folders"] });
        unhideFolder(id);
      },
    });
    dockToast(`Deleted folder “${name}” — its notes go back to the top`, {
      action: { label: "Undo", onClick: () => unhideFolder(id) },
      onGone: (how) => { if (how === "ended") send(); },
    });
  };
  const moveNotesMut = useMutation({
    mutationFn: (v: { noteIds: string[]; folderId: string | null }) =>
      Promise.all(v.noteIds.map((id) => notesApi.setFolder(id, v.folderId))),
    onSuccess: invalidateTree,
  });

  // Debounced autosave. Body only — the backend derives the title from the
  // first line, so there is nothing else to persist.
  const scheduleSave = useCallback(
    (nextBody: string) => {
      dirtyRef.current = true;
      if (saveTimer.current) clearTimeout(saveTimer.current);
      saveTimer.current = setTimeout(() => {
        // Serialize writes: a second trigger re-arms the debounce so it runs
        // AFTER the first completes (by which point activeIdRef is set). This
        // is what prevents duplicate-create rows.
        if (savingRef.current) {
          scheduleSave(bodyRef.current);
          return;
        }
        const id = activeIdRef.current;
        if (id) {
          savingRef.current = true;
          updateMut.mutate({ id, body: nextBody });
        } else if (nextBody.trim()) {
          savingRef.current = true;
          const folderId = pendingFolderIdRef.current;
          createMut.mutate({ body: nextBody, folder_id: folderId ?? undefined });
        }
      }, 800);
    },
    [createMut, updateMut],
  );

  const onBody = (v: string) => {
    setBody(v);
    scheduleSave(v);
  };

  // Voice dictation — reuses the shared hook (raw PCM → WAV → /api/stt).
  const insertTranscript = useCallback(
    (text: string) => {
      const target = mode === "wysiwyg" ? wysiwygRef.current : editorRef.current;
      if (target) {
        target.insertAtCursor(text);
      } else {
        const sep = body && !body.endsWith("\n") ? " " : "";
        onBody(body + sep + text);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [body, mode],
  );
  // Streaming dictation: committed words flow into the note live; the unstable
  // tail shows in a floating pill so the user sees speech land as they talk.
  // Language is pinned per session — Whisper's small models are English-biased,
  // so 'de' picks a bigger model server-side and stops auto-detect from flipping
  // languages mid-stream.
  const [interim, setInterim] = useState("");
  const [dictLang, setDictLang] = useState<"auto" | "en" | "de">("auto");
  const { recording, toggle } = useStreamingDictation(
    insertTranscript,
    setInterim,
    undefined,
    dictLang === "auto" ? undefined : dictLang,
  );

  const newNote = () => {
    // Every plain "New" defaults back to root — only createNoteInFolder below
    // overrides this, and only for the note it creates.
    pendingFolderIdRef.current = null;
    setActiveId(null);
    setMobileView("editor");
    drill.open("new");
    loadedId.current = null;
    setBody("");
    dirtyRef.current = false;
    setTimeout(() => (mode === "wysiwyg" ? wysiwygRef.current : editorRef.current)?.focus(), 0);
  };

  // Sidebar context menu's "New note" — scoped to wherever the user
  // right-clicked (a folder, or a note's own folder); null = root.
  const createNoteInFolder = (folderId: string | null) => {
    newNote();
    pendingFolderIdRef.current = folderId;
  };

  // --- drawing notes (the whole sheet is a canvas) ---
  // A note flagged frontmatter.kind === "drawing" renders as a full-page canvas
  // instead of the text editor. The drawing id is carried in the body embed
  // (added on first stroke) so re-opening loads the same drawing.
  const isDrawingNote = (activeData?.note?.frontmatter as { kind?: string } | undefined)?.kind === "drawing";
  const drawingNoteId = useMemo(() => {
    if (!isDrawingNote) return null;
    return body.match(/\/api\/notes\/drawings\/([a-f0-9-]+)\/png/i)?.[1] ?? null;
  }, [isDrawingNote, body]);
  const newDrawingNote = () => {
    setShowGraph(false);
    setDrawOpen(false);
    createMut.mutate({ body: "Drawing\n", frontmatter: { kind: "drawing" } });
  };
  // First stroke on a fresh drawing note → persist its id in the body.
  const onDrawingNoteCreated = (id: string) => {
    onBody(`Drawing\n\n![scribble](/api/notes/drawings/${id}/png)\n`);
  };

  // --- inline drawings ---
  // Embed a fresh scribble at the caret (or append when no editor is focused),
  // as a plain inline image so it renders in both the WYSIWYG editor and preview.
  const insertDrawing = useCallback(
    (id: string) => {
      // Append to the note body rather than poking the editor doc: inserting at
      // the ProseMirror selection can overwrite a *selected* scribble (e.g. one
      // the user just clicked), collapsing every scribble into one. The WYSIWYG
      // re-parses the new body and renders it as an image node.
      const embed = `![scribble](/api/notes/drawings/${id}/png)`;
      const base = bodyRef.current.replace(/\n+$/, "");
      onBody(base ? `${base}\n\n${embed}\n` : `${embed}\n`);
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );
  // Toolbar Draw button: open a fresh canvas (insert-on-first-save), or close it.
  const openDrawNew = () => {
    setShowGraph(false);
    if (drawOpen) {
      setDrawOpen(false);
      setDrawEditId(null);
      return;
    }
    setDrawEditId(null);
    setDrawOpen(true);
  };
  // Remove a scribble's embed from the note body (works in every mode — the
  // WYSIWYG re-syncs from the body). Matches the image markdown for this id,
  // with or without a trailing ?token=… on the src.
  const removeScribble = (id: string) => {
    const re = new RegExp(`!\\[[^\\]]*\\]\\(/api/notes/drawings/${id}/png[^)]*\\)\\n?`, "g");
    onBody(bodyRef.current.replace(re, ""));
  };

  // The PNG lives at a stable URL, so an in-place edit would show the cached
  // old raster. Force the displayed <img> to re-fetch (display-only bust — the
  // saved markdown src stays clean).
  const bustScribbleCache = (id: string) => {
    requestAnimationFrame(() => {
      document
        .querySelectorAll<HTMLImageElement>(`img[src*="/api/notes/drawings/${id}/png"]`)
        .forEach((img) => {
          const u = new URL(img.src, window.location.origin);
          u.searchParams.set("_r", String(Date.now()));
          img.src = u.toString();
        });
    });
  };

  // Clicking an embedded drawing image re-opens that drawing maximized to edit.
  const onEditorClick = (e: React.MouseEvent) => {
    const el = (e.target as HTMLElement)?.closest?.("img") as HTMLImageElement | null;
    if (!el) return;
    const m = el.src.match(/\/api\/notes\/drawings\/([a-f0-9-]+)\/png/i);
    const id = m?.[1];
    if (!id) return;
    e.preventDefault();
    setShowGraph(false);
    setDrawEditId(id);
    setDrawOpen(true);
  };

  // Templates + daily note. The template's title becomes the note's first line
  // (an H1) so the first-line-is-title rule holds. "Daily note" is get-or-create
  // on today's date so re-opening the day lands on the same note.
  const openTemplate = (t: NoteTemplate) => {
    setShowGraph(false);
    setDrawOpen(false);
    if (t.label === "Blank") {
      newNote();
      return;
    }
    const heading = t.title();
    if (t.label === "Daily note") {
      const existing = notes.find((n) => n.title === heading);
      if (existing) {
        openNote(existing.id);
        return;
      }
    }
    createMut.mutate({ body: `# ${heading}\n\n${t.body}` });
  };

  const links = linksData;

  const derivedTitle = useMemo(() => deriveTitle(body), [body]);
  // A note somebody named shows THAT name; one nobody named keeps tracking the
  // first body line as it is typed (migration 141's title_explicit).
  const titleIsExplicit = !!activeData?.note.title_explicit;
  const displayTitle = titleIsExplicit
    ? activeData?.note.title || "Untitled"
    : derivedTitle;

  // Inline rename in the editor chrome — double-click the title.
  const [renamingTitle, setRenamingTitle] = useState(false);
  const [titleDraft, setTitleDraft] = useState("");
  // What the box opened with, so Enter on an untouched title stays a no-op
  // instead of pinning a derived name the user never chose.
  const titleSeed = useRef("");
  const startTitleRename = () => {
    if (!activeIdRef.current) return;
    const seed = displayTitle === "Untitled" ? "" : displayTitle;
    titleSeed.current = seed;
    setTitleDraft(seed);
    setRenamingTitle(true);
  };
  const commitTitleRename = () => {
    setRenamingTitle(false);
    const id = activeIdRef.current;
    if (!id) return;
    const next = titleDraft.trim();
    if (next === titleSeed.current) return;
    renameMut.mutate({ id, title: next });
  };

  const created = dmy(activeData?.note.created_at);
  const edited = dmy(activeData?.note.updated_at);
  const titles = useMemo(() => notes.map((n) => n.title).filter(Boolean), [notes]);

  const wordCount = useMemo(
    () => (body.trim() ? body.trim().split(/\s+/).length : 0),
    [body],
  );

  // ======== THE DOCK (component.dock; plan e4390f7c §4 M4 + M5): Notes' one instrument ========
  // ONE instance, its surface the whole page. Home: search · folder | order (· zoom on the
  // graph) | New note. A note row selected: Rename · Hand over note · Delete note · Open. Text
  // selected in the editor: the formatting, flown to the selection (the old 4-edge bar's
  // commands). Zen: Insert drawing · Exit zen. A press on it never takes the editor's focus.
  const pageRef = useRef<HTMLDivElement | null>(null);
  const asideRef = useRef<HTMLElement | null>(null);
  const treeScrollRef = useRef<HTMLDivElement | null>(null);
  const { ref: coDock } = useCopresenceTarget("ui:notes.dock", "Notes tools");
  const { ref: coFolders } = useCopresenceTarget("ui:notes.folder", "Folders");
  const { ref: coNoteActions } = useCopresenceTarget("ui:notes.note-actions", "Note functions");
  const { ref: coFolderActions } = useCopresenceTarget("ui:notes.folder-actions", "Folder functions");
  const { ref: coFormat } = useCopresenceTarget("ui:notes.format", "Formatting");
  const { ref: coZoom } = useCopresenceTarget("ui:notes.zoom", "Zoom");
  const { ref: coInsertDrawing } = useCopresenceTarget("ui:notes.insert-drawing", "Insert drawing");
  const { ref: coExitZen } = useCopresenceTarget("ui:notes.exit-zen", "Exit zen");
  const { ref: coNewFromRef } = useCopresenceTarget("ui:notes.new-template", "New from a template");

  // ---- the list's tools act on the list: one that is hidden (a phone showing the note, the
  // folders turned off) comes back first
  const revealList = () => {
    const a = asideRef.current;
    if (zen || (a && a.getClientRects().length > 0)) return;
    if (!sidebarOpen) toggleSidebar();
    if (mobileView === "editor") {
      if (drill.value) drill.back();
      else setMobileView("list");
    }
  };

  // ---- folder (go, A6A): every folder as a chip with its notes, the open note's ticked;
  // a pick opens it in the list (and the folders above it) and brings it to the top
  const [goFolder, setGoFolder] = useState<{ id: string; seq: number } | null>(null);
  const folderChips = useMemo(() => {
    const kids = new Map<string | null, NoteFolder[]>();
    for (const f of folders) (kids.get(f.parent_id ?? null) ?? kids.set(f.parent_id ?? null, []).get(f.parent_id ?? null)!).push(f);
    const direct = new Map<string, number>();
    for (const n of sortedNotes) if (n.folder_id) direct.set(n.folder_id, (direct.get(n.folder_id) ?? 0) + 1);
    const out: { f: NoteFolder; path: string; count: number }[] = [];
    const walk = (parent: string | null, prefix: string, seen: Set<string>): number => {
      let total = 0;
      for (const f of kids.get(parent) ?? []) {
        if (seen.has(f.id)) continue;
        seen.add(f.id);
        const path = prefix ? `${prefix} › ${f.name}` : f.name;
        const at = out.push({ f, path, count: 0 }) - 1;
        const count = (direct.get(f.id) ?? 0) + walk(f.id, path, seen);
        out[at]!.count = count;
        total += count;
      }
      return total;
    };
    walk(null, "", new Set());
    return out;
  }, [folders, sortedNotes]);
  const folderOpen = (): DockLevel => ({ kind: "items", items: [
    ...folderChips.map(({ f, path, count }): DockItem => ({
      id: `folder:${f.id}`, icon: Folder, text: path, label: path, count, selected: f.id === openFolderId, closeOnAnswer: true,
      onSelect: () => { revealList(); setGoFolder((g) => ({ id: f.id, seq: (g?.seq ?? 0) + 1 })); },
    })),
    { id: "folder:new", icon: FolderPlus, label: "New folder", memberRef: coFolderRef, closeOnAnswer: true,
      onSelect: () => { revealList(); folderCreateMut.mutate(null); } },
  ] });

  // ---- New note (the primary): a blank note at once; Undo takes it back and reopens the one before
  const newSeq = useRef(0);
  const newNoteFromDock = () => {
    const back = activeIdRef.current;
    newNote();
    const mark = { seq: ++newSeq.current, id: null as string | null };
    newMark.current = mark;
    dockToast("New note", { action: { label: "Undo", onClick: () => {
      // another note is open by now: there is nothing of this one to take back
      if (newMark.current !== mark || activeIdRef.current !== mark.id) return;
      newMark.current = null;
      if (mark.id) {
        const made = mark.id;
        closeEditor();
        void notesApi.remove(made).then(() => qc.invalidateQueries({ queryKey: ["notes", "list"] }));
      } else {
        if (savingRef.current) discardNew.current = true;
        closeEditor();
      }
      if (back) openNote(back);
    } } });
  };

  // ---- Rename (the card's, and the list's double-click): Undo hands a derived title back
  // to the first-line rule, a chosen one back to its name
  const renameNote = (id: string, title: string) => {
    const before = notes.find((n) => n.id === id);
    renameMut.mutate({ id, title });
    if (!before) return;
    const prev = before.title_explicit ? before.title : "";
    dockToast(title ? `Renamed to “${title}”` : "The title follows the first line again", {
      action: { label: "Undo", onClick: () => renameMut.mutate({ id, title: prev }) },
    });
  };

  // ---- Hand over note (a card's): the open note's own buffer, another one read first
  const handOverNote = async (id: string) => {
    let text = id === activeId ? body : "";
    let n: NoteSummary | NoteDetail | undefined = notes.find((x) => x.id === id);
    if (id !== activeId) {
      try {
        const got = await qc.fetchQuery({ queryKey: ["notes", "detail", id], queryFn: () => notesApi.get(id) });
        text = got.note.body;
        n = got.note;
      } catch {
        dockToast("The note could not be read");
        return;
      }
    }
    if (!text.trim()) { dockToast("This note is empty — nothing to hand over"); return; }
    const title = n?.title || deriveTitle(text);
    setHandoverContent({ kind: "text", title, body_md: text, project: n?.project ?? undefined, source: { tool: "notes", id, label: title } });
  };

  // ---- element mode 1: a note row selected (useDockSelection reads data-dock-key on the rows)
  const sel = useDockSelection(pageRef, treeScrollRef);
  const [renameNoteId, setRenameNoteId] = useState<string | null>(null);
  const cardId = sel.selected?.key.startsWith("note:") ? sel.selected.key.slice("note:".length) : null;
  const card = cardId ? sortedNotes.find((n) => n.id === cardId) : undefined;
  const noteItems: DockItem[] = card ? [
    { id: "el:rename", icon: Pencil, label: "Rename — the title becomes editable on the note", member: "ui:notes.note-actions",
      onSelect: () => { sel.clear("Rename"); setRenameNoteId(card.id); } },
    { id: "el:delete", icon: Trash2, label: "Delete note — Undo in the toast", member: "ui:notes.note-actions",
      onSelect: () => { sel.clear("Delete"); deleteNotes([card.id]); } },
    { id: "el:handover", icon: Share2, label: "Hand over note", primary: true, member: "ui:notes.note-actions",
      onSelect: () => { sel.clear("Hand over"); void handOverNote(card.id); } },
  ] : [];
  // ---- element mode 1b: a folder row selected — its click still opens / closes it (note-tree)
  const folderPickId = sel.selected?.key.startsWith("folder:") ? sel.selected.key.slice("folder:".length) : null;
  const pickedFolder = folderPickId ? folders.find((f) => f.id === folderPickId && !hiddenFolders.has(f.id)) : undefined;
  const folderItems: DockItem[] = pickedFolder ? [
    { id: "el:rename", icon: Pencil, label: "Rename — the name becomes editable on the folder", member: "ui:notes.folder-actions",
      // the row's own rename box, the one a new folder opens in
      onSelect: () => { sel.clear("Rename"); setNewFolderId(pickedFolder.id); } },
    { id: "el:new-folder", icon: FolderPlus, label: "New subfolder", member: "ui:notes.folder-actions",
      onSelect: () => {
        sel.clear("New subfolder");
        setGoFolder((g) => ({ id: pickedFolder.id, seq: (g?.seq ?? 0) + 1 }));
        folderCreateMut.mutate(pickedFolder.id);
      } },
    { id: "el:delete", icon: Trash2, label: "Delete folder — its notes go back to the top; Undo in the message",
      member: "ui:notes.folder-actions", onSelect: () => { sel.clear("Delete"); deleteFolderWithUndo(pickedFolder.id); } },
    { id: "el:new-note", icon: FilePlus, primary: true, label: `New note in “${pickedFolder.name}”`, member: "ui:notes.folder-actions",
      onSelect: () => { sel.clear("New note"); createNoteInFolder(pickedFolder.id); } },
  ] : [];
  // a click on a row opens it AND brings the bar (note-tree); j / k walk opens each note as it goes
  const walkedTo = cardId;
  useEffect(() => { if (walkedTo && walkedTo !== activeId) openNote(walkedTo); }, [walkedTo]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- element mode 2: words selected in the editor = the formatting at the selection.
  // Read from ProseMirror's own selection, so it holds while the Link field has the focus.
  const [formatting, setFormatting] = useState(false);
  const [linkText, setLinkText] = useState("");
  const { clear: selClear } = sel;
  useEffect(() => {
    // read on the next frame: ProseMirror takes the DOM's selectionchange into its own state
    // in a listener of its own, registered after this one
    let raf = 0;
    const check = () => {
      window.cancelAnimationFrame(raf);
      raf = window.requestAnimationFrame(() => {
        const s = wysiwygRef.current?.selection() ?? null;
        const inDock = !!(document.activeElement as HTMLElement | null)?.closest?.('[data-dock="notes"]');
        setFormatting(!!s && !s.empty && (s.focused || inDock));
      });
    };
    // the editor taking the focus lets go of a selected note row
    const focusin = (e: FocusEvent) => {
      if ((e.target as HTMLElement | null)?.closest?.(".ProseMirror, .cm-content")) selClear("editor");
      check();
    };
    document.addEventListener("selectionchange", check);
    document.addEventListener("focusin", focusin);
    return () => {
      window.cancelAnimationFrame(raf);
      document.removeEventListener("selectionchange", check);
      document.removeEventListener("focusin", focusin);
    };
  }, [selClear]);
  const formatOn = formatting && mode === "wysiwyg" && !showGraph && !isDrawingNote;
  useEffect(() => { if (formatOn) selClear("text selected"); }, [formatOn, selClear]);
  const lastRect = useRef<DOMRect | null>(null);
  const textAnchor = useMemo<DockAnchor>(() => ({
    getBoundingClientRect: () => {
      const r = wysiwygRef.current?.selectionRect() ?? null;
      if (r && (r.width || r.height)) lastRect.current = r;
      return lastRect.current ?? new DOMRect();
    },
  }), []);
  const formatItems = formatDockItems({
    run: (cmd, arg) => wysiwygRef.current?.run(cmd, arg),
    link: linkText,
    setLink: setLinkText,
    member: "ui:notes.format",
  });

  // ---- the graph's zoom (K2B: a view tool in the Dock, never the canvas corner)
  const [graphZoom, setGraphZoom] = useState<NoteGraphZoom | null>(null);
  // ...only while the graph is on screen: a narrow pane shows the list in its place
  const graphBoxRef = useRef<HTMLDivElement | null>(null);
  const [graphShown, setGraphShown] = useState(false);
  useEffect(() => {
    const el = graphBoxRef.current;
    if (!showGraph || !el || typeof ResizeObserver === "undefined") { setGraphShown(false); return undefined; }
    const ro = new ResizeObserver(() => setGraphShown(el.getClientRects().length > 0 && el.clientWidth > 0));
    ro.observe(el);
    return () => ro.disconnect();
  }, [showGraph, mobileView, isDrawingNote]);

  // ---- the lines
  const orderWord = SORT_OPTIONS.find((o) => o.key === sort)?.label ?? "Newest";
  const dockGroups: DockGroup[] = zen ? [
    { id: "act", items: isDrawingNote ? [] : [
      { id: "drawing", icon: PenTool, label: "Insert drawing", disabled: !activeId, memberRef: coInsertDrawing, onSelect: openDrawNew },
    ] },
    { id: "view", items: [
      { id: "zen", icon: Shrink, label: "Exit zen", primary: true, memberRef: coExitZen, onSelect: toggleZen },
    ] },
  ] : [
    // the prototype's order: search · folder, then the order, then the one primary
    { id: "find", items: [
      { id: "search", icon: Search, memberRef: coSearchRef, active: !!query.trim(),
        label: query.trim() ? `Search — “${query.trim()}”` : "Search notes", onSelect: revealList,
        open: () => ({ kind: "search", value: query, placeholder: "Search notes…", label: "Search notes", onChange: setQuery }) },
      { id: "folder", icon: Folder, memberRef: coFolders, label: openFolder ? `Folders — ${openFolder.name}` : "Folders",
        onSelect: revealList, open: folderOpen },
    ] },
    { id: "view", fold: true, items: [
      { id: "order", icon: ArrowDownUp, memberRef: coSortRef, label: `Order — ${orderWord}`, onSelect: revealList,
        open: () => ({ kind: "values", closeOnAnswer: true,
          values: SORT_OPTIONS.map((o) => ({ id: o.key, label: o.label, selected: o.key === sort })),
          onPick: (k) => chooseSort(k as SortKey) }) },
      ...(showGraph && graphShown && graphZoom ? [dockZoomItem({ ...graphZoom, memberRef: coZoom })] : []),
    ] },
    { id: "act", items: [
      { id: "new", icon: Plus, primary: true, memberRef: coNewRef, label: "New note", onSelect: newNoteFromDock },
    ] },
  ];
  const dockReset = query.trim() ? { active: true, label: "Reset — clears the search", onReset: () => setQuery(""), after: "search" } : null;
  const dockSelection: DockSelection | null = formatOn
    // above the words: below, the bar would cover the lines under them (D1)
    ? { key: "format", element: textAnchor, items: formatItems, onClear: () => undefined, prefer: "above" }
    : sel.selected && card
      ? { key: sel.selected.key, element: sel.selected.element, items: noteItems, onClear: (how) => sel.clear(how) }
      : sel.selected && pickedFolder
        ? { key: sel.selected.key, element: sel.selected.element, items: folderItems, onClear: (how) => sel.clear(how) }
        : null;
  const hasCard = !!card;
  const hasFolder = !!pickedFolder;
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const a = coDock(el);
    const b = formatOn ? coFormat(el) : hasCard ? coNoteActions(el) : hasFolder ? coFolderActions(el) : undefined;
    return () => { if (typeof a === "function") a(); if (typeof b === "function") b(); };
  }, [coDock, coFormat, coNoteActions, coFolderActions, formatOn, hasCard, hasFolder]);

  return (
    // fills the frame to the window's bottom (owner rule 2026-11-13: no 80px
    // band at the end of a page); the status line keeps the corner reserve
    // inside itself (shell.css `--sh-canvas-foot`)
    // on the desktop plane the marker makes it the frame's height (globals.css):
    // `h-full` alone resolved to the note's length inside the wide multi-pane
    // grid (2 852 px in a 944 px frame at 1920, measured 2026-11-13)
    // the Dock publishes --dock-room on this surface (the room its home bar takes): the lists END
    // above it and the text pads by it (note-toolbar.css)
    <div ref={pageRef} className="relative flex h-full min-h-0" data-fills-frame="">
      {/* --- list rail (folders + notes) — hidable, and hidden in zen --- */}
      {/* R3 (8546865f) + Q8 option A — THE RAILS YIELD TO THE EDITOR, AND THEY
          KEY TO THE PANE.

          `md:w-72` was the whole defect. `md:` is 384px under the engine's 8px
          root, so it was TRUE in every state the shell can produce, and the
          rail took a fixed 331.2px out of a 728px pane. With the backlinks rail
          also permanently on (`lg:` = 512px) the editor got 121.3px of a
          measured 531px min-content, the pane clipped 134px it could not
          scroll to, and EIGHT OF NINE header buttons were unreachable behind
          an opaque rail — measured at HEAD 405f93804, both appearances.

          THE ARITHMETIC, and the rungs come out of it rather than from taste.
          The editor's floor is its min-content, 531px measured. So:

            all three columns need   331.2 + 531 + 276 = 1138.2px of pane
            list rail + editor need  331.2 + 531       =  862.2px

          `@6xl` is 1152px and `@4xl` is 896px at this root, so those are the
          two rungs that keep the floor with room to spare:

            pane        columns                 editor gets
            >= 1152     list + editor + links   >= 544.8
            896..1151   list + editor           >= 564.8
            < 896       editor alone            the whole pane

          Below 896 the list is one click away on the `Panels` control, which
          already exists as a user toggle — the fix drives it from the container
          as well as from the click, which is exactly what Q8 option A asked
          for. `railOpen`/`sidebarOpen` still win when the user turns a rail
          off; the container can only take a rail AWAY, never force one on. */}
      <aside
        ref={asideRef}
        className={cn(
          "w-full shrink-0 flex-col border-r border-border bg-surface @4xl:w-72",
          !zen && sidebarOpen
            ? // Mobile: hide the master list once a note is open (drill-in).
              mobileView === "editor"
              ? "hidden @4xl:flex"
              : "flex"
            : "hidden",
        )}
      >
        {/* the list's tools (search · folder · order · New note) are the page's Dock */}
        {query.trim() && (
          // Search is a flat, ranked list — the tree only shows when browsing.
          <div
            className="min-h-0 flex-1 overflow-y-auto"
            // The tree's end reserve (note-tree.tsx) for the same rail: the last
            // hit clears the corner plate when the docked chat slides it here,
            // and the page's Dock (`--dock-room`).
            // the list ENDS above the Dock (a margin, not padding: a short list cannot scroll its last
            // rows out from under the bar)
            style={{ paddingBottom: "max(0px, var(--sh-canvas-foot, 0px) - var(--dock-room, 0px))", marginBottom: "var(--dock-room, 0px)" }}
          >
            {hits.length === 0 ? (
              <p className="px-3 py-6 text-center text-xs text-tertiary">No matches</p>
            ) : (
              hits.map((n) => (
                <button
                  key={n.id}
                  ref={coTargetRef(`note:${n.id}`)}
                  onClick={() => openNote(n.id)}
                  className={cn(
                    "flex w-full items-center gap-2 border-b border-border-subtle px-3 py-2 text-left transition-colors hover:bg-surface-elevated",
                    activeId === n.id && "bg-surface-elevated",
                  )}
                >
                  <FileText className="h-3.5 w-3.5 shrink-0 text-tertiary" />
                  <span className="flex-1 truncate text-sm text-fg">{n.title || "Untitled"}</span>
                  {n.similarity != null && (
                    <span className="text-3xs tabular-nums text-tertiary">
                      {Math.round(n.similarity * 100)}%
                    </span>
                  )}
                </button>
              ))
            )}
          </div>
        )}
        {/* The tree stays mounted under a search (hidden), so its scroller — the one the
            Dock's selection watches for the person's scroll — is the same element always. */}
        <div className={cn("flex min-h-0 flex-1 flex-col", query.trim() && "hidden")}>
          <NoteTree
            notes={sortedNotes}
            folders={hiddenFolders.size ? folders.filter((f) => !hiddenFolders.has(f.id)) : folders}
            dateField="updated_at"
            activeId={activeId}
            onSelect={openNote}
            onMoveNotes={(noteIds, folderId) => moveNotesMut.mutate({ noteIds, folderId })}
            onMoveFolder={(folderId, parentId) =>
              folderUpdateMut.mutate({ id: folderId, parent_id: parentId })
            }
            onCreateFolder={(parentId) => folderCreateMut.mutate(parentId)}
            onRenameFolder={(id, name) => folderUpdateMut.mutate({ id, name })}
            onRenameNote={renameNote}
            onDeleteFolder={deleteFolderWithUndo}
            onCreateNote={createNoteInFolder}
            onDeleteNotes={deleteNotes}
            newFolderId={newFolderId}
            onFolderRenameConsumed={() => setNewFolderId(null)}
            dock
            onMultiSelect={() => sel.clear("multi-select")}
            renameNoteId={renameNoteId}
            onNoteRenameConsumed={() => setRenameNoteId(null)}
            goFolder={goFolder}
            scrollerRef={treeScrollRef}
          />
        </div>
      </aside>

      {/* --- editor --- */}
      <main
        data-measure={measure}
        className={cn(
          "flex min-w-0 flex-1 flex-col",
          // Mobile: hide the editor while browsing the master list.
          mobileView === "list" && "hidden @4xl:flex",
        )}
      >
        {/* THE HEADER ROW WRAPS, and that is what removes the editor's floor
            pressure rather than a new overflow menu. Its min-content was 531px
            because nine controls sat on one unbreakable line; wrapping makes
            the min-content the widest single control (~105px), so every button
            stays a button — reachable, in the same order, just on a second line
            when the pane is narrow. An overflow menu would have hidden the mode
            switch behind a second click on exactly the widths where it matters. */}
        <div className={cn("flex flex-wrap items-center gap-2 border-b border-border px-4 py-2", zen && "hidden")}>
          {/* Mobile-only: drill back out to the folder/note list. */}
          {/* THE WAY BACK KEYS TO THE SAME RUNG THE DRILL-IN DOES.
              It was `md:hidden` — the window — while the list rail is
              `@4xl` — the pane. Measured while fixing the rails: at a 728px
              pane the rail correctly hid and this button was STILL hidden, so
              opening a note was a one-way trip with no route back to the list.
              A mismatched pair of breakpoints is worse than either one. */}
          <Button
            size="icon"
            variant="ghost"
            className="@4xl:hidden"
            onClick={() => (drill.value ? drill.back() : setMobileView("list"))}
            title="Back to notes"
          >
            <ArrowLeft className="h-4 w-4" />
          </Button>
          {/* Panels — one control for folders / backlinks / zen (desktop). */}
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button size="icon" variant="ghost" className="hidden @4xl:inline-flex" title="Panels">
                <PanelLeft className="h-4 w-4" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="start">
              <DropdownMenuItem onSelect={(e) => { e.preventDefault(); toggleSidebar(); }}>
                <Check className={cn("mr-2 h-3.5 w-3.5", sidebarOpen ? "opacity-100" : "opacity-0")} /> Folders
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={(e) => { e.preventDefault(); toggleRail(); }}>
                <Check className={cn("mr-2 h-3.5 w-3.5", railOpen ? "opacity-100" : "opacity-0")} /> Backlinks
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={(e) => { e.preventDefault(); toggleZen(); }}>
                <Check className={cn("mr-2 h-3.5 w-3.5", zen ? "opacity-100" : "opacity-0")} /> Zen mode
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
          {/* Title tracks the first body line until someone renames it here —
              double-click to edit in place, Enter commits, Esc cancels, and an
              emptied box hands it back to the first-line rule. Dates sit beneath
              it; an unsaved note has no timestamps yet, so the line is omitted. */}
          <div className="flex min-w-0 flex-1 flex-col justify-center">
            {renamingTitle ? (
              <input
                autoFocus
                data-testid="title-rename"
                onFocus={(e) => e.currentTarget.select()}
                value={titleDraft}
                onChange={(e) => setTitleDraft(e.target.value)}
                onBlur={commitTitleRename}
                onKeyDown={(e) => {
                  if (e.key === "Enter") commitTitleRename();
                  if (e.key === "Escape") setRenamingTitle(false);
                }}
                placeholder={derivedTitle === "Untitled" ? "Untitled" : derivedTitle}
                className="min-w-0 rounded border border-border bg-surface px-1 text-lg font-semibold leading-tight text-fg outline-none focus:border-accent"
              />
            ) : (
              <span
                data-testid="note-title"
                className="min-w-0 cursor-text truncate text-lg font-semibold leading-tight text-fg"
                title={
                  titleIsExplicit
                    ? "Double-click to rename"
                    : "Title = first line of the note. Double-click to rename."
                }
                onDoubleClick={startTitleRename}
              >
                {displayTitle === "Untitled" ? (
                  <span className="text-tertiary">Untitled</span>
                ) : (
                  displayTitle
                )}
              </span>
            )}
            {created && (
              <span className="truncate text-xs leading-tight text-tertiary">
                Created: {created}
                {edited && edited !== created && <> / Edited: {edited}</>}
              </span>
            )}
          </div>
          {/* THE CONTROL GROUP WRAPS TOO, and measuring is what caught it: with
              only the outer row wrapping, this group was ONE flex item, so at a
              386px pane its six controls still laid out on a 453px line and the
              last two were unreachable. A wrapping row whose child cannot wrap
              has not been fixed. */}
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            {/* Primary action — always visible (works with folders hidden / zen). */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button ref={coNewFromRef} variant="secondary" className="h-8 gap-1 px-2.5" title="New note — blank or from a template">
                  <Plus className="h-4 w-4" />
                  <span className="text-sm font-medium">New</span>
                  <ChevronDown className="h-3 w-3 opacity-60" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent ref={coTemplatesRef} align="start">
                {TEMPLATES.map((t) => (
                  <DropdownMenuItem key={t.label} onClick={() => openTemplate(t)}>
                    {t.label}
                  </DropdownMenuItem>
                ))}
                <DropdownMenuItem
                  onClick={newDrawingNote}
                  className="mt-1 border-t border-border-subtle pt-1.5"
                >
                  <PenTool className="mr-2 h-3.5 w-3.5" /> Drawing
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>

            {/* Editing mode — one segmented control, plain labels (no glyph). */}
            <div className="flex items-center rounded-md border border-border p-0.5">
              {(
                [
                  ["edit", "Source"],
                  ["split", "Split"],
                  ["wysiwyg", "Live"],
                ] as [Mode, string][]
              ).map(([m, label]) => (
                <button
                  key={m}
                  onClick={() => setMode(m)}
                  className={cn(
                    "rounded px-2.5 py-1 text-xs font-medium transition-colors",
                    // Split is two columns; under @2xl each would be ~170px on
                    // a phone. Not offered there (W5); a saved Split shows the
                    // source alone, below.
                    m === "split" && "hidden @2xl:inline-block",
                    mode === m ? "bg-surface-elevated text-fg" : "text-tertiary hover:text-fg",
                  )}
                >
                  {label}
                </button>
              ))}
            </div>

            {/* Voice. */}
            <Button
              size="icon"
              variant={recording ? "destructive" : "ghost"}
              onClick={toggle}
              title={recording ? "Stop dictation" : "Dictate"}
            >
              <Mic className="h-4 w-4" />
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="icon" variant="ghost" disabled={recording} title={`Dictation language: ${dictLang.toUpperCase()}`}>
                  <Languages className="h-4 w-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                {(["auto", "en", "de"] as const).map((l) => (
                  <DropdownMenuItem key={l} onClick={() => setDictLang(l)}>
                    <Check className={cn("mr-2 h-3.5 w-3.5", dictLang === l ? "opacity-100" : "opacity-0")} />
                    {l.toUpperCase()}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>

            {/* Everything low-frequency or destructive → overflow. */}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="icon" variant="ghost" title="More">
                  <MoreHorizontal className="h-4 w-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onClick={() => setShowGraph((v) => !v)}>
                  <Network className="mr-2 h-3.5 w-3.5" /> Graph view
                </DropdownMenuItem>
                <DropdownMenuItem onClick={openDrawNew} disabled={!activeId}>
                  <PenTool className="mr-2 h-3.5 w-3.5" /> Insert drawing
                </DropdownMenuItem>
                <DropdownMenuItem onClick={openHandover} disabled={!body.trim()}>
                  <Share2 className="mr-2 h-3.5 w-3.5" /> {hasSelection ? "Hand over selection" : "Hand over note"}
                </DropdownMenuItem>
                <div className="mt-1 border-t border-border-subtle pt-1">
                  <div className="px-2 py-1 text-3xs uppercase tracking-wider text-tertiary">Text width</div>
                  {MEASURE_OPTIONS.map((o) => (
                    <DropdownMenuItem key={o.key} onClick={() => chooseMeasure(o.key)}>
                      <Check className={cn("mr-2 h-3.5 w-3.5", measure === o.key ? "opacity-100" : "opacity-0")} />
                      {o.label}
                    </DropdownMenuItem>
                  ))}
                </div>
                {activeId && (
                  <DropdownMenuItem
                    // one delete for the page: Undo in a toast, never a confirm (deleteNotes)
                    onClick={() => deleteNotes([activeId])}
                    className="mt-1 border-t border-border-subtle pt-1.5 text-error focus:text-error"
                  >
                    <Trash2 className="mr-2 h-3.5 w-3.5" /> Delete note
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        {/* Editor region. The drawing canvas overlays this area (editor stays
            mounted underneath so its caret survives) and a click on any embedded
            drawing image re-opens it to edit. */}
        <div ref={editorAreaRef} className="relative flex min-h-0 flex-1 flex-col" onClick={onEditorClick}>
          {/* What the chat is writing into a note, as it writes it (act in
              context). Covers the editor until the stored note is open. */}
          <LiveDraft activeId={activeId} />
          {/* Zen: the chrome is hidden; the Dock's zen line keeps Insert drawing and
              Exit zen (plan e4390f7c M5). */}
          {isDrawingNote && activeId ? (
            // The whole sheet is a canvas — a full-page drawing note.
            <ScribbleWindow
              key={activeId}
              fill="region"
              drawingId={drawingNoteId}
              noteId={activeId}
              onCreated={onDrawingNoteCreated}
              onClose={() => {}}
            />
          ) : showGraph ? (
            <div ref={graphBoxRef} className="min-h-0 flex-1">
              <NoteGraph
                nodes={graphData?.nodes ?? []}
                edges={graphData?.edges ?? []}
                onZoomTool={setGraphZoom}
                activeId={activeId}
                onSelect={(id) => {
                  openNote(id);
                  setShowGraph(false);
                }}
              />
            </div>
          ) : mode === "wysiwyg" ? (
            <WysiwygEditor
              ref={wysiwygRef}
              value={body}
              onChange={onBody}
              noteId={activeId}
              className="min-h-0 flex-1 bg-surface"
            />
          ) : (
            <div className="flex min-h-0 flex-1">
              <NoteEditor
                ref={editorRef}
                value={body}
                onChange={onBody}
                linkOptions={titles}
                noteId={activeId}
                className={cn(
                  "min-h-0 flex-1 overflow-hidden bg-surface",
                  mode === "split" && "border-r border-border",
                )}
              />
              {mode === "split" && (
                <div className="note-prose hidden min-h-0 flex-1 overflow-y-auto p-4 @2xl:block">
                  <MarkdownContent variant="viewer">{renderBody(body)}</MarkdownContent>
                </div>
              )}
            </div>
          )}
        </div>

        <div
          className="flex items-center justify-between border-t border-border px-4 py-1.5 text-3xs text-tertiary"
          style={{ paddingBottom: "calc(var(--spacing) * 1.5 + var(--sh-canvas-foot, 0px))" }}
        >
          <span>{wordCount} words</span>
          {recording && (
            <span className="flex min-w-0 flex-1 items-center gap-1.5 truncate px-3">
              <span className="inline-block h-1.5 w-1.5 shrink-0 animate-pulse rounded-full bg-error" />
              {/* N5 — THIS TEXT WAS INVISIBLE IN BOTH APPEARANCES, and it is
                  the live transcription: while you dictated you could not see
                  what was being heard. `text-secondary` is a shadcn SURFACE
                  token wearing an ink class name — the generated rule is
                  `color: var(--secondary, #141414)` — measured rgb(31,31,31)
                  on a #131313 ground (~1.13:1) and rgb(243,243,243) on #ffffff
                  (~1.09:1). Memory 966d5379's failure class, one namespace
                  over. `text-fg` is the ink tier for text you are reading as
                  it arrives. */}
              <span className="truncate italic text-fg">
                {interim || "listening…"}
              </span>
            </span>
          )}
          <span>
            {updateMut.isPending || createMut.isPending
              ? "saving…"
              : dirtyRef.current
                ? "unsaved"
                : activeId
                  ? "saved"
                  : "new"}
          </span>
        </div>
      </main>

      {/* --- backlinks rail (detail/links; hidden on small screens + toggleable) --- */}
      <aside
        className={cn(
          "w-60 shrink-0 flex-col gap-4 border-l border-border bg-surface p-3",
          // `lg:` was 512px at this root, so this rail could never hide and it
          // was the box painting over the editor's header. `@6xl` = 1152px is
          // the pane width at which all three columns keep the editor's floor.
          railOpen && !zen ? "hidden @6xl:flex" : "hidden",
        )}
      >
        <div>
          <h3 className="mb-2 text-3xs font-semibold uppercase tracking-wider text-tertiary">
            Backlinks
          </h3>
          {!links || links.backlinks.length === 0 ? (
            <p className="text-xs text-tertiary">None</p>
          ) : (
            links.backlinks.map((b) => (
              <button
                key={b.id}
                onClick={() => openNote(b.id)}
                className="flex w-full items-center gap-1 py-1 text-left text-xs text-accent hover:underline"
              >
                <ArrowLeft className="h-3 w-3 shrink-0" />
                <span className="truncate">{b.title}</span>
              </button>
            ))
          )}
        </div>
        <div>
          <h3 className="mb-2 text-3xs font-semibold uppercase tracking-wider text-tertiary">
            Links
          </h3>
          {!links || links.outgoing.length === 0 ? (
            <p className="text-xs text-tertiary">None</p>
          ) : (
            links.outgoing.map((o, i) => (
              <div
                key={i}
                className={cn(
                  "flex items-center gap-1 py-1 text-xs",
                  o.target_type === "unresolved" ? "text-tertiary italic" : "text-fg-muted",
                )}
                title={o.target_type}
              >
                <ArrowRight className="h-3 w-3 shrink-0" />
                <span className="truncate">
                  {o.link_text}
                  {o.target_type === "unresolved" && " (new)"}
                </span>
              </div>
            ))
          )}
        </div>
      </aside>

      {drawOpen && activeId && (
        <ScribbleWindow
          /* N6 — `fill` DEFAULTED TO "screen", i.e. `fixed inset-0 z-50`, so
             "Insert drawing" covered the sidebar, the topic bars, the window
             controls and the action plate. The contract says a leaf lives in
             its pane; "region" is `absolute inset-0 z-10` inside the pane, and
             it is the value the full-page drawing note already passes. */
          fill="region"
          drawingId={drawEditId}
          noteId={activeId}
          onCreated={(id) => {
            // Just record the id — the embed is inserted on close so it carries
            // the finished drawing, not a mid-stroke snapshot.
            createdScribbleId.current = id;
          }}
          onClose={() => {
            const newId = createdScribbleId.current;
            if (!drawEditId && newId) insertDrawing(newId);
            else if (drawEditId) bustScribbleCache(drawEditId);
            setDrawOpen(false);
            setDrawEditId(null);
            createdScribbleId.current = null;
          }}
          onDelete={() => {
            const id = drawEditId ?? createdScribbleId.current;
            if (id) removeScribble(id);
            setDrawOpen(false);
            setDrawEditId(null);
            createdScribbleId.current = null;
          }}
        />
      )}

      {/* THE DOCK — one instance, its surface the page (never under a drawing). On a phone the
          page scrolls in its frame; the Dock keeps home at the part of it on screen. */}
      {!drawOpen && (
        <Dock id="notes" label="Notes tools" containerRef={pageRef} groups={dockGroups}
          reset={dockReset} selection={dockSelection} rootRef={dockRoot} keepFocus />
      )}

      <HandoverDialog
        open={!!handoverContent}
        onOpenChange={(o) => !o && setHandoverContent(null)}
        content={handoverContent}
      />
    </div>
  );
}
