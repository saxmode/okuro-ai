// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Studio, rebuilt on design v2 (owner answers 2026-11-24,
//   Q4 A: rebuild the interface, keep the engine). Slice 1: a picture from the
//   Library + Text → Film → a real clip, run by the owner.
//   Page plan — question: "what am I making, and what does each node need?" ·
//   template: workbench (band: sections · Full screen · Run all; full-bleed
//   canvas; left: the one Library panel; no inspector, the node is the
//   interactive element) · roles: node title = type-lead, model / meaning =
//   type-small, port names = type-label · states: queued, running (the node
//   the run is on is highlighted, Q11), failed, done.
//   THE CONTRACT (Studio rebuild slice S1): the flow doc is v2 — one node shape,
//   one wire shape (lib/studio-contract) — and every node's dots come from the
//   server's KINDS TABLE (GET /api/make/studio/kinds: per MODEL the inputs it
//   takes, owner Q6 A); a connection lands only where the input accepts it;
//   "Needs …" and a refusal come from the node's request preview (GET …/nodes/
//   {n}/request: the one request builder the run uses). A new maker stores the
//   first ready model of its kind; a Library item is a SOURCE (Q15 A) and a kept
//   Character or Place keeps its id. Old-format (v1) flows are not supported
//   (owner 2026-11-25): a pointer to one simply starts a new flow. What a
//   maker made is its chosen version on the server (no copy in the doc).
//   Combine (films in order + sounds from 0:00) and Music's Film (a score for a
//   film) are kinds of the table too. A held music length shows on the node.
//   QUALITY (owner 2026-11-25 "flow wide default, node override", look 0A): the
//   Dock's Quick | Best is the FLOW's quality, every maker runs at it; a maker's
//   own sits beside its model in focus ("Cobijada H3 · Quick ▾": Flow (Quick) ·
//   Quick · Best + what Best changes for that model). A new maker stores Make's
//   pick for the flow's quality; switching the flow later moves only the effort
//   of the nodes already there, never their models.
//   Engine gaps (2026-11-24): clicking a property opens what okuro read in it
//   inside the node, and his change is what moves on (Q7 C, G5); "+ Property"
//   reads his own word from a picture (Q10 B); a property or his word wired into a
//   maker's Text input moves on as its own line of words (D1 A); a film, or a Film
//   node, puts out its Last frame for the next Start frame (G7).
//   UI test 09ebf0dc F10–F22: the Library reaches every item (Show more), its
//   tiles are one tab stop (arrows inside), Characters / Places search their
//   names; Nodes are grouped Make · Write · Finish with his §6 names; undo /
//   redo (Ctrl+Z, Ctrl+Shift+Z); a task's node is on top and the others step
//   aside; Download saves the file; start cards Text · Image · Sound.
//   THE DOCK (component.dock, the okuro-action-bar M2, plan e4390f7c): Studio's
//   one instrument, bottom-centre — Flows (the flow list S1b: open, Rename,
//   Delete asking first and held while a run goes, New flow) · Add · Run tonight
//   | Undo · Redo | Zoom · Quick|Best · Full screen (folded into ⋯ Tools when
//   narrow) · Run all (Stop all while a run goes). A selected node takes the
//   whole bar with its functions (studio-model nodeFunctions); the node keeps
//   title + model. No canvas-corner zoom (K2B). What the old hint line said is a
//   toast; a refused save is a toast that waits with its two answers.
// AGENT_HEADER_END -->
import { ReactFlowProvider, applyNodeChanges, useNodesInitialized, useReactFlow, useStore, useStoreApi, type Connection, type Edge, type Node, type NodeChange } from "@xyflow/react";
import { useInfiniteQuery, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AudioLines, Box as BoxIcon, Copy, Download, Film, Gem, ImageIcon, Layers, Library, Maximize2, Minimize2, Moon, Pencil, Play, Plus,
  Redo2, Replace, Scissors, Square, Trash2, Type, Undo2, Workflow, X, Zap,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router";
import { FlowCanvas, flowingWires, useCanvasZoom, useInsetView } from "@/components/graph/canvas";
import { FREE_GAP, freeSpot, useGraphDock, useGraphHistory, useGraphKeyboard, type PlacedBox } from "@/components/graph/editor";
import { MediaNode, TASK_PAGE, kindOf, mediaColour, type MediaNodeData } from "@/components/graph/nodes";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { Dock, dockZoomItem, useDockToast, type DockGroup, type DockItem, type DockLevel } from "@/components/ui/dock";
import { TOAST_CLASSNAMES, toast } from "@/components/ui/toast";
import { Input } from "@/components/ui/input";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useChrome } from "@/lib/chrome-context";
import { parseApiDate } from "@/lib/format";
import { madeApi, makeApi, type MadeItem, type MadeMedium } from "@/lib/make-api";
import { usePaneKeyboardArmed } from "@/lib/pane-active";
import { abilityHref, findModelHref } from "@/lib/readiness";
import { refusalOf, studioFlowsApi, type FlowRefusal, type FlowSummary } from "@/lib/studio-flows-api";
import { refusalWords } from "@/lib/studio-flow-saver";
import {
  EMPTY_DOC, ITEM, LAST_FRAME, OLD_STUDIO, OWN, QUALITIES, findKind, firstReady, flowQuality, oldView, readDoc, studioContractApi, wireId,
  type Kind, type KindsTable, type NodeKind, type NodeRequest, type Quality, type StudioDoc2, type StudioNode2,
} from "@/lib/studio-contract";
import { runRefusal, studioRunsApi, type FlowRun, type Take } from "@/lib/studio-runs-api";
import { tokenizeApiSrc } from "@/lib/slides-api";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useExtensionsUi } from "@/components/produce/extensions";
import { readingQuery, storedReadingQuery, type Reading, type Unread } from "@/lib/studio-reader-api";
import { castApi, type CastEntry } from "@/lib/studio-cast-api";
import { viewsApi } from "@/lib/make-views-api";
import {
  GROUP_WORD, NO_MODEL, QUALITY_WORD, availability, colourOf, connect, disconnect, editOf, editedWords, fits, fromEdit, isMaker,
  listedModels, modelOf, nodeFunctions, nodeInputs, nodeOutputs, nodesMovedOn, outputType, pickedQuality, propertyReads, qualityChoice,
  resolveConnect, stateOf, stepAside, typeMedium, withFlowQuality, withQuality, withWords, withoutNode, wiresFrom,
  type Box, type Link, type LinkEnd, type LinkNode, type NodeGroup,
} from "./studio-model";
import "./studio.css";

const NODE_TYPES = { media: MediaNode };
const EDGE_TYPES = {};
const FLOW_KEY = "okuro.studio.flow";
const EMPTY: StudioDoc2 = EMPTY_DOC;
const DRAG = "application/x-okuro-studio";
const ENDED = new Set(["done", "failed", "cancelled"]);
/** A refused save that waits for his choice: saved elsewhere first, or an empty canvas over nodes. */
type HeldRefusal = Extract<FlowRefusal, { kind: "stale" | "empty" }>;
/** Library items per page: "Show more" (and scrolling to the end) adds the next. */
const LIB_PAGE = 60;
/** What a drop or Add says on a flow the old Studio made (read-only, owner 2026-11-28). */
const OLD_ADD = `${OLD_STUDIO} — read-only: New flow (in Flows) starts one you can add to`;
// a node's size before it is measured: what these nodes measure at (2026-11-24 — a maker 322–348 tall,
// a picture 339, Text and Describe 182). It only seeds where a new node goes; once it is measured it is
// placed again with its real size (D1's class)
const GUESS: Record<"maker" | "source" | "text", { w: number; h: number }> = {
  maker: { w: 320, h: 350 }, source: { w: 320, h: 340 }, text: { w: 320, h: 190 } };
const roleOf = (n: Pick<StudioNode2, "kind">): "maker" | "source" | "text" =>
  n.kind === "source" ? "source" : n.kind === "text" ? "text" : "maker";
/** How long a new node is placed again when its measured size changes (a picture's reading arrives
 *  late and adds its dots) — unless the person moves it first. */
const SETTLE_MS = 5000;

/** What a Library card or tile puts on the canvas: an item (a SOURCE, Q15 A — a kept
 *  Character or Place keeps its id), a maker of a kind, or a Text node. */
type Drop = { kind: "item"; item: { id: string; media: string; name: string; cast?: string } } | { kind: "maker"; maker: NodeKind } | { kind: "text" };

function readKey(): string | null {
  try { return localStorage.getItem(FLOW_KEY); } catch { return null; }
}
function writeKey(id: string) {
  try { localStorage.setItem(FLOW_KEY, id); } catch { /* a private window keeps no flow pointer */ }
}
function forgetKey() {
  try { localStorage.removeItem(FLOW_KEY); } catch { /* fine */ }
}
/** The address names the open flow (?flow=<id>), so a reload or a shared link opens it again. */
function linkFlow(id: string | null) {
  try {
    const u = new URL(window.location.href);
    if (id) u.searchParams.set("flow", id); else u.searchParams.delete("flow");
    window.history.replaceState(window.history.state, "", u);
  } catch { /* a page without history keeps its address */ }
}
/** Made files sit behind the bearer: every picture or clip address is signed (as Made's own thumbnails are). */
const signed = (url: string) => tokenizeApiSrc(url) ?? url;
const nid = (p: string) => `${p}_${Math.random().toString(36).slice(2, 8)}`;

const EXT: Readonly<Record<string, string>> = {
  "image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
  "video/mp4": "mp4", "video/webm": "webm", "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav",
  "audio/ogg": "ogg", "audio/flac": "flac", "model/gltf-binary": "glb",
};
/** Download = the file SAVED under its name, never opened in a tab (F18). */
function saveFile(url: string, item: MadeItem | undefined, fallback: string) {
  const ext = (item?.file_type ?? "").toLowerCase().replace(/^\./, "") || EXT[item?.mime ?? ""] || "";
  const base = (item?.name || fallback).replace(/[\\/:*?"<>|]+/g, " ").trim().slice(0, 80) || "okuro";
  const a = document.createElement("a");
  a.href = url;
  a.download = ext ? `${base}.${ext}` : base;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

/** One tab stop for a grid of tiles (F22): Tab enters it once, the arrow keys,
 *  Home and End move inside, so the Library never puts 60 stops before the canvas. */
function useRoving(count: number, cols: number) {
  const [active, setActive] = useState(0);
  const at = Math.min(active, Math.max(0, count - 1));
  const onKeyDown = (e: React.KeyboardEvent<HTMLElement>) => {
    const tiles = Array.from(e.currentTarget.querySelectorAll<HTMLElement>("[data-roving]"));
    const i = tiles.indexOf(document.activeElement as HTMLElement);
    if (i < 0) return;
    const step: Record<string, number> = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: cols, ArrowUp: -cols, Home: -i, End: tiles.length - 1 - i };
    if (!(e.key in step)) return;
    e.preventDefault();
    tiles[Math.max(0, Math.min(tiles.length - 1, i + step[e.key]!))]?.focus();
  };
  return { tab: (i: number) => (i === at ? 0 : -1), focused: (i: number) => () => setActive(i), onKeyDown };
}

/** The flow this page edits: opened from the last one this browser used, saved on every change (CAS version).
 *  An old-format (v1) flow OPENS READ-ONLY (owner 2026-11-28, "all rec" — before: 2026-11-25 it started a new
 *  flow): `old` holds its stored doc, the page shows it (oldView), and nothing is ever saved over it — it is
 *  kept as stored, never run, never migrated. */
function useFlow(ready: boolean) {
  const [flow, setFlowState] = useState<{ id: string; version: number } | null>(null);
  const [doc, setDoc] = useState<StudioDoc2>(EMPTY);
  const [loaded, setLoaded] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  // the stored v1 doc of the open flow, or null (a v2 flow): while it is set, no save leaves the page
  const [old, setOldState] = useState<unknown>(null);
  const oldRef = useRef<unknown>(null);
  const setOld = (d: unknown) => { oldRef.current = d; setOldState(d); };
  const docNow = useRef(doc);
  docNow.current = doc;
  // the saves run one after another and read the LATEST id and version from a
  // ref: two quick changes on an empty canvas make one flow, never two
  const flowRef = useRef<{ id: string; version: number } | null>(null);
  const setFlow = (f: { id: string; version: number } | null) => { flowRef.current = f; setFlowState(f); };
  const saving = useRef<Promise<unknown>>(Promise.resolve());
  // leaving while a change is not saved — still on its way, or refused — asks first, as the old
  // Studio did (lost in the rebuild; inventory 2026-11-25): the browser's own "Leave site?" question
  const unsaved = useRef(0);
  const failed = useRef(false);
  // a refusal that waits for his choice, and the latest change it holds back
  const held = useRef<HeldRefusal | null>(null);
  const [heldState, setHeldState] = useState<HeldRefusal | null>(null);
  const waiting = useRef<StudioDoc2 | null>(null);
  useEffect(() => {
    const warn = (e: BeforeUnloadEvent) => {
      if (unsaved.current > 0 || failed.current) { e.preventDefault(); e.returnValue = ""; }
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, []);
  useEffect(() => {
    if (!ready) return;
    // a link can name the flow (…?view=studio&flow=<id>): that one opens and this browser remembers it —
    // the way back to a flow until the flow list (S1b) exists (owner 2026-11-26: "where can i find the longcat chain?")
    const linked = (() => { try { return new URLSearchParams(window.location.search).get("flow"); } catch { return null; } })();
    if (linked) writeKey(linked);
    const id = linked ?? readKey();
    if (!id) { setLoaded(true); return; }
    studioFlowsApi.get(id).then((f) => {
      const got = readDoc(f.doc);
      setFlow({ id: f.id, version: f.version });
      if (got && "old" in got) { setOld(f.doc); setDoc(EMPTY); return; }
      setDoc(got?.doc ?? EMPTY);
    }).catch(() => { /* gone: a new flow starts on the first change */ }).finally(() => setLoaded(true));
  }, [ready]);
  /** `allowEmpty`: the person emptied the canvas themselves (removed its last
   *  node, or undid back to nothing) — the one other way, besides Clear canvas,
   *  an empty doc may replace a flow that has nodes (S1-a guard). */
  const save = useCallback((next: StudioDoc2, allowEmpty = false) => {
    // the scope stamp comes from useExtensionsUi: a write before it would land in whatever mode the server picks
    if (!ready) { setNote("okuro has not said yet which mode this is (normal or isolated) — nothing was saved"); return; }
    // a flow the old Studio made is kept as it is: read-only, never written over (owner 2026-11-28)
    if (oldRef.current) { setNote(`${OLD_STUDIO} — it is kept as it is: New flow starts one in this Studio`); return; }
    setDoc(next);
    unsaved.current += 1;
    saving.current = saving.current.then(async () => {
      try {
        // a refusal waits for his choice (owner 2026-11-25 "A"): the change stays on the canvas, unsent
        if (held.current) { waiting.current = next; return; }
        const cur = flowRef.current;
        if (!cur) {
          const made = await studioFlowsApi.create({ name: "Studio", doc: next });
          writeKey(made.id);
          linkFlow(made.id);
          setFlow({ id: made.id, version: made.version });
          failed.current = false;
          return;
        }
        const got = await studioFlowsApi.save(cur.id, { doc: next, version: cur.version,
          ...(allowEmpty && !next.nodes.length ? { allow_empty: true } : {}) });
        setFlow({ id: got.id, version: got.version });
        setNote(null);
        failed.current = false;
      } catch (e) {
        failed.current = true;
        // saved elsewhere first, or an empty canvas over nodes: never resent with a stale version —
        // the old Studio's choice comes back (Load the saved version · Save mine over it)
        const r = refusalOf(e);
        if (r && (r.kind === "stale" || r.kind === "empty")) {
          held.current = r;
          setHeldState(r);
          waiting.current = next;
          return;
        }
        setNote(e instanceof Error ? e.message : "Could not save the flow");
      } finally {
        unsaved.current -= 1;
      }
    });
  }, [ready]);
  /** "Save mine over it" / "Keep it empty": the canvas as it is now, over the version the server has
   *  (saved elsewhere first again: the choice comes back with the newer version) */
  const keepMine = useCallback(async () => {
    const h = held.current;
    const cur = flowRef.current;
    const mine = waiting.current;
    if (!h || !cur || !mine) return;
    let version = h.current?.version;
    if (version == null) {
      try { version = (await studioFlowsApi.get(cur.id)).version; } catch { setNote("okuro could not be reached — try again in a moment"); return; }
    }
    held.current = null;
    setHeldState(null);
    waiting.current = null;
    setFlow({ id: cur.id, version });
    save(mine, h.kind === "empty");
  }, [save]);
  /** "Load the saved version" / "Restore the saved flow": the server's copy replaces the canvas */
  const loadSaved = useCallback(async (): Promise<boolean> => {
    const h = held.current;
    const cur = flowRef.current;
    if (!h || !cur) return false;
    let stored = h.current;
    if (!stored) {
      try { stored = await studioFlowsApi.get(cur.id); } catch { setNote("okuro could not be reached — try again in a moment"); return false; }
    }
    held.current = null;
    setHeldState(null);
    waiting.current = null;
    failed.current = false;
    const got = readDoc(stored.doc);
    setFlow({ id: stored.id, version: stored.version });
    if (got && "old" in got) { setOld(stored.doc); setDoc(EMPTY); setNote(null); return true; }
    setDoc(got?.doc ?? EMPTY);
    setNote(null);
    return true;
  }, []);
  const settled = useCallback(() => saving.current, []);
  const fresh = useCallback(() => {
    failed.current = false; held.current = null; waiting.current = null;
    setHeldState(null); setFlow(null); setDoc(EMPTY); setOld(null);
    linkFlow(null);
  }, []);
  /** THE FLOW LIST (S1b): open another flow — after the saves on their way — by its id. */
  const openFlow = useCallback(async (id: string): Promise<string | null> => {
    await saving.current;
    let f;
    try { f = await studioFlowsApi.get(id); } catch (e) { return e instanceof Error ? e.message : "That flow could not be opened"; }
    const got = readDoc(f.doc);
    held.current = null; setHeldState(null); waiting.current = null; failed.current = false;
    writeKey(f.id);
    linkFlow(f.id);
    setFlow({ id: f.id, version: f.version });
    // a flow the old Studio made opens read-only (owner 2026-11-28): shown, never saved, never run
    setOld(got && "old" in got ? f.doc : null);
    setDoc(got && "doc" in got ? got.doc : EMPTY);
    setNote(null);
    return null;
  }, []);
  /** Rename the open flow: its doc as it is now, at the version it was read at. Null = done;
   *  else the words to say (a stale version reloads first, a film's flow is changed in Shots). */
  const rename = useCallback(async (name: string): Promise<string | null> => {
    await saving.current;
    const cur = flowRef.current;
    if (!cur) return "Nothing is saved yet — make a change first, then name it";
    if (oldRef.current) return `${OLD_STUDIO} — it is kept as it is, name and all`;
    try {
      const got = await studioFlowsApi.save(cur.id, { doc: docNow.current, version: cur.version, name });
      setFlow({ id: got.id, version: got.version });
      return null;
    } catch (e) {
      const r = refusalOf(e);
      if (r?.kind === "stale") return "It was saved elsewhere meanwhile — open it again, then rename it";
      if (r?.kind === "film") return "This flow belongs to a film — change it in Shots";
      return e instanceof Error ? e.message : "It could not be renamed";
    }
  }, []);
  return { flow, doc, old, loaded, save, settled, note, fresh, held: heldState, keepMine, loadSaved, openFlow, rename };
}

type Shelf = MadeMedium | "person" | "place";
/** The Library shelf that holds what a maker makes (Replace on a maker, owner F18b "A"):
 *  a depth map is on the depth shelf, a mask on the mask shelf (made.MEDIA). */
function libraryMedium(output: string | null | undefined): MadeMedium {
  return (["video", "audio", "text", "3d", "mask", "depth"] as const).find((m) => m === output) ?? "image";
}
const MEDIUM_WORDS: Readonly<Record<MadeMedium, string>> = {
  image: "images", video: "films", audio: "sounds", text: "words", "3d": "3D objects", mask: "masks", depth: "depth maps",
};

const SHELF_WORD: Readonly<Record<Shelf, string>> = {
  image: "images", video: "films", audio: "sounds", person: "characters", place: "places",
} as Record<Shelf, string>;

/** A node's icon, in its output's colour (§7 Nodes card). */
function NodeIcon({ output }: { output: string | null | undefined }) {
  const style = { color: mediaColour(kindOf(output)) };
  const Icon = output === "video" ? Film : output === "audio" ? AudioLines : output === "text" ? Type
    : output === "3d" ? BoxIcon : output === "mask" ? Scissors : output === "depth" ? Layers : ImageIcon;
  return <Icon className="studio2-node-icon" style={style} aria-hidden />;
}

/** The dots of a card: what it takes → what it makes. */
function Dots({ ins, out }: { ins: { id: string; kind: Parameters<typeof mediaColour>[0]; required: boolean }[]; out: Parameters<typeof mediaColour>[0] }) {
  return (
    <span className="studio2-node-dots" aria-hidden>
      {ins.map((p) => <span key={p.id} className="studio2-dot" style={{ borderColor: mediaColour(p.kind), background: p.required ? mediaColour(p.kind) : undefined }} />)}
      {ins.length > 0 && <span className="studio2-arrow type-label text-fg-muted">→</span>}
      <span className="studio2-dot" style={{ borderColor: mediaColour(out), background: mediaColour(out) }} />
    </span>
  );
}

function LibraryPanel({ onAdd, kinds, quality, tab, setTab, medium, setMedium, searchRef, open, onClose }: {
  onAdd: (d: Drop) => void; kinds: KindsTable | undefined;
  /** open: docked beside the canvas on a pane 720 px or wider, the whole pane under it */
  open: boolean; onClose: () => void;
  /** the flow's quality: a card shows the dots of the model a new node of it stores */
  quality: Quality;
  tab: "items" | "nodes"; setTab: (t: "items" | "nodes") => void;
  medium: Shelf; setMedium: (m: Shelf) => void; searchRef: React.RefObject<HTMLInputElement | null>;
}) {
  const kept = useQuery({ queryKey: ["studio-v2", "cast"], queryFn: castApi.list, staleTime: 30_000 });
  const [q, setQ] = useState("");
  const isKept = medium === "person" || medium === "place";
  const keptAll = (kept.data ?? []).filter((c: CastEntry) => c.role === medium && c.pictures.length);
  // Characters and Places search their own names (F21): the kept list is here, whole
  const keptHere = q.trim() ? keptAll.filter((c) => c.name.toLowerCase().includes(q.trim().toLowerCase())) : keptAll;
  const list = useInfiniteQuery({
    queryKey: ["made", "studio-v2", medium, q],
    queryFn: ({ pageParam }) => madeApi.list({ medium: medium as MadeMedium, q: q || undefined, limit: LIB_PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + p.items.length, 0);
      return last.items.length && loaded < last.total ? loaded : undefined;
    },
    enabled: !isKept,
    staleTime: 30_000,
  });
  // each item once: one made meanwhile shifts the offsets by one
  const items = useMemo(() => {
    const seen = new Set<string>();
    return (list.data?.pages ?? []).flatMap((p) => p.items).filter((it) => !seen.has(it.id) && !!seen.add(it.id));
  }, [list.data]);
  const total = list.data?.pages[0]?.total ?? items.length;
  const { ref: coItemsTab } = useCopresenceTarget("ui:studio.lib-items", "Items");
  const { ref: coClose } = useCopresenceTarget("ui:studio.library-close", "Close the Library");
  const { ref: coNodesTab } = useCopresenceTarget("ui:studio.lib-nodes", "Nodes");
  const { ref: coKind } = useCopresenceTarget("ui:studio.lib-kind", "Kind");
  const { ref: coSearch } = useCopresenceTarget("ui:studio.lib-search", "Search the Library");
  const { ref: coTiles } = useCopresenceTarget("ui:studio.lib-tiles", "Library items");
  const { ref: coMore } = useCopresenceTarget("ui:studio.lib-more", "Show more");
  const { ref: coNodeList } = useCopresenceTarget("ui:studio.lib-node-list", "Nodes you can add");
  const coSearchBox = useCallback((el: HTMLInputElement | null) => {
    searchRef.current = el;
    const off = coSearch(el);
    return () => { searchRef.current = null; off(); };
  }, [coSearch, searchRef]);
  const tiles = useRoving(isKept ? keptHere.length : items.length, 3);
  // scrolling to the end of the list loads the next page, as Show more does
  const end = useRef<HTMLDivElement>(null);
  const { hasNextPage, isFetchingNextPage, fetchNextPage } = list;
  useEffect(() => {
    const el = end.current;
    if (!el || !hasNextPage || typeof IntersectionObserver === "undefined") return undefined;
    const io = new IntersectionObserver((es) => { if (es.some((x) => x.isIntersecting) && !isFetchingNextPage) void fetchNextPage(); });
    io.observe(el);
    return () => io.disconnect();
  }, [hasNextPage, isFetchingNextPage, fetchNextPage]);
  const drag = (d: Drop) => (e: React.DragEvent) => { e.dataTransfer.setData(DRAG, JSON.stringify(d)); e.dataTransfer.effectAllowed = "copy"; };
  // the cards are the kinds table's kinds (Make · Write · Finish); Text is written by him
  const makers = (kinds?.kinds ?? []).filter((k) => k.group && k.id !== "text");
  const cards: { key: string; group: NodeGroup; name: string; output: string; ins: { id: string; kind: ReturnType<typeof kindOf>; required: boolean }[];
    models: number; addable: boolean; says: string | null; drop: Drop }[] = [
    { key: "text", group: "write", name: "Text", output: "text", ins: [], models: 0, addable: true, says: null, drop: { kind: "text" } },
    ...makers.map((k) => {
      // the dots of the model a new node stores (Make's pick for the flow's quality)
      const first = firstReady(kinds, k.id, quality) ?? k.models[0];
      const can = availability(k, first, undefined);
      return {
        key: k.id, group: k.group as NodeGroup, name: k.label, output: typeMedium(k.makes),
        ins: (first?.inputs ?? []).filter((i) => !/_([2-9]\d*|1\d+)$/.test(i.key))
          .map((i) => ({ id: i.key, kind: colourOf(i.accepts[0]), required: i.required })),
        // listed: ready ones, and those waiting for the card (a busy card never blocks Add)
        models: listedModels(k).length, addable: can.addable, says: can.addable ? null : (k.says ?? NO_MODEL),
        drop: { kind: "maker", maker: k.id } as Drop,
      };
    }),
  ];
  // a search with no match says so once; with nothing kept at all, the list says that instead
  const nothing = !!q.trim() && (isKept ? !!keptAll.length && !keptHere.length : !list.isLoading && !items.length);
  return (
    <aside className="studio2-library bg-surface border-border" aria-label="Library" hidden={!open}>
      {/* under 720 px the open Library IS the pane: its own way out (the Dock lies under it) */}
      <div className="studio2-library-head">
        <Button ref={coClose as React.Ref<HTMLButtonElement>} type="button" size="icon-sm" variant="ghost"
          aria-label="Close the Library" onClick={onClose}><X /></Button>
      </div>
      <Tabs value={tab} onValueChange={(v) => setTab(v as "items" | "nodes")} className="studio2-library-tabs">
        <TabsList>
          <TabsTrigger ref={coItemsTab as React.Ref<HTMLButtonElement>} value="items">Items</TabsTrigger>
          <TabsTrigger ref={coNodesTab as React.Ref<HTMLButtonElement>} value="nodes">Nodes</TabsTrigger>
        </TabsList>
        <TabsContent value="items" className="studio2-library-pane">
          <div ref={coKind as React.Ref<HTMLDivElement>} data-okuro-members="button" className="studio2-chips" role="group" aria-label="Kind">
            {([["image", "Images"], ["video", "Films"], ["audio", "Sounds"], ["person", "Characters"], ["place", "Places"]] as const).map(([m, word]) => (
              <Button key={m} type="button" size="sm" variant={medium === m ? "secondary" : "outline"}
                aria-pressed={medium === m} onClick={() => setMedium(m)}>{word}</Button>
            ))}
          </div>
          <Input ref={coSearchBox} value={q} onChange={(e) => setQ(e.target.value)}
            placeholder={isKept ? `Search ${SHELF_WORD[medium]} by name` : `Search ${SHELF_WORD[medium]}`}
            aria-label={isKept ? `Search the ${SHELF_WORD[medium]} you kept, by name` : `Search ${SHELF_WORD[medium]} in the Library`} />
          <p className="type-small text-fg-muted" role="status">
            {nothing ? `Nothing found for “${q.trim()}”`
              : isKept ? (q.trim() ? `${keptHere.length} of ${keptAll.length} kept` : `${keptAll.length} kept`)
                : list.isLoading ? "Loading…" : `Showing ${items.length} of ${total}`}
          </p>
          {isKept && (
            <ul className="studio2-grid" data-okuro-members="button" onKeyDown={tiles.onKeyDown}>
              {keptHere.map((c, i) => {
                const main = c.pictures[0]?.asset ?? "";
                // a kept Character or Place keeps its id on the source (design S1 §4)
                const d: Drop = { kind: "item", item: { id: main, media: "image", name: c.name, cast: c.id } };
                return (
                  <li key={c.id}>
                    <button type="button" className="studio2-tile" draggable onDragStart={drag(d)} onClick={() => onAdd(d)}
                      data-okuro-member="ui:studio.lib-tiles" data-okuro-value={c.name} data-roving
                      tabIndex={tiles.tab(i)} onFocus={tiles.focused(i)}
                      title={`${c.name} — ${c.pictures.length} view${c.pictures.length === 1 ? "" : "s"}`}>
                      <img src={signed(`/api/assets/media/${main}/file`)} alt={c.name} loading="lazy" draggable={false} />
                    </button>
                  </li>
                );
              })}
              {!keptAll.length && <li className="studio2-grid-note type-small text-fg-muted">Nothing kept yet: use Keep on a picture node.</li>}
            </ul>
          )}
          <ul ref={coTiles as React.Ref<HTMLUListElement>} data-okuro-members="button" className="studio2-grid"
            hidden={isKept} onKeyDown={tiles.onKeyDown}>
            {items.map((it: MadeItem, i) => {
              const d: Drop = { kind: "item", item: { id: it.id, media: it.media ?? medium, name: it.name } };
              return (
                <li key={it.id}>
                  <button type="button" className="studio2-tile" draggable onDragStart={drag(d)} onClick={() => onAdd(d)}
                    data-roving tabIndex={tiles.tab(i)} onFocus={tiles.focused(i)}
                    title={`${it.name} — drag onto the canvas, or click to add`}>
                    {(it.media ?? medium) === "video"
                      ? <video src={signed(it.url)} muted playsInline preload="metadata" />
                      : (it.media ?? medium) === "audio"
                        ? <span className="studio2-sound type-small text-fg">{it.name}</span>
                        : <img src={signed(it.url)} alt={it.name} loading="lazy" draggable={false} />}
                    {it.from_scope === "normal" && <span className="studio2-mark type-label text-fg ds-blur-background">From normal</span>}
                  </button>
                </li>
              );
            })}
          </ul>
          {!isKept && hasNextPage && (
            <div ref={end} className="studio2-more">
              <Button ref={coMore as React.Ref<HTMLButtonElement>} type="button" size="sm" variant="outline"
                disabled={isFetchingNextPage} onClick={() => { void fetchNextPage(); }}>
                {isFetchingNextPage ? "Loading…" : `Show ${Math.min(LIB_PAGE, total - items.length)} more`}
              </Button>
            </div>
          )}
        </TabsContent>
        <TabsContent value="nodes" className="studio2-library-pane">
          <p className="type-small text-fg-muted">What you can make. Drag one onto the canvas, or press Add.</p>
          <div ref={coNodeList as React.Ref<HTMLDivElement>} data-okuro-members="button" className="studio2-node-groups">
            {(["make", "write", "finish"] as const).map((g) => {
              const rows = cards.filter((c) => c.group === g);
              if (!rows.length) return null;
              return (
                <section key={g} aria-label={GROUP_WORD[g]}>
                  <h3 className="type-label text-fg-muted">{GROUP_WORD[g]}</h3>
                  <ul className="studio2-nodes">
                    {rows.map((c) => (
                      <li key={c.key} className="studio2-node-row" data-ready={c.addable}
                        draggable={c.addable} onDragStart={c.addable ? drag(c.drop) : undefined}
                        title={c.addable ? `${c.name} — drag onto the canvas, or press Add${c.says ? ` (${c.says.toLowerCase()})` : ""}`
                          : `${c.name} — ${(c.says ?? NO_MODEL).toLowerCase()}`}>
                        <NodeIcon output={c.output} />
                        <span className="studio2-node-name type-small text-fg">{c.name}</span>
                        <Dots ins={c.ins} out={kindOf(c.output)} />
                        <span className="studio2-node-count type-small text-fg-muted">
                          {c.key === "text" ? "Written by you" : c.addable
                            ? `${c.models} model${c.models === 1 ? "" : "s"}${c.says ? ` · ${c.says.toLowerCase()}` : ""}` : c.says ?? NO_MODEL}
                        </span>
                        {c.addable && (
                          <Button type="button" size="icon-sm" variant="outline" aria-label={`Add ${c.name}`} title={`Add ${c.name} to the canvas`}
                            onClick={() => onAdd(c.drop)}><Plus /></Button>
                        )}
                      </li>
                    ))}
                  </ul>
                </section>
              );
            })}
          </div>
        </TabsContent>
      </Tabs>
    </aside>
  );
}

/** What a kind makes, in plain words, for a start card (owner Q19 A) — read from the model
 *  a new node stores (the kinds table). A kind that needs a film (Combine) starts from films
 *  already on the canvas: no start card. */
function goalOf(k: Kind, kinds: KindsTable | undefined, quality: Quality): string | null {
  const m = firstReady(kinds, k.id, quality);
  if (!m) return null;
  const ins = m.inputs;
  if (ins.some((i) => i.required && i.accepts.includes("film"))) return null;
  const picture = ins.find((i) => i.accepts.includes("image") && !("role" in i.enters));
  switch (k.makes) {
    case "film": return picture ? "A clip from a picture" : "A clip";
    case "image": return picture?.required ? `${k.label}: change a picture` : "A picture from words";
    case "sound": return k.id === "sound" ? null : `${k.label}: a sound from words`;
    case "text": return k.id === "describe" ? "Words from a picture" : null;
    case "3d": return "A 3D object from a picture";
    default: return null;
  }
}

type Bring = "text" | "image" | "audio";

/** The empty canvas (owner Q19 A, design §8): one card per thing you can bring —
 *  Text, Image, Sound — and what you can make. */
function StartCards({ kinds, quality, onBring, onGoal }: {
  kinds: KindsTable | undefined; quality: Quality; onBring: (b: Bring) => void; onGoal: (k: Kind) => void;
}) {
  const { ref: coCards } = useCopresenceTarget("ui:studio.start-cards", "Start cards");
  // a goal for every kind that has a model — a busy card blocks only its Run
  const goals = (kinds?.kinds ?? []).filter((k) => k.models.length && goalOf(k, kinds, quality)).slice(0, 6);
  return (
    <div ref={coCards as React.Ref<HTMLDivElement>} data-okuro-members="button" className="studio2-start">
      <p className="type-subtitle text-fg">What do you want to make?</p>
      <div className="studio2-start-row" role="group" aria-label="Bring">
        <Button type="button" variant="outline" onClick={() => onBring("text")}><Type style={{ color: mediaColour("text") }} /> Text</Button>
        <Button type="button" variant="outline" onClick={() => onBring("image")}><ImageIcon style={{ color: mediaColour("image") }} /> Image</Button>
        <Button type="button" variant="outline" onClick={() => onBring("audio")}><AudioLines style={{ color: mediaColour("sound") }} /> Sound</Button>
      </div>
      <span className="type-small text-fg-muted">Text puts a node to write in; Image and Sound open them in the Library.</span>
      <div className="studio2-start-grid">
        {goals.map((k) => (
          <Button key={k.id} type="button" variant="secondary" onClick={() => onGoal(k)}>{goalOf(k, kinds, quality)}</Button>
        ))}
      </div>
    </div>
  );
}

function StudioInner() {
  const rf = useReactFlow();
  const store = useStoreApi();
  // every frame, centre and placement of this canvas leaves the floating dock out (N8)
  const view = useInsetView();
  const navigate = useNavigate();
  const chrome = useChrome();
  const ext = useExtensionsUi();
  const scope = (ext.data?.switches ?? []).filter((x) => x.on).map((x) => x.id).sort().join("+") || "base";
  const qc = useQueryClient();
  const { flow, doc: ownDoc, old, loaded, save, settled, note, fresh, held: refused, keepMine, loadSaved, openFlow, rename } = useFlow(ext.isSuccess);
  // THE KINDS TABLE: every node's dots, per model (GET /api/make/studio/kinds)
  const kindsQ = useQuery({ queryKey: ["studio-v2", "kinds", scope], queryFn: studioContractApi.kinds, staleTime: 30_000 });
  const kinds = kindsQ.data;
  // A FLOW THE OLD STUDIO MADE, SHOWN READ-ONLY (owner 2026-11-28): its stored v1 doc drawn on this canvas
  // (oldView), never saved, never run — the canvas is not editable, Add and Run are off, the notice stays
  const oldShown = useMemo(() => (old ? oldView(old, kinds) : null), [old, kinds]);
  const doc = oldShown?.doc ?? ownDoc;
  const isOld = !!oldShown;
  // the Make page's readiness of each Module: why a node's model cannot make now (U1)
  const make = useQuery({ queryKey: ["make", "state"], queryFn: makeApi.state, staleTime: 30_000 });
  const abOf = useCallback((module: string | undefined) => (make.data?.abilities ?? []).find((a) => a.id === module), [make.data]);
  const [run, setRun] = useState<FlowRun | null>(null);
  const [runNote, setRunNote] = useState<string | null>(null);
  const [flash, setFlash] = useState<string | null>(null);
  useEffect(() => {
    if (!flash) return undefined;
    const t = window.setTimeout(() => setFlash(null), 2500);
    return () => window.clearTimeout(t);
  }, [flash]);
  const { ref: coFull } = useCopresenceTarget("ui:studio.band-full-screen", "Full screen");
  const { ref: coRunAll } = useCopresenceTarget("ui:studio.band-run-all", "Run all");
  const { ref: coTonight } = useCopresenceTarget("ui:studio.run-tonight", "Run tonight");
  const { ref: coDock } = useCopresenceTarget("ui:studio.dock", "Studio tools");
  const { ref: coActions } = useCopresenceTarget("ui:studio.media-actions", "Node actions");
  const { ref: coFlows } = useCopresenceTarget("ui:studio.flows", "Flows");
  const { ref: coAdd } = useCopresenceTarget("ui:studio.add", "Add a node");
  const { ref: coZoom } = useCopresenceTarget("ui:studio.zoom", "Zoom");
  const { ref: coLibrary } = useCopresenceTarget("ui:studio.library-toggle", "Library");
  const { ref: coHeld } = useCopresenceTarget("ui:studio.save-refused", "The save waits for you");
  const { ref: coFlowDelete } = useCopresenceTarget("ui:studio.flow-delete", "Delete this flow?");
  const { ref: coFlowQuality } = useCopresenceTarget("ui:studio.flow-quality", "Flow quality");
  // the Library's place, lifted: a start card opens it on Images or Sounds (§8)
  const [libTab, setLibTab] = useState<"items" | "nodes">("items");
  // THE LIBRARY ON A NARROW PANE (rulebook collapse.side-nav-drills, 720 px; the old Studio's own rule):
  // 720 px or wider it is docked beside the canvas and open; under it, an open Library IS the pane,
  // closed by default, opened from the Dock. Crossing the width returns to that default.
  const rootRef = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(true);
  useEffect(() => {
    const el = rootRef.current;
    if (!el || typeof ResizeObserver === "undefined") return undefined;
    const put = () => setWide(el.clientWidth >= 720);
    put();
    const ro = new ResizeObserver(put);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const [libChoice, setLibChoice] = useState<boolean | null>(null);
  useEffect(() => { setLibChoice(null); }, [wide]);
  const libOpen = libChoice ?? wide;
  const libRef = useRef({ wide, libOpen });
  libRef.current = { wide, libOpen };
  const [shelf, setShelf] = useState<Shelf>("image");
  const searchRef = useRef<HTMLInputElement | null>(null);
  // React Flow's own state of each node — its measured size, whether it is
  // selected or dragged, and where it is WHILE dragged. The nodes are rebuilt
  // from the doc each render, so this is merged back in: without `measured` a
  // node stays hidden and has no handle bounds (nothing connects); without
  // `selected` nothing takes focus. At rest a node stands where the doc says,
  // so an undo moves it back.
  type NodeUi = Pick<Node, "position" | "measured" | "selected" | "dragging" | "width" | "height">;
  const [nodeUi, setNodeUi] = useState<Record<string, NodeUi>>({});
  // an open task takes the whole node (owner 2026-11-23): Replace from the Library, or Show all versions
  // … or a property: what okuro read in it, his change (Q7 C), or a new one he types (Q10 B)
  const [task, setTask] = useState<{ node: string; kind: "replace" | "versions" | "property" | "add"; q: string; page?: number;
    compare?: string[] | null; said?: string; handle?: string } | null>(null);
  const taskNode = task ? doc.nodes.find((n) => n.id === task.node) : undefined;
  const taskRef = useRef(task);
  taskRef.current = task;
  // what Replace offers: a picture node's own kind; a maker's output (owner F18b "A": the pick becomes its version)
  const replaceMedium: MadeMedium = taskNode && isMaker(taskNode)
    ? libraryMedium(typeMedium(findKind(kinds, taskNode.kind)?.makes))
    : taskNode?.item?.media === "video" ? "video" : "image";
  const pickPage = task?.page ?? 0;
  const pick = useQuery({
    queryKey: ["made", "studio-v2", "replace", replaceMedium, task?.q ?? "", pickPage],
    queryFn: () => madeApi.list({ medium: replaceMedium, q: task?.q || undefined, limit: TASK_PAGE, offset: pickPage * TASK_PAGE }),
    enabled: task?.kind === "replace", staleTime: 30_000,
  });
  // every maker: its versions (takes), oldest first — the chosen one IS what it shows and what flows on
  // memoised on the nodes so takesOf can name it as a plain dependency (react-hooks/use-memo)
  const makerIds = useMemo(() => doc.nodes.filter(isMaker).map((n) => n.id), [doc.nodes]);
  const views = useQueries({ queries: makerIds.map((id) => ({
    queryKey: ["studio-v2", "node", flow?.id, id, run?.id ?? "", run?.state ?? ""],
    queryFn: () => studioRunsApi.node(flow?.id as string, id),
    enabled: !!flow, staleTime: 10_000,
  })) });
  const takesOf = useMemo(() => {
    const m = new Map<string, { takes: Take[]; chosen: string | null }>();
    makerIds.forEach((id, i) => {
      const v = views[i]?.data;
      if (v) m.set(id, { takes: v.takes.filter((t) => t.asset_ids.length).slice().reverse(), chosen: v.chosen });
    });
    return m;
  }, [makerIds, views]);
  const choose = useCallback(async (nodeId: string, take: Take) => {
    if (!flow) return;
    try { await studioRunsApi.take(flow.id, nodeId, take.id, "choose"); } catch { /* the version list says what flows on */ }
    // the node shows the server's chosen take: read it again, or a flip never shows (tester, adopt round item 4)
    void qc.invalidateQueries({ queryKey: ["studio-v2", "node", flow.id, nodeId] });
    void qc.invalidateQueries({ queryKey: ["studio-v2", "request", flow.id] });
  }, [flow, qc]);

  // ---- undo / redo (design §2 dock, §3c): the shared graph history, a step = an edit, never a result
  const docRef = useRef(doc);
  docRef.current = doc;
  const history = useGraphHistory({
    snapshot: () => editOf(docRef.current),
    apply: (snap) => save(fromEdit(snap, docRef.current), true),
    watch: [doc],
    onFlash: (m) => setFlash(m === "nothing to undo" ? "Nothing to undo" : m === "nothing to redo" ? "Nothing to redo"
      : m === "redo" ? "Redone" : "Undone"),
  });
  const { reset: resetHistory } = history;
  // an opened flow is where history starts: an undo never reaches the empty page before it
  useEffect(() => { if (loaded) resetHistory(); }, [loaded, resetHistory]);
  const armed = usePaneKeyboardArmed();
  useGraphKeyboard({
    armed, rootSelector: ".studio2", spaceGuard: false,
    actions: () => ({
      undo: history.undo, redo: history.redo,
      // Esc: one layer back (owner 2026-11-21) — a connection started by a click ends, else an
      // open task closes (back → focus), else every node returns to rest (focus → rest)
      extra: (_e, k) => {
        if (k !== "escape") return false;
        // the Library lying over the whole pane closes first
        if (!libRef.current.wide && libRef.current.libOpen) { setLibChoice(false); return true; }
        if (store.getState().connectionClickStartHandle) { store.setState({ connectionClickStartHandle: null }); return true; }
        if (taskRef.current) { setTask(null); return true; }
        if (!Object.values(nodeUi).some((u) => u.selected)) return false;
        setNodeUi((p) => Object.fromEntries(Object.entries(p).map(([id, u]) => [id, { ...u, selected: false }])));
        return true;
      },
    }),
  });
  const clickFrom = useStore((s) => s.connectionClickStartHandle);
  // a connection being DRAGGED: where from (a string, so the page re-renders when it starts and ends, not per move)
  const dragFrom = useStore((s) => (s.connection.inProgress
    ? `${s.connection.fromHandle.type}|${s.connection.fromHandle.nodeId}|${s.connection.fromHandle.id ?? ""}` : ""));
  const linkFrom = dragFrom
    ? (([type, nodeId, id]) => ({ type, nodeId: nodeId as string, id: id || null }))(dragFrom.split("|"))
    : clickFrom ? { type: clickFrom.type as string, nodeId: clickFrom.nodeId, id: clickFrom.id ?? null } : null;

  // a connection started by a click ends when its node goes (removed, undone, New flow — tester N6)
  useEffect(() => {
    const c = store.getState().connectionClickStartHandle;
    if (c && !doc.nodes.some((n) => n.id === c.nodeId)) store.setState({ connectionClickStartHandle: null });
  }, [doc.nodes, clickFrom, store]);

  // the version each maker shows: its chosen take, else its newest one
  const shownOf = (id: string): Take | undefined => {
    const tv = takesOf.get(id);
    return tv?.takes.find((t) => t.id === tv.chosen) ?? tv?.takes[tv.takes.length - 1];
  };
  // the Made items the canvas shows: sources' items and makers' versions
  const assetIds = Array.from(new Set(doc.nodes.flatMap((n) =>
    [n.item?.asset, shownOf(n.id)?.asset_ids[0]].filter((x): x is string => !!x))));
  const assets = useQueries({ queries: assetIds.map((id) => ({ queryKey: ["made", "item", id], queryFn: () => madeApi.get(id), staleTime: 300_000 })) });
  const urlOf = useMemo(() => {
    const m = new Map<string, MadeItem>();
    assets.forEach((q) => { if (q.data) m.set(q.data.id, q.data); });
    return m;
  }, [assets]);

  // a run in progress is followed until it ends; its result lands on the node
  useEffect(() => {
    if (!run || !flow || ENDED.has(run.state)) return undefined;
    const t = window.setInterval(async () => {
      try {
        const now = await studioRunsApi.get(flow.id, run.id);
        setRun(now);
        // a made version is the node's chosen take on the server: read the nodes again — each node as
        // soon as IT is done (a Run all stays "running" until its last node), all of them when the run ends;
        // what comes after a done node takes its new version: every request is read again
        const moved = nodesMovedOn(run, now);
        if (ENDED.has(now.state)) {
          void qc.invalidateQueries({ queryKey: ["studio-v2", "node", flow.id] });
        } else {
          moved.forEach((nodeId) => { void qc.invalidateQueries({ queryKey: ["studio-v2", "node", flow.id, nodeId] }); });
        }
        if (ENDED.has(now.state) || moved.length) void qc.invalidateQueries({ queryKey: ["studio-v2", "request", flow.id] });
      } catch { /* the next tick asks again */ }
    }, 1500);
    return () => window.clearInterval(t);
  }, [run, flow, qc]);

  // a reopened page (a reload, a second tab) finds the flow's run that has not ended and follows it —
  // the server kept making all along (lost in the rebuild; inventory 2026-11-25, rank 5)
  const flowId = flow?.id;
  useEffect(() => {
    if (!flowId) return undefined;
    let gone = false;
    studioRunsApi.active(flowId).then((a) => { if (!gone && a) setRun((r) => r ?? a); }).catch(() => { /* none to follow */ });
    return () => { gone = true; };
  }, [flowId]);

  const kindsRef = useRef(kinds);
  kindsRef.current = kinds;
  const startRun = useCallback(async (targets: string[] | "all", startedBy?: "tonight"): Promise<FlowRun | null> => {
    setRunNote(null);
    await settled();
    const id = readKey();
    if (!id) return null;
    try {
      const started = await studioRunsApi.start(id, targets, startedBy);
      setRun(started);
      // OWNER FIX 1: Run all skips a node that needs an input, and what depends on it — and says which, and why
      const skipped = Object.entries(started.nodes).filter(([, n]) => n.state === "skipped" && n.message);
      if (skipped.length) {
        const title = (nid: string) => findKind(kindsRef.current, docRef.current.nodes.find((x) => x.id === nid)?.kind)?.label ?? nid;
        setRunNote(`Skipped: ${skipped.map(([nid, n]) => `${title(nid)} — ${(n.message ?? "").replace(/^Skipped: /, "")}`).join(" · ")}`);
      }
      return started;
    } catch (e) {
      setRunNote(runRefusal(e)?.message ?? (e instanceof Error ? e.message : "The run did not start"));
      return null;
    }
  }, [settled]);
  // Stop: the run this page follows is cancelled (the server stops what it was making)
  const runRef = useRef(run);
  runRef.current = run;
  const stopRun = useCallback(async () => {
    const r = runRef.current;
    const id = readKey();
    if (!r || !id || ENDED.has(r.state)) return;
    try { setRun(await studioRunsApi.control(id, r.id, "cancel")); }
    catch (e) { setRunNote(runRefusal(e)?.message ?? (e instanceof Error ? e.message : "The run did not stop")); }
  }, []);

  // Replace on a maker (owner F18b "A"): the server makes the Library item a take of the node and
  // chooses it; the doc's result then names what the node shows (the chosen take stays the truth)
  const adopt = useCallback(async (nodeId: string, it: MadeItem) => {
    await settled();
    const id = readKey();
    if (!id) return;
    try {
      await studioRunsApi.adopt(id, nodeId, it.id);
      void qc.invalidateQueries({ queryKey: ["studio-v2", "node", id, nodeId] });
      void qc.invalidateQueries({ queryKey: ["studio-v2", "request", id] });
      setTask(null);
    } catch (e) {
      const said = runRefusal(e)?.message ?? (e instanceof Error ? e.message : "It could not be replaced");
      setTask((t) => (t ? { ...t, said: said.charAt(0).toUpperCase() + said.slice(1) } : t));
    }
  }, [settled, qc]);

  const canvasRef = useRef<HTMLDivElement>(null);
  // a new node goes to the middle of the part of the canvas the dock leaves free
  const centre = view.centre;
  // a start card adds two nodes: once they are measured, the view frames them
  const fitPending = useRef(false);
  const measuredAll = useNodesInitialized();
  useEffect(() => {
    if (fitPending.current && measuredAll) { fitPending.current = false; void view.fit({ padding: 0.2, maxZoom: 1 }); }
  }, [measuredAll, view]);
  // a node's size: measured, else what a node like it measures here, else the guess
  const sizeOf = (n: Pick<StudioNode2, "id" | "kind">) => {
    const m = [n.id, ...doc.nodes.filter((o) => o.kind === n.kind).map((o) => o.id)]
      .map((id) => nodeUi[id]?.measured).find((x) => x?.width && x?.height);
    return m?.width && m?.height ? { w: m.width, h: m.height } : GUESS[roleOf(n)];
  };
  // THE one placement rule for a node this page creates — an Add, a Library tile, a drop, a Duplicate, a start
  // card (D1's class): the nearest spot near the one meant where no node's box is (graph/editor freeSpot),
  // measured against the nodes' real sizes; the view moves only as far as it takes to show it whole in the
  // free part; and once it is measured it is placed again with its real size (the settle effect below)
  const placed = useRef(new Map<string, number>());
  const place = (id: string, meant: { x: number; y: number }, size: { w: number; h: number }, also: readonly PlacedBox[] = []) => {
    placed.current.set(id, Date.now() + SETTLE_MS);
    const pos = freeSpot(meant, size, [...doc.nodes.map((n) => ({ x: n.x, y: n.y, ...sizeOf(n) })), ...also]);
    void view.reveal({ ...pos, ...size }, { duration: 200 });
    return pos;
  };
  useEffect(() => {
    if (!placed.current.size) return;
    const now = docRef.current;
    const moved: Record<string, PlacedBox> = {};
    for (const [id, until] of [...placed.current]) {
      const n = now.nodes.find((x) => x.id === id);
      const ui = nodeUi[id];
      if (!n || Date.now() > until || ui?.dragging) { placed.current.delete(id); continue; }
      if (!ui?.measured?.width || !ui.measured.height) continue;
      const size = { w: ui.measured.width, h: ui.measured.height };
      const others = now.nodes.filter((o) => o.id !== id).map((o) => moved[o.id] ?? { x: o.x, y: o.y, ...sizeOf(o) });
      const spot = freeSpot({ x: n.x, y: n.y }, size, others);
      if (spot.x !== n.x || spot.y !== n.y) moved[id] = { ...spot, ...size };
    }
    const ids = Object.keys(moved);
    if (!ids.length) return;
    save({ ...now, nodes: now.nodes.map((x) => (moved[x.id] ? { ...x, x: moved[x.id]!.x, y: moved[x.id]!.y } : x)) });
    for (const id of ids) void view.reveal(moved[id]!, { duration: 200 });
  }, [nodeUi]); // eslint-disable-line react-hooks/exhaustive-deps
  const add = useCallback((d: Drop, at?: { x: number; y: number }) => {
    let node: StudioNode2;
    if (d.kind === "item") {
      node = { id: nid("src"), kind: "source", x: 0, y: 0,
        item: { asset: d.item.id, media: d.item.media, name: d.item.name, ...(d.item.cast ? { cast: d.item.cast } : {}) } };
    } else if (d.kind === "text") {
      // ONE Text node (owner, as in his prototype): its first model, "Written by you", is its default
      const first = firstReady(kinds, "text");
      node = { id: nid("txt"), kind: "text", x: 0, y: 0, text: "", ...(first ? { model: first.id } : {}) };
    }
    else {
      // a maker stores Make's pick for the FLOW's quality at creation (owner 2026-11-25): page and server
      // name the same model; it follows the flow's quality until he sets one of its own
      const model = firstReady(kinds, d.maker, flowQuality(doc)) ?? findKind(kinds, d.maker)?.models[0];
      node = { id: nid("mk"), kind: d.maker, x: 0, y: 0, ...(model ? { model: model.id } : {}) };
    }
    // a drop is meant where it was let go; any other add, the middle of the free part of the canvas
    const size = sizeOf(node);
    const c = centre();
    const pos = place(node.id, at ?? { x: c.x - size.w / 2, y: c.y - size.h / 2 }, size);
    save({ ...doc, nodes: [...doc.nodes, { ...node, ...pos }] });
  }, [doc, centre, save, nodeUi, view, kinds]); // eslint-disable-line react-hooks/exhaustive-deps

  const patch = useCallback((id: string, p: Partial<StudioNode2>) =>
    save({ ...doc, nodes: doc.nodes.map((n) => (n.id === id ? { ...n, ...p } : n)) }), [doc, save]);
  const remove = useCallback((id: string) => {
    const next = withoutNode(doc, id);
    save(next, !next.nodes.length);
  }, [doc, save]);
  // a copy is meant right beside its original (tester D1: it went 40 px over it and covered its dots and
  // its neighbour's) — the one placement rule moves it on when that spot is taken
  const duplicate = useCallback((id: string) => {
    const n = doc.nodes.find((x) => x.id === id);
    if (!n) return;
    const size = sizeOf(n);
    const copy = { ...n, id: nid(roleOf(n) === "maker" ? "mk" : roleOf(n) === "text" ? "txt" : "src") };
    const pos = place(copy.id, { x: n.x + size.w + FREE_GAP, y: n.y }, size);
    save({ ...doc, nodes: [...doc.nodes, { ...copy, ...pos }] });
  }, [doc, save, nodeUi, view]); // eslint-disable-line react-hooks/exhaustive-deps
  const findModel = useCallback((module: string) => {
    const a = abOf(module)?.readiness?.action;
    navigate(a?.kind === "find_model" ? findModelHref(a.mode) : abilityHref(module));
  }, [navigate, abOf]);

  // a task's node is on top, and the nodes it would cover step aside (§3b); they come back when it closes
  const boxOf = (n: StudioNode2): Box => ({ x: n.x, y: n.y, ...sizeOf(n) });
  // …and the view keeps the whole task in sight as it grows (a page of pictures loads, the next page)
  const taskId = taskNode?.id;
  const taskH = taskId ? nodeUi[taskId]?.measured?.height : undefined;
  useEffect(() => {
    if (!taskId) return undefined;
    const t = window.setTimeout(() => { void view.fit({ nodes: [{ id: taskId }], padding: 0.08, maxZoom: rf.getZoom(), duration: 200 }); }, 120);
    return () => window.clearTimeout(t);
  }, [taskId, taskH, rf, view]);
  const aside = taskNode
    ? stepAside(boxOf(taskNode), Object.fromEntries(doc.nodes.filter((n) => n.id !== taskNode.id).map((n) => [n.id, boxOf(n)])))
    : {};

  // which connections the page takes: THE one rule — the input of the target's model accepts what the output carries
  const canConnect = (c: { source: string | null; sourceHandle?: string | null; target: string | null; targetHandle?: string | null }) =>
    !!c.source && !!c.target && !!c.targetHandle
      && fits(kinds, doc, { source: c.source, sourceHandle: c.sourceHandle ?? ITEM, target: c.target, targetHandle: c.targetHandle });
  const connectNow = (c: Connection | Link) => {
    if (!c.source || !c.target || !c.targetHandle) return;
    save(connect(kinds, doc, { source: c.source, sourceHandle: c.sourceHandle ?? ITEM, target: c.target, targetHandle: c.targetHandle }));
  };

  // EVERY CONNECT PATH, ONE RESOLVER (O1): a drag let go on a dot or a body, a click or Enter on a dot,
  // a click on a body — all go through resolveConnect; a refusal says why in the hint line
  const nodeData = (id: string): LinkNode | undefined => rfNodes.find((x) => x.id === id)?.data as MediaNodeData | undefined;
  const resolve = (from: LinkEnd, to: { node: string; handle: string | null }) => resolveConnect(from, to, nodeData, canConnect);
  const settle = (r: ReturnType<typeof resolve>) => {
    if (!r) return;
    if ("connect" in r) connectNow(r.connect);
    else setFlash(r.refused);
  };
  /** the other end of a connection started by a click or Enter (React Flow keeps its start) */
  const linkTo = (to: { node: string; handle: string | null }): boolean => {
    const start = store.getState().connectionClickStartHandle;
    if (!start) return false;
    // its own node's body (the very click that started it bubbles there): not an end
    if (start.nodeId === to.node && to.handle === null) return false;
    store.setState({ connectionClickStartHandle: null });
    if (start.nodeId === to.node && start.id === to.handle) return true;      // the same dot again: put down
    settle(resolve({ node: start.nodeId, handle: start.id ?? null, type: start.type }, to));
    return true;
  };

  // a maker's REQUEST now (the one builder the run uses): what it needs, why it cannot run, what its model does not take
  const requests = useQueries({ queries: makerIds.map((id) => ({
    queryKey: ["studio-v2", "request", flow?.id, id, flow?.version ?? 0],
    queryFn: () => studioContractApi.request(flow?.id as string, id),
    enabled: !!flow, staleTime: 10_000,
  })) });
  const requestOf = new Map<string, NodeRequest | undefined>(makerIds.map((id, i) => [id, requests[i]?.data]));
  const sources = doc.nodes.filter((n) => n.kind === "source" && n.item?.asset && n.item.media === "image");
  // CLASS A11, OPENING A PAGE WRITES (todo 62da2b87): a reading is work okuro does and stores for a picture
  // (Q10 B / Q7 C), so opening a flow starts none. On open each picture shows what okuro ALREADY has (a GET);
  // a reading starts (POST) only for a picture whose property or "Add a property" he opened.
  const [askedRead, setAskedRead] = useState<ReadonlySet<string>>(() => new Set());
  const askRead = (id: string) => setAskedRead((s) => (s.has(id) ? s : new Set([...s, id])));
  const known = (r: Reading | Unread | undefined): Reading | undefined => (r?.state === "done" ? r as Reading : undefined);
  const storedReads = useQueries({ queries: sources.map((n) => storedReadingQuery(scope, qc, { asset: n.item!.asset })) });
  const readings = useQueries({ queries: sources.map((n) => readingQuery(scope, qc, { asset: n.item!.asset }, {}, askedRead.has(n.id))) });
  const readingOf = new Map(sources.map((n, i) => [n.id, readings[i]?.data ?? known(storedReads[i]?.data)]));
  // the properties he typed (Q10 B): each one read from its picture on demand — on open, only what okuro has
  const typed = sources.flatMap((n) => (n.own ?? []).map((word) => ({ node: n.id, asset: n.item!.asset, word })));
  const typedStored = useQueries({ queries: typed.map((t) => storedReadingQuery(scope, qc, { asset: t.asset }, { property: t.word })) });
  const typedReads = useQueries({ queries: typed.map((t) => readingQuery(scope, qc, { asset: t.asset }, { property: t.word }, askedRead.has(t.node))) });
  const typedOf = (id: string) => typed.map((t, i) => [t, typedReads[i]?.data ?? known(typedStored[i]?.data)] as const).filter(([t]) => t.node === id);
  // what each input accepts and each output carries: the resolver words its refusals with them
  const contractOf = (n: StudioNode2) => ({
    accepts: Object.fromEntries((modelOf(kinds, n)?.inputs ?? []).map((i) => [i.key, i.accepts])),
    types: Object.fromEntries(nodeOutputs(kinds, n).map((o) => [o.id, outputType(kinds, n, o.id) ?? "image"])),
  });
  const rfNodes: Node[] = doc.nodes.map((n) => {
    const kind = findKind(kinds, n.kind);
    const runNode = run?.nodes[n.id];
    let data: MediaNodeData;
    if (isMaker(n)) {
      const model = modelOf(kinds, n);
      const ab = abOf(model?.module);
      const req = requestOf.get(n.id);
      const inputs = nodeInputs(kinds, doc, n);
      const shown = shownOf(n.id);
      const made = shown?.asset_ids[0];
      const res = made ? urlOf.get(made) : undefined;
      const media = typeMedium(kind?.makes);
      // can it make now — and if not, why, in the server's readiness words (U1)
      const can = availability(kind, model, ab);
      const st = stateOf(runNode?.state, !!made, can.ready);
      const title = kind?.label ?? n.kind;
      // what keeps Run off, from the one request builder: refused as drawn, else a required input
      const blocked = req?.refused[0] ?? req?.needs[0] ?? null;
      data = {
        // what it made is its medium; words (a rewrite, a description) show as words
        role: "maker", title, medium: made ? { url: signed(`/api/assets/media/${made}/file`), media: res?.media ?? media,
          ...(media === "text" ? { text: res?.text ?? "" } : {}) } : null,
        // a model's name is the server's (the kinds table): never made here
        model: model?.name ?? null, models: listedModels(kind), says: can.says,
        inputs, outputs: nodeOutputs(kinds, n),
        state: st, pct: runNode?.pct ?? null,
        note: st === "failed" ? (runNode?.error ?? runNode?.message ?? "The run failed")
          : runNode?.state === "skipped" ? (runNode.message ?? blocked)
            : st === "unavailable" ? null : blocked,
        needs: blocked,
        highlight: runNode?.state === "running",
        onRun: () => { void startRun([n.id]); }, onModel: (id) => patch(n.id, { model: id }),
        // what it runs at, beside its model (look 0A): the flow's, or its own from this menu
        quality: ((c) => (c ? { ...c, onChange: (v: string) => save(withQuality(doc, n.id, pickedQuality(v))) } : null))(
          qualityChoice(doc, n, model)),
        onFindModel: model && n.kind !== "combine" ? () => findModel(model.module) : undefined,
        onDisconnect: (input) => save(disconnect(doc, n.id, input)),
        // Replace (§3a #8, Q5 A, owner F18b "A"): a Library item becomes this node's chosen version
        onReplace: () => setTask({ node: n.id, kind: "replace", q: "" }),
        mark: res?.from_scope === "normal" ? "From normal" : null,
        ...contractOf(n),
      };
      const tv = takesOf.get(n.id);
      if (tv && tv.takes.length) {
        // the version that flows on is the server's chosen take
        const at = Math.max(0, tv.takes.findIndex((t) => t.id === shown?.id));
        // a score whose length was held to what the model makes says so on the music (owner: clamp and say so)
        if (shown?.score?.says) data.mark = shown.score.says.charAt(0).toUpperCase() + shown.score.says.slice(1);
        data.versions = {
          at: at + 1, total: tv.takes.length,
          onPrev: () => { const t = tv.takes[at - 1]; if (t) void choose(n.id, t); },
          onNext: () => { const t = tv.takes[at + 1]; if (t) void choose(n.id, t); },
          onShowAll: () => setTask({ node: n.id, kind: "versions", q: "" }),
        };
        if (task?.node === n.id && task.kind === "versions") {
          const urlOfTake = (t: Take) => signed(`/api/assets/media/${t.asset_ids[0]}/file`);
          const comparing = task.compare ?? null;
          data.task = {
            title: comparing ? "Compare two versions" : "Versions", search: null,
            count: `${tv.takes.length} version${tv.takes.length === 1 ? "" : "s"}${shown?.locked ? " · this one is kept" : ""}`,
            choices: tv.takes.map((t, i) => ({ id: t.id, url: urlOfTake(t), media,
              name: `Version ${i + 1}${t.adopted ? " · from the Library" : ""}`,
              current: comparing ? comparing.includes(t.id) : i === at })),
            compared: (comparing ?? []).map((id) => {
              const i = tv.takes.findIndex((t) => t.id === id);
              return { id, url: urlOfTake(tv.takes[i] as Take), media, name: `Version ${i + 1}` };
            }),
            actions: [
              { label: comparing ? "Stop comparing" : "Compare two", pressed: !!comparing,
                on: () => setTask({ ...task, compare: comparing ? null : [] }) },
              ...(shown && flow ? [{ label: shown.locked ? "Kept" : "Keep this version", pressed: shown.locked,
                on: () => { void studioRunsApi.take(flow.id, n.id, shown.id, shown.locked ? "unlock" : "lock").then(() => qc.invalidateQueries({ queryKey: ["studio-v2", "node", flow.id, n.id] })); } }] : []),
            ],
            onChoose: (id) => {
              if (comparing) { setTask({ ...task, compare: [...comparing.filter((x) => x !== id), id].slice(-2) }); return; }
              const t = tv.takes.find((x) => x.id === id); if (t) void choose(n.id, t); setTask(null);
            },
            onDone: () => setTask(null),
          };
        }
      }
      // Download saves what the node shows now (its chosen version)
      const showing = data.medium?.url;
      if (showing && res) data.onDownload = () => saveFile(showing, res, title);
    } else if (n.kind === "text") {
      // "Written by you": his words, never run. Its model list is the Text kind's ("Written by you", then the
      // rewrite models): picking one makes it a maker with a Text input; a wire into it stays, "Not used by …"
      data = { role: "text", title: "Text", medium: { media: "text", text: n.text ?? "" },
        model: modelOf(kinds, n)?.name ?? null, models: listedModels(kind), inputs: nodeInputs(kinds, doc, n),
        outputs: nodeOutputs(kinds, n), onModel: (id) => patch(n.id, { model: id }),
        onDisconnect: (input) => save(disconnect(doc, n.id, input)),
        state: "done", pct: null, note: null, highlight: false, onText: (text) => patch(n.id, { text }), ...contractOf(n) };
    } else {
      const item = n.item?.asset ? urlOf.get(n.item.asset) : undefined;
      const mine = typedOf(n.id);
      // what okuro read in each property (his own words too), by output key
      const readOf = propertyReads(readingOf.get(n.id), mine.map(([t, r]) => [t.word, r] as const));
      const props = nodeOutputs(kinds, n, readOf);
      // clicking a property opens what okuro read in it (Q7 C): his change is what moves on. Not read yet: the
      // open is what asks okuro to read the picture (class A11) — every property opens until the reading is done
      const readDone = readingOf.get(n.id)?.state === "done";
      for (const p of props) {
        if (p.id === ITEM) continue;
        const said = editedWords(doc, n.id, p.id);
        if (readOf.has(p.id) || p.id.startsWith(`${OWN}:`) || !readDone) {
          p.onOpen = () => { askRead(n.id); setTask({ node: n.id, kind: "property", handle: p.id, q: said ?? readOf.get(p.id) ?? "" }); };
        }
      }
      data = { role: "source", title: n.item?.name ?? "Item", medium: item ? { url: signed(item.url), media: item.media ?? n.item?.media ?? "image" } : null,
        model: null, models: [], inputs: [], outputs: props,
        state: "done", pct: null,
        note: readingOf.get(n.id)?.state === "failed" || readingOf.get(n.id)?.state === "refused" ? (readingOf.get(n.id)?.error ?? null) : null,
        highlight: false,
        onDownload: item ? () => saveFile(signed(item.url), item, n.item?.name ?? "okuro") : undefined,
        onReplace: () => setTask({ node: n.id, kind: "replace", q: "" }),
        // adding a property of his own is asking okuro to read the picture for it (class A11: never on open)
        onAddProperty: n.item?.media === "image"
          ? () => { askRead(n.id); setTask({ node: n.id, kind: "add", q: "" }); } : undefined,
        mark: item?.from_scope === "normal" ? "From normal" : null, ...contractOf(n) };
      if (task?.node === n.id && task.kind === "property" && task.handle) {
        const out = task.handle;
        const read = readOf.get(out) ?? "";
        const linked = wiresFrom(doc, n.id, out).length;
        const changed = editedWords(doc, n.id, out);
        const word = props.find((p) => p.id === out)?.label.split(" · ")[0] ?? out;
        const mineToo = out.startsWith(`${OWN}:`);
        const whole = readingOf.get(n.id)?.description;
        // KEEP lives in a person's or a place's back (design v2 §7): it becomes a Character or a Place in the Library
        const keepRole = out === "character" ? "person" as const : out === "scene" ? "place" as const : null;
        const asset = n.item?.asset;
        const name = n.item?.name ?? word;
        const keep = keepRole && asset ? [{
          label: keepRole === "person" ? "Keep as Character" : "Keep as Place",
          on: () => {
            void castApi.create({ name, role: keepRole, pictures: [{ asset }], facts: [], source: { asset, handle: keepRole === "person" ? "Person" : "Place" } })
              .then(async (c) => {
                void qc.invalidateQueries({ queryKey: ["studio-v2", "cast"] });
                if (keepRole !== "person") { setTask({ ...task, said: `Kept as the Place "${c.name}".` }); return; }
                const started = await viewsApi.start({ cast: c.id });
                setTask({ ...task, said: `Kept as the Character "${c.name}". ${started.views.says}` });
              })
              .catch((e) => setTask({ ...task, said: e instanceof Error ? e.message : "Could not keep it." }));
          },
        }] : [];
        data.task = {
          title: word, search: null, choices: [],
          lines: [read ? `okuro read: ${read}` : "okuro has not read it yet.", ...(whole ? [`The whole picture: ${whole}`] : [])],
          // the edit lives on this property (point 5b): change it now, connect it now or later
          write: read ? { value: task.q, label: "What moves on", placeholder: read, multiline: true, maxLength: 2000, onChange: (q) => setTask({ ...task, q }) } : null,
          count: task.said ?? (linked ? `What you write here moves on to ${linked === 1 ? "the node" : `${linked} nodes`} it is connected to.`
            : "What you write here moves on to every node you connect it to."),
          actions: [
            ...keep,
            ...(changed ? [{ label: "Use what okuro read", on: () => { save(withWords(doc, n.id, out, null, read)); setTask({ ...task, q: read }); } }] : []),
            ...(mineToo ? [{ label: "Remove this property", on: () => {
              const gone = out.slice(OWN.length + 1).toLowerCase();   // his word, as typed
              const { [out]: _gone, ...left } = n.said ?? {};          // its edit goes with it
              save({ ...doc, nodes: doc.nodes.map((x) => (x.id === n.id ? { ...x, own: (x.own ?? []).filter((w) => w.toLowerCase() !== gone),
                said: Object.keys(left).length ? left : undefined } : x)),
                wires: doc.wires.filter((w) => !(w.from.node === n.id && w.from.out === out)) });
              setTask(null);
            } }] : []),
          ],
          onChoose: () => {},
          onDone: () => { if (read) save(withWords(doc, n.id, out, task.q, read)); setTask(null); },
        };
      }
      if (task?.node === n.id && task.kind === "add") {
        const have = n.own ?? [];
        data.task = {
          title: "Add a property", search: null, choices: [],
          lines: ["A word okuro reads from this picture: energy, style, lighting …"],
          write: { value: task.q, label: "Property", placeholder: "energy", multiline: false, maxLength: 40,
            onChange: (q) => setTask({ ...task, q: q.replace(/["\\]/g, "") }) },
          count: have.length ? `Yours here: ${have.join(", ")}` : "",
          onChoose: () => {},
          onDone: () => {
            const w = task.q.trim();
            if (w && !have.some((x) => x.toLowerCase() === w.toLowerCase())) patch(n.id, { own: [...have, w] });
            setTask(null);
          },
        };
      }
    }
    // REPLACE FROM THE LIBRARY (§3a #8, Q5 A): a picture node swaps its item; a MAKER takes the
    // pick as its chosen version — the server makes it a take (owner F18b "A"), so it flows on
    if (task?.node === n.id && task.kind === "replace") {
      const list = pick.data?.items ?? [];
      const total = pick.data?.total ?? list.length;
      const from = pickPage * TASK_PAGE;
      const maker = isMaker(n);
      const now = maker ? shownOf(n.id)?.asset_ids[0] : n.item?.asset;
      data.task = {
        title: "Replace from Library",
        search: { value: task.q, placeholder: `Search ${MEDIUM_WORDS[replaceMedium]}`, onChange: (q) => setTask({ ...task, q, page: 0, said: undefined }) },
        count: task.said ?? (pick.isLoading ? "Loading…" : list.length ? `${from + 1}–${from + list.length} of ${total}` : "Nothing found"),
        // the whole library, a page at a time (F10): never only the first 12
        paging: {
          onPrev: pickPage > 0 ? () => setTask({ ...task, page: pickPage - 1 }) : null,
          onNext: from + list.length < total ? () => setTask({ ...task, page: pickPage + 1 }) : null,
        },
        choices: list.map((it) => ({ id: it.id, url: signed(it.url), media: it.media ?? replaceMedium, name: it.name, current: it.id === now })),
        onChoose: (id) => {
          const it = list.find((x) => x.id === id);
          if (!it) return;
          if (maker) { void adopt(n.id, it); return; }
          // a new item: the kept Character or Place it was goes with the old one
          patch(n.id, { item: { asset: it.id, media: it.media ?? replaceMedium, name: it.name } });
          setTask(null);
        },
        onDone: () => setTask(null),
      };
    }
    // a click or Enter on a dot while a connection waits for its other end: the one resolver answers (O1)
    data.onLinkEnd = (portId) => linkTo({ node: n.id, handle: portId });
    // CONNECTING (§3b): the dots that take what is being connected light up, the others dim
    if (linkFrom && linkFrom.nodeId !== n.id) {
      const lf = linkFrom;
      if (lf.type === "source") {
        data.inputs = data.inputs.map((p) => ({ ...p,
          link: canConnect({ source: lf.nodeId, sourceHandle: lf.id, target: n.id, targetHandle: p.id }) ? "ok" as const : "off" as const }));
      } else {
        data.outputs = data.outputs.map((p) => ({ ...p,
          link: canConnect({ source: n.id, sourceHandle: p.id, target: lf.nodeId, targetHandle: lf.id }) ? "ok" as const : "off" as const }));
      }
    }
    data.dim = !!task && task.node !== n.id;
    // ✕ steps one layer back and never removes (owner 2026-11-21); Delete removes
    data.onClose = () => (task?.node === n.id ? setTask(null)
      : setNodeUi((p) => { const u = p[n.id]; return u ? { ...p, [n.id]: { ...u, selected: false } } : p; }));
    data.onRemove = () => { if (task?.node === n.id) setTask(null); remove(n.id); };
    data.onDuplicate = () => duplicate(n.id);
    const ui = nodeUi[n.id];
    const off = aside[n.id];
    return { id: n.id, type: "media", data,
      position: ui?.dragging && ui.position ? ui.position : { x: n.x + (off?.dx ?? 0), y: n.y + (off?.dy ?? 0) },
      ...(ui?.measured ? { measured: ui.measured } : {}),
      ...(ui?.width != null ? { width: ui.width } : {}), ...(ui?.height != null ? { height: ui.height } : {}),
      selected: !!ui?.selected, dragging: !!ui?.dragging,
      // the task's node above every other; the others give way and hold still until it closes
      // (above a selected node too: React Flow lifts a selected one by 1000)
      ...(task?.node === n.id ? { zIndex: 5000 } : {}),
      // every node is a Dock element: the others dim while the Dock is at one (component.dock)
      ...(task && task.node !== n.id ? { draggable: false, className: "studio2-aside" } : { className: "studio2-node" }),
      domAttributes: { "data-dock-element": "" } as Node["domAttributes"],
    };
  });
  // ONE wire shape: an output of a node into an input of its target's model, in what it carries' colour —
  // a wire its model does not take stays, faded (Q6 A: "Not used by …" on its dot)
  const unused = new Set([...requestOf.values()].flatMap((r) => (r?.unused ?? []).map((u) => u.wire)));
  // a wire into a Text node "Written by you" stays, faded: its model takes no input
  for (const w of doc.wires) {
    const to = doc.nodes.find((x) => x.id === w.to.node);
    if (to?.kind === "text" && !isMaker(to)) unused.add(w.id);
  }
  // a wire into a node the run is making on flows (owner 2026-11-25 "B": the shared module's flowing wire)
  const making = (id: string) => !!run && !ENDED.has(run.state) && run.nodes[id]?.state === "running";
  const rfEdges: Edge[] = flowingWires(doc.wires.map((w) => {
    const src = doc.nodes.find((n) => n.id === w.from.node);
    const type = outputType(kinds, src, w.from.out) ?? (w.from.out === LAST_FRAME ? "image" : null);
    return { id: w.id, source: w.from.node, sourceHandle: w.from.out, target: w.to.node, targetHandle: w.to.in,
      style: { stroke: mediaColour(colourOf(type)), strokeWidth: 2, ...(unused.has(w.id) ? { opacity: 0.35 } : {}) } };
  }), making);

  // Esc and leaving Studio give the shell its chrome back (owner Q16.6)
  const chromeRef = useRef(chrome);
  chromeRef.current = chrome;
  useEffect(() => () => chromeRef.current.show(), []);
  useEffect(() => {
    if (!chrome.hidden) return undefined;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") chrome.show(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [chrome]);

  // a start card brings Text as a node, a picture or a sound from the Library (§8)
  const bring = (b: Bring) => {
    if (b === "text") { add({ kind: "text" }); return; }
    setLibChoice(true);
    setLibTab("items");
    setShelf(b);
    setFlash(b === "image" ? "Pick a picture in the Library and drag it onto the canvas" : "Pick a sound in the Library and drag it onto the canvas");
    window.requestAnimationFrame(() => searchRef.current?.focus());
  };

  const running = run && !ENDED.has(run.state) ? doc.nodes.find((n) => run.nodes[n.id]?.state === "running") : undefined;
  const held = run && !ENDED.has(run.state) && run.hold?.says ? `The run ${run.hold.says}` : null;

  // ======== THE DOCK (component.dock; plan e4390f7c §4 M2): Studio's one instrument ========
  const dockToast = useDockToast();
  const active = !!run && !ENDED.has(run.state);
  const makers = doc.nodes.filter(isMaker).length;
  // what the old dock's hint line said goes to a toast (one line of icons, owner 09111745)
  useEffect(() => { if (flash) dockToast(flash); }, [flash, dockToast]);
  useEffect(() => { if (runNote) dockToast(runNote); }, [runNote, dockToast]);
  useEffect(() => { if (note) dockToast(note); }, [note, dockToast]);
  // the old hint line's guidance (one line of icons, owner 09111745): while a connection is
  // being made, ONE toast says what to do and goes when it ends; a flow with nodes and no wire
  // yet says how to connect, once per flow
  const connecting = dragFrom ? (linkFrom?.type === "source" ? "Drop it on an input that lights up, or on the node"
    : "Drop it on an output that lights up, or on the node")
    : clickFrom ? (clickFrom.type === "source" ? "Now pick the input it goes into — Esc cancels" : "Now pick the output that goes here — Esc cancels")
      : null;
  useEffect(() => {
    if (connecting) toast(connecting, { id: "studio2-connect", duration: Infinity });
    else toast.dismiss("studio2-connect");
  }, [connecting]);
  const taught = useRef(new Set<string>());
  const unwired = loaded && doc.nodes.length >= 2 && !doc.wires.length;
  useEffect(() => {
    const key = flow?.id ?? "new";
    if (!unwired || taught.current.has(key)) return;
    taught.current.add(key);
    dockToast("Drag from a node's right edge to an input on another node, or press its dot and then the input's");
  }, [unwired, flow?.id, dockToast]);
  // a refused save waits for his choice (owner 2026-11-25 "A"): a toast that stays, with its two answers
  // its words on their own lines and the two answers under them (owner 2026-11-25 "A": words wrap,
  // never cut) — a plain toast puts both answers beside the words and squeezes them to a letter a line
  useEffect(() => {
    if (!refused) { toast.dismiss("studio2-held"); return; }
    const load = refused.kind === "stale" ? "Load the saved version" : "Restore the saved flow";
    const mine = refused.kind === "stale" ? "Save mine over it" : "Keep it empty";
    toast.custom(() => (
      <div ref={coHeld as React.Ref<HTMLDivElement>} data-okuro-members="button" className={`studio2-held ${TOAST_CLASSNAMES.toast}`} role="alert">
        <p className="studio2-held-words type-small text-fg">{refusalWords(refused)}</p>
        <div className="studio2-held-answers">
          <Button type="button" size="sm" variant="outline"
            onClick={() => { void loadSaved().then((ok) => { if (ok) { resetHistory(); setTask(null); } }); }}>{load}</Button>
          <Button type="button" size="sm" onClick={() => { void keepMine(); }}>{mine}</Button>
        </div>
      </div>
    ), { id: "studio2-held", duration: Infinity });
  }, [refused, loadSaved, keepMine, resetHistory, coHeld]);

  // ---- the flow list (S1b): every flow of this mode, newest first, by name · version · time
  const flowsQ = useQuery({ queryKey: ["studio-v2", "flows", scope], queryFn: studioFlowsApi.list, enabled: ext.isSuccess, staleTime: 5_000 });
  const flows = flowsQ.data ?? [];
  const current = flow ? flows.find((f) => f.id === flow.id) : undefined;
  // a stamp of the server is naive UTC: read through parseApiDate, never the Date constructor
  const hhmm = (iso: string) => { const d = parseApiDate(iso); return Number.isNaN(d.getTime()) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false }); };
  const flowLabel = (f: FlowSummary) => `${f.name} · v${f.id === flow?.id ? flow.version : f.version}${hhmm(f.updated_at) ? ` · ${hhmm(f.updated_at)}` : ""}`;
  const [renameText, setRenameText] = useState("");
  const [deleting, setDeleting] = useState(false);
  const opened = (err: string | null) => {
    if (err) { dockToast(err); return; }
    resetHistory(); setTask(null); fitPending.current = true;
    void flowsQ.refetch();
  };
  const newFlow = async () => {
    const back = flow?.id ?? null;
    let made: FlowSummary;
    try { made = await studioFlowsApi.create({ name: "Studio", doc: EMPTY_DOC }); }
    catch (e) { dockToast(e instanceof Error ? e.message : "A new flow could not be made"); return; }
    const err = await openFlow(made.id);
    opened(err);
    if (err) return;
    dockToast(`New flow “${made.name}”`, { action: { label: "Undo", onClick: () => {
      void studioFlowsApi.remove(made.id).catch(() => undefined).then(async () => {
        if (back) opened(await openFlow(back));
        else { fresh(); resetHistory(); setTask(null); forgetKey(); void flowsQ.refetch(); }
      });
    } } });
  };
  // the notice of a flow the old Studio made: it stays while that flow is open, its way on is New flow
  const hiddenParts = oldShown?.hidden ?? 0;
  const newFlowRef = useRef(newFlow);
  newFlowRef.current = newFlow;
  useEffect(() => {
    if (!isOld) { toast.dismiss("studio2-old"); return undefined; }
    toast(`${OLD_STUDIO} — read-only: it is kept as it is and never runs here${hiddenParts
      ? ` · ${hiddenParts} of its parts have no node in this Studio` : ""}`,
    { id: "studio2-old", duration: Infinity, action: { label: "New flow", onClick: () => { void newFlowRef.current(); } } });
    return () => { toast.dismiss("studio2-old"); };
  }, [isOld, hiddenParts]);
  const removeFlow = async () => {
    setDeleting(false);
    if (!flow) return;
    const gone = flow.id;
    try { await studioFlowsApi.remove(gone); }
    catch (e) {
      const r = refusalOf(e);
      dockToast(r?.kind === "film" ? "This flow belongs to a film — change it in Shots"
        : /run/i.test(e instanceof Error ? e.message : "") ? "A run is going — stop it first"
          : e instanceof Error ? e.message : "It could not be deleted");
      return;
    }
    const left = (await flowsQ.refetch()).data?.filter((f) => f.id !== gone) ?? [];
    if (left[0]) { opened(await openFlow(left[0].id)); }
    else { fresh(); resetHistory(); setTask(null); forgetKey(); }
    dockToast("Flow deleted — its made items stay in the Library");
  };
  // the drilled path is item ids: "flow:<id>" (the current flow), then "flow:<id>/flow:rename"
  const flowsOpen = (level: string | null): DockLevel => {
    if (flow && level === `flow:${flow.id}`) {
      return { kind: "items", items: [
        { id: "flow:rename", icon: Pencil, label: isOld ? `Rename — ${OLD_STUDIO}: kept as it is` : "Rename", disabled: isOld,
          onSelect: () => setRenameText(current?.name ?? "Studio"), open: flowsOpen },
        { id: "flow:delete", icon: Trash2, label: active ? "A run is going — stop it first" : "Delete this flow", disabled: active,
          onSelect: () => setDeleting(true), closeOnAnswer: true },
      ] };
    }
    if (flow && level === `flow:${flow.id}/flow:rename`) {
      return { kind: "search", value: renameText, placeholder: current?.name ?? "Studio", label: "Flow name", onChange: setRenameText,
        onSubmit: (v) => {
          const name = v.trim();
          if (!name || name === current?.name) return;
          void rename(name).then((err) => { if (err) dockToast(err); else { dockToast(`Renamed to “${name}”`); void flowsQ.refetch(); } });
        } };
    }
    const list: DockItem[] = flows.map((f) => ({
      id: `flow:${f.id}`, icon: Workflow, text: flowLabel(f), label: flowLabel(f), selected: f.id === flow?.id,
      // the current flow opens its own functions (Rename · Delete); another one opens on the answer
      ...(f.id === flow?.id ? { open: flowsOpen } : { closeOnAnswer: true, onSelect: () => { void openFlow(f.id).then(opened); } }),
    }));
    return { kind: "items", items: [...list, { id: "flow:new", icon: Plus, label: "New flow", closeOnAnswer: true, onSelect: () => { void newFlow(); } }] };
  };

  // ---- add: Text · Picture · Film · Sound; a new node lands at the visible centre, Undo in the toast
  const filmKind = (kinds?.kinds ?? []).find((k) => k.makes === "film" && k.models.length);
  const added = (what: string) => dockToast(`Added ${what}`, { action: { label: "Undo", onClick: history.undo } });
  const addOpen = (): DockLevel => ({ kind: "items", items: [
    { id: "add:text", icon: Type, label: "Text", closeOnAnswer: true, onSelect: () => { add({ kind: "text" }); added("Text"); } },
    { id: "add:picture", icon: ImageIcon, label: "Picture — from the Library", closeOnAnswer: true, onSelect: () => bring("image") },
    ...(filmKind ? [{ id: "add:film", icon: Film, label: filmKind.label, closeOnAnswer: true,
      onSelect: () => { add({ kind: "maker", maker: filmKind.id }); added(filmKind.label); } }] : []),
    { id: "add:sound", icon: AudioLines, label: "Sound — from the Library", closeOnAnswer: true, onSelect: () => bring("audio") },
  ] });

  // ---- zoom (K2B): the Dock's one zoom tool, on this canvas
  const canvasZoom = useCanvasZoom();
  const quality = flowQuality(doc);

  const hintNow = held ?? (running ? `Running ${findKind(kinds, running.kind)?.label ?? "a node"}` : null);
  const groups: DockGroup[] = [
    { id: "go", items: [
      { id: "library", icon: Library, memberRef: coLibrary, active: libOpen,
        label: libOpen ? "Library — tap to close it" : "Library — pictures, films, sounds and the nodes you can add",
        onSelect: () => setLibChoice(!libOpen) },
      // the mode (isolation) is the band's: PRODUCE's header shows it, and a banner over every section
      { id: "flows", icon: Workflow, memberRef: coFlows, label: `Flows — ${current ? flowLabel(current) : "not saved yet"}`,
        onSelect: () => { void flowsQ.refetch(); }, open: flowsOpen },
    ] },
    { id: "act", items: [
      { id: "add", icon: Plus, label: isOld ? `Add a node — ${OLD_STUDIO}: read-only` : "Add a node", memberRef: coAdd, disabled: isOld, open: addOpen },
      { id: "tonight", icon: Moon, label: "Run tonight — every node, when the machine is free", memberRef: coTonight, fold: true,
        disabled: !makers || active || isOld, onSelect: () => { void startRun("all", "tonight").then((r) => { if (r) dockToast("Queued for tonight"); }); } },
      { id: "runall", primary: true, memberRef: coRunAll, disabled: !active && (!makers || isOld),
        icon: active ? Square : Play,
        label: active ? `Stop all${hintNow ? ` — ${hintNow}` : ""}` : isOld ? `Run all — ${OLD_STUDIO}: it never runs here`
          : `Run all — ${makers} node${makers === 1 ? "" : "s"}`,
        onSelect: active ? () => { void stopRun().then(() => dockToast("Stopped — nothing runs")); }
          : () => { void startRun("all").then((r) => { if (r) dockToast(`${makers} node${makers === 1 ? "" : "s"} queued, one after the other`, { action: { label: "Stop", onClick: () => { void stopRun(); } } }); }); } },
    ] },
    { id: "tools", fold: true, items: [
      { id: "undo", icon: Undo2, label: "Undo (Ctrl+Z)", disabled: isOld || !history.canUndo, onSelect: history.undo },
      { id: "redo", icon: Redo2, label: "Redo (Ctrl+Shift+Z)", disabled: isOld || !history.canRedo, onSelect: history.redo },
    ] },
    { id: "view", fold: true, items: [
      dockZoomItem({ ...canvasZoom, memberRef: coZoom }),
      { id: "quality", icon: quality === "quick" ? Zap : Gem, memberRef: coFlowQuality, disabled: isOld,
        label: `Quick | Best — the flow runs at ${QUALITY_WORD[quality]}`,
        open: () => ({ kind: "values", closeOnAnswer: true,
          values: QUALITIES.map((q) => ({ id: q, label: QUALITY_WORD[q], selected: q === quality })),
          onPick: (q) => { if (q !== quality) save(withFlowQuality(doc, q as Quality)); } }) },
      { id: "fullscreen", icon: chrome.hidden ? Minimize2 : Maximize2, memberRef: coFull,
        label: chrome.hidden ? "Leave full screen" : "Full screen", onSelect: () => (chrome.hidden ? chrome.show() : chrome.hide()) },
    ] },
  ];

  // ---- element mode: the one node selected (React Flow owns the selection, Esc and the pan)
  const picked = Object.entries(nodeUi).filter(([, u]) => u.selected).map(([nodeId]) => nodeId);
  const one = !task && picked.length === 1 && doc.nodes.some((n) => n.id === picked[0]) ? picked[0]! : null;
  const deselect = useCallback(() => setNodeUi((p) => (Object.values(p).some((u) => u.selected)
    ? Object.fromEntries(Object.entries(p).map(([nodeId, u]) => [nodeId, { ...u, selected: false }])) : p)), []);
  // where the bar is: the graph editors' one answer (useGraphDock) — the node revealed in the free
  // part first, then the bar flies; a pan keeps the pick and the bar follows it, home only while
  // the node is out of sight (one rule on every canvas: /flow, Workflows, People, Studio)
  const target = useGraphDock(canvasRef, { nodes: one ? [one] : [] }, { onClear: () => deselect(), armed });
  const [busyNode, setBusyNode] = useState<string | null>(null);
  const oneData = one ? (rfNodes.find((x) => x.id === one)?.data as MediaNodeData | undefined) : undefined;
  const elementItems: DockItem[] = [];
  if (one && oneData && !isOld) {
    const d = oneData;
    const member = "ui:studio.media-actions";
    const going = !!run && !ENDED.has(run.state) && ["waiting", "running"].includes(run.nodes[one]?.state ?? "");
    const ICON = { replace: Replace, duplicate: Copy, download: Download, delete: Trash2, run: Play, stop: Square } as const;
    // every element action sends the bar home; the primary waits until the server accepted the work
    const act: Record<string, () => void> = {
      replace: () => { deselect(); d.onReplace?.(); },
      duplicate: () => { deselect(); d.onDuplicate?.(); dockToast(`Duplicated ${d.title}`, { action: { label: "Undo", onClick: history.undo } }); },
      download: () => { deselect(); d.onDownload?.(); },
      delete: () => { deselect(); d.onRemove?.(); dockToast(`Deleted ${d.title}`, { action: { label: "Undo", onClick: history.undo } }); },
      stop: () => { deselect(); void stopRun().then(() => dockToast(`Stopped ${d.title}`)); },
      run: () => {
        setBusyNode(one);
        void startRun([one]).then((r) => {
          setBusyNode(null);
          deselect();
          if (r) dockToast(`${d.title} queued`, { action: { label: "Stop", onClick: () => { void stopRun(); } } });
        });
      },
    };
    for (const f of nodeFunctions(d, going)) {
      const primary = f.id === "run" || f.id === "stop";
      elementItems.push({ id: primary ? "el:run" : `el:${f.id}`, icon: ICON[f.id], label: f.label, disabled: f.disabled, member,
        primary, busy: f.id === "run" && busyNode === one, onSelect: act[f.id] });
    }
  }
  const dockRoot = useCallback((el: HTMLElement | null) => {
    const a = coDock(el);
    const b = one ? coActions(el) : undefined;
    return () => { if (typeof a === "function") a(); if (typeof b === "function") b(); };
  }, [coDock, coActions, one]);

  return (
    <div ref={rootRef} className="studio2" data-lib={libOpen ? "open" : "closed"}>
      <LibraryPanel kinds={kinds} quality={flowQuality(doc)} tab={libTab} setTab={setLibTab}
        medium={shelf} setMedium={setShelf} searchRef={searchRef}
        open={libOpen} onClose={() => setLibChoice(false)}
        // on a narrow pane the Library covers the canvas: what it adds is shown at once
        onAdd={(d) => { if (isOld) { setFlash(OLD_ADD); return; } add(d); if (!wide) setLibChoice(false); }} />
      <div ref={canvasRef} className={`studio2-canvas${task ? " has-task" : ""}`}
        onDragOver={(e) => { if (e.dataTransfer.types.includes(DRAG)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } }}
        onDrop={(e) => {
          const raw = e.dataTransfer.getData(DRAG);
          if (!raw) return;
          e.preventDefault();
          if (isOld) { setFlash(OLD_ADD); return; }
          add(JSON.parse(raw) as Drop, rf.screenToFlowPosition({ x: e.clientX, y: e.clientY }));
        }}>
        {loaded && (
          <FlowCanvas
            nodes={rfNodes} edges={rfEdges} nodeTypes={NODE_TYPES} edgeTypes={EDGE_TYPES}
            accent="var(--color-accent)"
            // zoom is a tool in the Dock (owner K2B): no zoom controls in the canvas corner
            controls={false}
            // a flow the old Studio made: read it — pan, zoom, look — never change it
            editable={!isOld}
            // a dot lights / takes a drop only if the one resolver would connect there
            isValidConnection={(c) => !!c.source && !!c.target
              && !!(resolve({ node: c.source, handle: c.sourceHandle ?? null, type: "source" }, { node: c.target, handle: c.targetHandle ?? null }) as { connect?: Link } | null)?.connect}
            onNodesChange={(changes: NodeChange[]) => {
              const next = applyNodeChanges(changes, rfNodes);
              setNodeUi((p) => ({ ...p, ...Object.fromEntries(next.map((n) => [n.id, {
                position: n.position, measured: n.measured, selected: n.selected,
                dragging: n.dragging, width: n.width, height: n.height }])) }));
            }}
            onEdgesChange={(changes) => {
              const gone = new Set(changes.filter((c) => c.type === "remove").map((c) => c.id));
              if (gone.size) save({ ...doc, wires: doc.wires.filter((w) => !gone.has(w.id)) });
            }}
            onConnect={(c: Connection) => settle(resolve({ node: c.source, handle: c.sourceHandle ?? null, type: "source" },
              { node: c.target, handle: c.targetHandle ?? null }))}
            // a drag let go where React Flow made nothing: ON a dot = that dot or refused with why; on a
            // node's BODY = its first free dot that takes it (§3c, N5, O1). Off any node: nothing.
            onConnectEnd={(event, state) => {
              const from = state.fromHandle;
              if (state.isValid || !from) return;
              const pt = "changedTouches" in event ? event.changedTouches[0] : event;
              const under = pt ? document.elementFromPoint(pt.clientX, pt.clientY) : null;
              const dot = under?.closest<HTMLElement>(".react-flow__handle");
              const to = dot?.dataset.nodeid
                ? { node: dot.dataset.nodeid, handle: dot.dataset.handleid ?? null }
                : state.toHandle ? { node: state.toHandle.nodeId, handle: state.toHandle.id ?? null }
                  : under?.closest<HTMLElement>(".react-flow__node")?.dataset.id ? { node: under.closest<HTMLElement>(".react-flow__node")!.dataset.id!, handle: null } : null;
              if (to) settle(resolve({ node: from.nodeId, handle: from.id ?? null, type: from.type }, to));
            }}
            // Delete / Backspace on selected nodes: as the Dock's Delete — removed, Undo in a toast
            onNodesDelete={(ns) => {
              // a removed node leaves no selection behind: its Undo brings it back at rest
              deselect();
              ns.forEach((n) => remove(n.id));
              const names = ns.map((n) => (n.data as MediaNodeData | undefined)?.title ?? "a node");
              dockToast(`Deleted ${names.length === 1 ? names[0] : `${names.length} nodes`}`, { action: { label: "Undo", onClick: history.undo } });
            }}
            // every node of a drag lands where it was let go (one save, so one undo step)
            onNodeDragStop={(_e, n, ns) => {
              const moved = new Map((ns?.length ? ns : [n]).map((x) => [x.id, x.position]));
              save({ ...doc, nodes: doc.nodes.map((x) => (moved.has(x.id) ? { ...x, x: moved.get(x.id)!.x, y: moved.get(x.id)!.y } : x)) });
            }}
            // a click on a node's body while a connection waits for its other end: its first free dot that takes it
            onNodeClick={(_e, n) => { linkTo({ node: n.id, handle: null }); }}
            onPaneClick={() => setTask(null)} onEdgeDoubleClick={() => {}} onNodeDoubleClick={() => {}}
          />
        )}
        {loaded && !isOld && !doc.nodes.length && (
          <StartCards kinds={kinds} quality={flowQuality(doc)} onBring={bring} onGoal={(k) => {
            const c = centre();
            fitPending.current = true;
            // a start card's nodes go through the one placement rule too: its Text beside its maker, never on it;
            // its maker stores Make's pick for the flow's quality, and follows the flow
            const model = firstReady(kinds, k.id, flowQuality(doc));
            const mk: StudioNode2 = { id: nid("mk"), kind: k.id, x: 0, y: 0, ...(model ? { model: model.id } : {}) };
            const mkSize = sizeOf(mk);
            Object.assign(mk, place(mk.id, { x: c.x + 200, y: c.y - 90 }, mkSize));
            const nodes: StudioNode2[] = [mk];
            const wires: StudioDoc2["wires"] = [];
            if (model?.inputs.some((i) => i.key === "text")) {
              const txt: StudioNode2 = { id: nid("txt"), kind: "text", x: 0, y: 0, text: "" };
              Object.assign(txt, place(txt.id, { x: c.x - 200, y: c.y + 60 }, sizeOf(txt), [{ x: mk.x, y: mk.y, ...mkSize }]));
              nodes.push(txt);
              wires.push({ id: wireId(txt.id, ITEM, mk.id, "text"), from: { node: txt.id, out: ITEM }, to: { node: mk.id, in: "text" } });
            }
            save({ ...doc, nodes, wires });
          }} />
        )}
        <Dock id="studio" label="Studio tools" containerRef={canvasRef} groups={groups} rootRef={dockRoot} canvasOverlay
          selection={target && one && elementItems.length
            ? { key: target.key, element: target.element, items: elementItems, onClear: () => deselect() } : null} />
      </div>
      <Dialog open={deleting} onOpenChange={setDeleting}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete flow “{current?.name ?? "Studio"}” (v{flow?.version ?? 1})?</DialogTitle>
            <DialogDescription>Its runs and takes go with it; made items stay in the Library.</DialogDescription>
          </DialogHeader>
          <DialogFooter ref={coFlowDelete as React.Ref<HTMLDivElement>} data-okuro-members="button">
            <Button type="button" variant="outline" onClick={() => setDeleting(false)}>Keep it</Button>
            <Button type="button" variant="destructive" onClick={() => { void removeFlow(); }}>Delete flow</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** PRODUCE · Studio (design v2). */
export function StudioPage() {
  return (
    <ReactFlowProvider>
      <StudioInner />
    </ReactFlowProvider>
  );
}
