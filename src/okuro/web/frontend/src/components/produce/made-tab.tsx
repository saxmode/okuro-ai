// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Made — one library for every kind (wireframe 5.6).
//   Made B (owner ruling 76d9ad75, report 092fe06a §5): the kind filter, the
//   search and "Write down a recording" sit on the TITLE BAR (made-facets;
//   the address holds `?kind=` and `?q=`); the grid is cut by DAY, each band
//   with how many results it holds and how many each model made
//   (lib/made-days); tiles at least 15rem with two-line names; the selection
//   line is quiet and one line high. A grid, and the chosen item's card: "fox clip · Film ·
//   6 s · made today in 1 min 52 s" with Make more like this (one button since 2026-10-18;
//   since 2026-11-03 it opens the Make dialog — more-dialog: same model + Recipe version,
//   a note, how many, each result its own prompt) ·
//   Animate longer (clips) · Use in chat. Actions rebuild the request from the
//   item's kept recipe; an item made before recipes were kept says so. Use in
//   chat starts a conversation with the item attached; `?item=<id>` opens an
//   item's card (chat's "Open in Made"). A recording or video dropped on Made
//   (or picked with "Write down a recording") is written down by Listen and
//   lands here as Text (p7). The chosen item opens in the Produce lightbox
//   (compare-lightbox) over the grid, not below it (owner, 2026-10-03).
//   The card shows
//   "Your words" next to "What the model got" when the Recipe translated
//   them (okuro-produce P2, owner decision 012c044f). One "Change" entry
//   (owner decision C): Change it / Edit this where the item offers them;
//   started, the card shows Before · After in place (change-entry).
//   Details exposes the full, copyable asset ID for an exact reference.
//   MADE RUNS (owner 2026-11-04): the grid shows RUNS — one click's results
//   each (a Make job of any count, "More of this", a several-model make, a
//   list run; GET /api/made/runs, media/made_runs) — newest first; a run of
//   several is one group, cut by model when it has several (named by the
//   model); runs of one result flow together as plain tiles (lib/made-runs).
//   Lazy: pages of runs come by a keyset cursor as the end of the grid
//   scrolls near (an IntersectionObserver sentinel, hooks/use-in-view); a
//   long run loads its own rest inside its group the same way; clip thumbs
//   load near the viewport (made-thumb). The lightbox walks the WHOLE view,
//   loaded or not (GET /api/made/sequence): ←/→ every result in display
//   order (run → model → item, "Item N of TOTAL"), ↑/↓ run to run. The
//   lightbox hosts its own Dock (element mode, owner 2026-11-27, Q4): what
//   the opened result does is that Dock's line — thumbs, Judge (the criteria
//   of its kind and the tags below the picture, open from result to result),
//   Change…, Make views, Animate longer, Use in Make, Use in chat, the
//   extensions' actions, Open in Make and Make more like this (primary); its
//   footer keeps the words, the note and the Details, no buttons; in Before ·
//   After the new result's cell is an element of that Dock (its thumbs).
//   A list run's or a several-model make's group still opens its own grid
//   ("Open group"): `?group=<run>` (sets/set-group.tsx, the grid by two sets)
//   and `?compare=<group>` (compare-group.tsx, the grid by model) — there
//   ←/→ walk that group.
//   The card says "Made with <name> · <why>": the name from the result's
//   `model` (the server's one reader), the why from its pick.
//   Model shelf M2: the card's Change entry also offers "Try other models"
//   (change-entry TryOtherModels); its yes opens the new compare group
//   (`?compare=<group>`), the item itself first. Model shelf M4: its format
//   row ("Re-make as <label>") shows Before · After under that label.
//   Made folders (made-folders): the tree on the left picks what the grid
//   shows (All · No folder · a folder · a run — by its neutral name, owner
//   2026-11-17; picked, its details sit above its results: run-details). A
//   run of several is headed by its name, never by a model. The grid's cells
//   behave as files (made-cell): click selects, Ctrl/Cmd+click adds or
//   removes, Shift+click selects a range, double-click or Enter opens, Esc
//   clears; a run's "Select all" takes every result of it, loaded or not; the
//   selection drags onto a folder or an extension action (an isolation's
//   "move"); the selection bar opens one, files them, or runs an action.
//   The folder list's width is the owner's (2026-11-04): drag its edge or key
//   it (components/ui/resize-handle), double-click resets; kept per viewer
//   across reloads (lib/made-layout).
//   THE VIEW (owner 2026-11-04), set beside the selection line and kept until
//   changed (lib/made-view): "Group" — NONE (the default, owner 2026-11-05:
//   "one continuous stream of images, no separation if no grouping is
//   activated": one grid, newest first, no day bands, no run boxes; GET
//   /api/made pages, the lightbox walks it flat, /api/made/sequence?flat) ·
//   BY RUN (day bands, one click's results as a group — the 2026-11-04 view)
//   · BY FOLDER (one part per folder, each its own continuous stream, loaded
//   as it scrolls near; "No folder" last); "Names" shows or hides the names
//   under the tiles; "Tile size" is a slider — small squares by default. A
//   folder that only holds folders shows all of their results (folder
//   "tree:<id>", media/made_folders.DEEP).
//   PLAYLISTS (made-playlists, made-playlist-player; server-side, per scope):
//   the selection bar's "Add to playlist" puts the clips among the selected
//   results in a playlist; "Playlists", beside the view menu, opens the dialog
//   that makes, orders and plays them — full screen, endlessly.
//   INSIDE AN ISOLATION (owner 2026-11-18: a superset of normal okuro): the
//   grid also shows normal okuro's results, each tile marked "From normal"
//   (`read_only`, server media/made_scope); their card has no note, judge or
//   "Try other models", Delete leaves them. "Hide from normal" beside
//   Playlists (only inside an isolation; per viewer, lib/made-view; off =
//   both) asks every listing for the scope's own results (`own`).
// index: MadeTab | useFlatStream | ViewMenu | folderSections | FolderSections | FolderSection
//   | useMadeNav
//   | RunGroup | MadeTile | FromNormalMark | SelectionBar | MadeRecord | useListenDrop | ItemCard | MadeWith
//   | TheWords
// AGENT_HEADER_END -->
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { TheCamera } from "./camera/made-camera";
import { GenerationComments } from "./generation-comments";
import { useNavigate, useSearchParams } from "react-router";
import {
  keepPreviousData, useInfiniteQuery, useQuery, useQueryClient,
} from "@tanstack/react-query";
import {
  Clapperboard, FolderInput, GitCompareArrows, ImagePlus, LayoutGrid, Layers, ListChecks, ListVideo, MessageSquare,
  PenLine, Plug, Rotate3d, Scale, SlidersHorizontal, Sparkles, SquarePen, Trash2, Undo2, X,
} from "lucide-react";
import type { DockGroup, DockItem } from "@/components/ui/dock";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import {
  DEEP_FOLDER, madeApi, madeFoldersApi, makeApi, RUN_SCOPE, type MadeAt, type MadeFolder, type MadeFolders,
  type MadeItem, type MadeRun, type MadeViewArgs,
} from "@/lib/make-api";
import { cn } from "@/lib/utils";
import { detailLine } from "@/lib/make-words";
import { scopeNow } from "@/lib/isolation-scope";
import { trackMakeJob } from "./make-watch";
import { AttachButton, uploadInput, useDropFile } from "./make-input";
import { madeToInput } from "@/lib/made-input";
import { MadeThumb } from "./made-thumb";
import { NoteBox, thumbItems, useThumbs } from "./better";
import { JudgeSheet, useJudgeToggle } from "./judge-sheet";
import { BeforeAfterCells, ChangeEntry, WAY_LABEL, useChangeOffered, type StartedChange } from "./change-entry";
import { MakeViews } from "./make-views";
import { MoreDialog } from "./more-dialog";
import { CompareLightbox, LightboxCell, type LightboxPager } from "./compare-lightbox";
import { madeWithLine } from "@/lib/model-chips";
import { GroupWords, SetGroup } from "./sets/set-group";
import { CompareGroup } from "./compare-group";
import { ItemActionDialog, useExtensionsUi, type ActionTarget } from "./extensions";
import { MadeFolderTree, type MadeView } from "./made-folders";
import { RunDetails } from "./run-details";
import { MadeDragGhost, pressToDrag } from "./made-drag";
import { AddToPlaylist, PlaylistsDialog } from "./made-playlists";
import { PlaylistPlayer } from "./made-playlist-player";
import type { Playlist } from "@/lib/made-playlist";
import { cellProps, SELECTED, type GridCell } from "./made-cell";
import { DockLine, ProduceDock, useDockElement, useDockPick } from "./produce-dock";
import type { ExtItemAction } from "@/lib/extensions-api";
import { dayBands } from "@/lib/made-days";
import { cellKey, mergeItems, modelParts, runBlocks, runLabel } from "@/lib/made-runs";
import { LoadMore } from "@/components/ui/load-more";
import { ResizeHandle } from "@/components/ui/resize-handle";
import { loadTreeWidth, rootPx, saveTreeWidth, TREE_WIDTH, treeColumn } from "@/lib/made-layout";
import {
  folderMetas, folderTitle, folderLevels, folderOrder, GROUPINGS, TILE_SIZE, tilePx, useMadeViewPrefs,
  type FolderSort, type GroupBy, type MadeViewPrefs,
} from "@/lib/made-view";
import { useInView } from "@/hooks/use-in-view";
import { useMadeFacets } from "./made-facets";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/** Runs per page of the grid; the next page comes as its end scrolls near. */
const RUNS_PAGE = 24;
/** Results per page of the continuous stream. */
const FLAT_PAGE = 60;
/** A tile's run in the continuous stream: none (cellKey needs one). */
const FLAT = "flat";
/** How far below the screen the next page (or a run's rest) starts loading. */
const AHEAD = "800px";
/** Tiles at least the viewer's tile size (--made-tile, lib/made-view), never
 *  wider than the grid. */
const TILES = "grid grid-cols-[repeat(auto-fill,minmax(min(var(--made-tile,10rem),100%),1fr))] items-start gap-2";

/** The card that is open: a result, in the run it was opened from (none =
 *  any), and the view it walks (a folder's part when grouped by folder). */
type Open = { run: string | null; id: string; args?: MadeViewArgs; flat?: boolean };

/** What a tile needs from the page: open it, select it, how it looks. */
type TileOf = (run: string, it: MadeItem, viewArgs?: MadeViewArgs) => React.ReactNode;

export function MadeTab({ onOpenMake }: { onOpenMake: () => void }) {
  // CO-PRESENCE: the results (a click selects one, a double-click opens it) are a step of okuro's guide.
  const { ref: coResultsRef } = useCopresenceTarget("ui:produce.made-results", "What was made");
  // Made's Dock (element mode): the bar, and an item's functions while it is at one
  const { ref: coDockRef } = useCopresenceTarget("ui:produce.made-dock", "Made tools");
  const { ref: coActionsRef } = useCopresenceTarget("ui:produce.made-actions", "An item's functions in Made");
  const surface = { id: "made", label: "Made tools", rootRef: coDockRef, actionsRef: coActionsRef } as const;
  const { ref: coPlaylistsOpenRef } = useCopresenceTarget("ui:produce.made-playlists-open", "Playlists");
  const { ref: coHideNormalRef } = useCopresenceTarget("ui:produce.made-hide-normal", "Hide from normal");
  // the kind and the words come from the title bar, through the address
  const [{ kind: filter, q }] = useMadeFacets();
  // `?item=<id>` opens that item's card — chat's "Open in Made" (p5, C6).
  const [search, setSearch] = useSearchParams();
  const [open, setOpen] = useState<Open | null>(() => {
    const id = search.get("item");
    return id ? { run: null, id } : null;
  });
  // the results of each run loaded beyond its page (RunGroup tells)
  const [more, setMore] = useState<Record<string, MadeItem[]>>({});
  // another kind or other words: back to the top, no card open
  const facetKey = `${filter}\n${q}`;
  const [seenFacets, setSeenFacets] = useState(facetKey);
  if (seenFacets !== facetKey) {
    setSeenFacets(facetKey);
    setOpen(null);
    setMore({});
  }
  // the results a card opened from a group walks with ←/→
  const [cardSet, setCardSet] = useState<string[]>([]);
  // `?group=<run>` opens a Prompt Set run's group (P5), from a run or a run line
  const groupId = search.get("group");
  const openGroup = (run: string) =>
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.set("group", run);
      next.delete("item");
      return next;
    });
  const closeGroup = () =>
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.delete("group");
      next.delete("compare");
      return next;
    });
  // `?compare=<group>` opens a several-model make's group (model chips)
  const compareId = search.get("compare");
  const openCompare = (group: string) =>
    setSearch((prev) => {
      const next = new URLSearchParams(prev);
      next.set("compare", group);
      next.delete("item");
      return next;
    });
  // a card's "Try other models" started (model shelf M2): its new group, the card closed
  const openTried = (group: string) => {
    setOpen(null);
    openCompare(group);
  };

  // what the grid shows — the folder tree's pick (made-folders); a pick
  // whose folder or run is gone (deleted, moved into an isolation) reads as All
  const [picked, setPicked] = useState<MadeView>({ kind: "all" });
  // the viewer's view settings (lib/made-view): kept until changed
  const [prefs, setPrefs] = useMadeViewPrefs();
  // inside an isolation Made also shows normal okuro's results, read-only
  // (media/made_scope); the viewer may hide them — a chip, off by default
  const scopeName = useExtensionsUi().data?.scope;
  const isolated = !!scopeName && scopeName !== "none";
  const hideNormal = isolated && prefs.hideNormal;
  const foldersQ = useQuery({ queryKey: ["made", "folders", hideNormal], queryFn: () => madeFoldersApi.tree(hideNormal) });
  const view: MadeView = useMemo(() => {
    const tree = foldersQ.data;
    if (picked.kind === "folder" && tree?.folders && !tree.folders.some((f) => f.id === picked.id)) {
      return { kind: "all" };
    }
    if (picked.kind === "run" && tree?.runs && !tree.runs.some((r) => r.key === picked.key)) {
      return { kind: "all" };
    }
    return picked;
  }, [picked, foldersQ.data]);
  // a picked folder that holds no result of its own but folders: all of theirs
  const tree = foldersQ.data;
  const pickedFolder = view.kind === "folder" ? tree?.folders.find((f) => f.id === view.id) : undefined;
  const hasKids = view.kind === "folder" && !!tree?.folders.some((f) => f.parent_id === view.id);
  const deep = !!pickedFolder && pickedFolder.count === 0 && hasKids;
  const args: MadeViewArgs = useMemo(() => ({
    filter, q: q.trim() || undefined,
    ...(view.kind === "none" ? { folder: "none" }
      : view.kind === "folder" ? { folder: deep ? `${DEEP_FOLDER}${view.id}` : view.id }
      : view.kind === "run" ? { folder: `${RUN_SCOPE}${view.key}` } : {}),
    ...(hideNormal ? { own: 1 as const } : {}),
  }), [filter, q, view, deep, hideNormal]);
  const px = tilePx(prefs.size, rootPx());
  // grouped by folder: All, or a folder that holds folders, in parts
  const sections = useMemo(() => prefs.groupBy === "folder" && tree
    ? folderSections(tree, view, args, prefs) : null, [prefs, tree, view, args]);
  // by run: the 2026-11-04 grid; anything else is ONE continuous stream
  const byRun = prefs.groupBy === "run";
  const flat = !sections && !byRun;
  const runsQ = useInfiniteQuery({
    queryKey: ["made", "runs", args],
    queryFn: ({ pageParam }) => madeApi.runs({ ...args, cursor: pageParam, limit: RUNS_PAGE }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next ?? undefined,
    enabled: byRun && !sections,
  });
  const stream = useFlatStream(args, flat);
  // the results each folder's part loaded (grouped by folder), for the selection
  const [sectionItems, setSectionItems] = useState<Record<string, MadeItem[]>>({});
  const onSectionItems = useCallback((key: string, got: MadeItem[]) =>
    setSectionItems((prev) => (prev[key] === got ? prev : { ...prev, [key]: got })), []);
  const pages = runsQ.data?.pages;
  // every run once, in the server's order (a page refetched meanwhile never doubles one)
  const runs = useMemo(() => {
    const seen = new Set<string>();
    return (pages ?? []).flatMap((p) => p.runs ?? []).filter((r) => !seen.has(r.key) && !!seen.add(r.key));
  }, [pages]);
  const head = pages?.[0];
  const listen = useListenDrop(onOpenMake);
  const loadedOf = useCallback((r: MadeRun, part = "") =>
    mergeItems(r.items, more[`${part}|${r.key}`] ?? []), [more]);
  // every tile on the page in display order: what a Shift+click range reads
  const tiles = useMemo(() => {
    if (sections) return sections.flatMap((p) => (sectionItems[p.key] ?? []).map((it) => ({ run: FLAT, item: it })));
    if (flat) return stream.items.map((it) => ({ run: FLAT, item: it }));
    return runs.flatMap((r) => loadedOf(r).map((it) => ({ run: r.key, item: it })));
  }, [runs, loadedOf, sections, sectionItems, flat, stream.items]);
  const onRunItems = useCallback((key: string, items: MadeItem[]) =>
    setMore((prev) => (prev[key] === items ? prev : { ...prev, [key]: items })), []);

  // The next page of runs as the end of the grid scrolls near (and a button
  // for the same, for a keyboard or a browser without the observer). The
  // runs shown stay mounted while it loads (owner rule 2026-11-04: loading
  // more never jumps to the top) — components/ui/load-more.
  const { hasNextPage, isFetchingNextPage, isFetchNextPageError, fetchNextPage } = runsQ;
  const nextPage = useCallback(() => void fetchNextPage(), [fetchNextPage]);

  // Selection, as files in a file manager (made-cell): a click selects a
  // tile, Ctrl/Cmd+click adds or removes it, Shift+click selects the range
  // from the last pick (Ctrl/Cmd+Shift adds the range); double-click or
  // Enter opens; Esc or a click on the grid's background clears. A run's
  // "Select all" takes every result of it, loaded or not.
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [anchor, setAnchor] = useState<string | null>(null);
  const clearSelection = () => {
    setSelected(new Set());
    setAnchor(null);
  };
  useEffect(() => {
    if (!selected.size) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !(e.target as HTMLElement)?.closest?.("[role='dialog']")) clearSelection();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [selected.size]);
  const pickView = (v: MadeView) => {
    setPicked(v);
    setOpen(null);
    setMore({});
    setSectionItems({});
    clearSelection();
  };
  const pick = (run: string, id: string, ev: React.MouseEvent) => {
    const key = cellKey(run, id);
    const add = ev.ctrlKey || ev.metaKey;
    const keys = tiles.map((t) => cellKey(t.run, t.item.id));
    const a = anchor ? keys.indexOf(anchor) : -1;
    if (ev.shiftKey && a !== -1) {
      const b = keys.indexOf(key);
      const [lo, hi] = a < b ? [a, b] : [b, a];
      const range = tiles.slice(lo, hi + 1).map((t) => t.item.id);
      setSelected((prev) => new Set([...(add ? prev : []), ...range]));
      return;
    }
    if (add) {
      setSelected((prev) => {
        const next = new Set(prev);
        if (next.has(id)) next.delete(id);
        else next.add(id);
        return next;
      });
    } else {
      setSelected(new Set([id]));
    }
    setAnchor(key);
  };
  // the model of every result the page knows (a drop on an isolation's action names it)
  const models = useRef(new Map<string, string | null>());
  for (const t of tiles) models.current.set(t.item.id, t.item.model?.id ?? null);
  // the results the page knows that are normal okuro's (read-only here): Delete leaves them
  const readOnly = useRef(new Set<string>());
  for (const t of tiles) if (t.item.read_only) readOnly.current.add(t.item.id);
  const targetOf = (id: string): ActionTarget => ({ id, model: models.current.get(id) ?? null });
  const selectRun = async (r: MadeRun, viewArgs: MadeViewArgs = args) => {
    try {
      const { ids, models: of } = await madeApi.runIds(r.key, viewArgs);
      for (const id of ids) if (!models.current.has(id)) models.current.set(id, of[id] ?? null);
      setSelected(new Set(ids));
      setAnchor(null);
    } catch (e) {
      toastError("Could not select this run", e);
    }
  };
  // a drag carries the whole selection when the tile is part of it, else the
  // tile — on pointer events (made-drag), so it moves in every engine
  const cellOf = (run: string, id: string): GridCell => ({
    selected: selected.has(id),
    onPick: (ev) => pick(run, id, ev),
    onPress: (ev) => pressToDrag(ev, () => {
      const ids = selected.has(id) ? [...selected] : [id];
      return { what: { items: ids.map(targetOf) },
        label: ids.length === 1 ? "1 result" : `${ids.length} results` };
    }),
  });
  // the one tile the selection is, if it is exactly one — the bar's Open
  const single = selected.size === 1 ? tiles.find((t) => selected.has(t.item.id)) : undefined;
  const tile: TileOf = (run, it, viewArgs) => (
    <MadeTile key={cellKey(run, it.id)} it={it} names={prefs.names} px={px}
      onOpen={() => setOpen(run === FLAT ? { run: null, id: it.id, args: viewArgs, flat: true }
        : { run, id: it.id, args: viewArgs })}
      cell={cellOf(run, it.id)} />
  );
  // the continuous stream: one grid, no separation
  const streamGrid = (items: readonly MadeItem[], viewArgs: MadeViewArgs) => (
    <div className={TILES} onClick={(ev) => { if (ev.target === ev.currentTarget) clearSelection(); }}>
      {items.map((it) => tile(FLAT, it, viewArgs))}
    </div>
  );
  // runs as the grid lays them out (plain, in a day band or in a folder's
  // part): one-result runs flow together, a run of several is a group
  const blocks = (rs: readonly MadeRun[], viewArgs: MadeViewArgs, part = "") =>
    runBlocks(rs).map((block) => block.kind === "tiles" ? (
      <div key={`tiles-${block.runs[0]!.key}`} className={TILES}
        onClick={(ev) => { if (ev.target === ev.currentTarget) clearSelection(); }}>
        {block.runs.map((r) => r.items[0] ? tile(r.key, r.items[0], viewArgs) : null)}
      </div>
    ) : (
      <RunGroup key={block.run.key} run={block.run} args={viewArgs} onItems={onRunItems}
        moreKey={`${part}|${block.run.key}`} tile={(run, it) => tile(run, it, viewArgs)}
        onBackground={clearSelection}
        onSelectAll={() => void selectRun(block.run, viewArgs)}
        onOpenGroup={block.run.kind === "list" ? () => openGroup(block.run.ref)
          : block.run.kind === "compare" ? () => openCompare(block.run.ref) : undefined} />
    ));
  const nav = useMadeNav(groupId || compareId ? null : open, open?.args ?? args,
    (o) => setOpen({ ...o, args: open?.args, flat: open?.flat }));
  const [treeOpen, setTreeOpen] = useState(false);
  // playlists: the dialog that makes and orders them, and the one being played full screen
  const [playlistsOpen, setPlaylistsOpen] = useState(false);
  const [playing, setPlaying] = useState<{ playlist: Playlist; start: number } | null>(null);
  // the folder list's width (owner 2026-11-04): dragged or keyed on its edge,
  // kept per viewer across reloads (lib/made-layout)
  const [treeWidth, setTreeWidth] = useState(loadTreeWidth);
  useEffect(() => saveTreeWidth(treeWidth), [treeWidth]);

  if (groupId) {
    return (
      <ProduceDock {...surface} className="page-shell space-y-6">
        <SetGroup key={groupId} runId={groupId} onClose={closeGroup} onOpenGroup={openGroup}
          onOpenItem={(id, around) => {
            setCardSet(around);
            setOpen({ run: null, id });
          }} />
        {open && (
          <ItemCard id={open.id} onClose={() => setOpen(null)} onOpenMake={onOpenMake}
            set={cardSet.includes(open.id) ? cardSet : [open.id]} onPick={(id) => setOpen({ run: null, id })}
            onOpenCompare={openTried} />
        )}
      </ProduceDock>
    );
  }

  if (compareId) {
    return (
      <ProduceDock {...surface} className="page-shell space-y-6">
        <CompareGroup key={compareId} group={compareId} onClose={closeGroup}
          onOpenItem={(id, around) => {
            setCardSet(around);
            setOpen({ run: null, id });
          }} />
        {open && (
          <ItemCard id={open.id} onClose={() => setOpen(null)} onOpenMake={onOpenMake}
            set={cardSet.includes(open.id) ? cardSet : [open.id]} onPick={(id) => setOpen({ run: null, id })}
            onOpenCompare={openTried} />
        )}
      </ProduceDock>
    );
  }

  return (
    <ProduceDock {...surface} className="page-shell space-y-6" {...listen.drop.handlers}
      style={{ "--made-tile": `${prefs.size}rem` } as React.CSSProperties}>
      {/* the kind, the search and "Write down a recording" are on the title bar */}
      <div className="md:hidden">
        <Button variant="outline" size="sm" aria-expanded={treeOpen}
          onClick={() => setTreeOpen((o) => !o)}>
          Folders
        </Button>
      </div>

      {/* the folder list's width is a custom property (lib/made-layout
          treeColumn: the owner's width, capped so the grid keeps a tile) */}
      <div className="gap-4 md:grid md:grid-cols-[var(--made-tree)_minmax(0,1fr)]"
        style={{ "--made-tree": treeColumn(treeWidth) } as React.CSSProperties}>
        <aside className={cn("relative mb-4 md:mb-0 md:block", !treeOpen && "hidden")}>
          <div data-made-tree-scroll
            className="md:sticky md:top-[var(--sh-leaf-top,0px)] md:max-h-[var(--sh-leaf-height,100dvh)] md:overflow-y-auto md:pb-[var(--sh-leaf-foot,0px)]">
            <MadeFolderTree data={foldersQ.data} view={view} onView={pickView}
              sort={prefs.folderSort} onSort={(folderSort) => setPrefs({ folderSort })} />
          </div>
          {/* its edge, in the middle of the gap (gap-4: 1rem) — not on a phone */}
          <ResizeHandle value={treeWidth} min={TREE_WIDTH.min} max={TREE_WIDTH.max}
            step={TREE_WIDTH.step} unitPx={rootPx()} unit="rem"
            onChange={setTreeWidth} onReset={() => setTreeWidth(TREE_WIDTH.initial)}
            label="Resize the folder list" className="absolute inset-y-0 -right-3 hidden md:flex" />
        </aside>
        <div ref={coResultsRef} className="min-w-0 space-y-4">
          {/* always there, one line high: selecting must not move the grid —
              a grid that jumps under the first click of a double-click never
              gets the double-click (measured headless 2026-10-30) */}
          <div className="flex min-h-6 items-center gap-2">
            <div className="min-w-0 flex-1">
              <SelectionBar ids={[...selected]} targets={[...selected].map(targetOf)}
                readOnly={[...selected].filter((id) => readOnly.current.has(id))}
                folders={foldersQ.data?.folders ?? []} sort={prefs.folderSort} onClear={clearSelection}
                onDeleted={() => { clearSelection(); setMore({}); setSectionItems({}); }}
                onOpen={single ? () => setOpen(single.run === FLAT
                  ? { run: null, id: single.item.id, args, flat: true }
                  : { run: single.run, id: single.item.id }) : undefined} />
            </div>
            {isolated && (
              <Button ref={coHideNormalRef} variant={hideNormal ? "secondary" : "ghost"} size="xs"
                aria-pressed={hideNormal} title="Show only what was made here, not what comes from normal okuro"
                onClick={() => setPrefs({ hideNormal: !prefs.hideNormal })}>
                Hide from normal
              </Button>
            )}
            <Button ref={coPlaylistsOpenRef} variant="ghost" size="xs" onClick={() => setPlaylistsOpen(true)}>
              <ListVideo aria-hidden="true" />
              Playlists
            </Button>
            <ViewMenu prefs={prefs} onChange={setPrefs} />
          </div>
          {/* a picked run: its name, its models and its prompts to reuse */}
          {view.kind === "run" && <RunDetails key={view.key} runKey={view.key} />}
          {sections ? (
            <FolderSections parts={sections} grid={streamGrid} onItems={onSectionItems} />
          ) : flat ? (
            stream.q.isLoading ? (
              <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
            ) : stream.q.isError && !stream.items.length ? (
              <p className="text-sm text-warning" role="alert">Could not read Made — {stream.q.error.message}</p>
            ) : stream.items.length === 0 ? (
              <EmptyState
                title={q ? "Nothing matches" : view.kind === "folder" ? "This folder is empty"
                  : view.kind === "all" ? "Nothing here yet" : "Nothing here"}
                description={q ? "Try other words."
                  : view.kind === "folder" ? "Drag results onto it in the list of folders."
                  : "What you make appears here."}
              />
            ) : (
              <>
                {streamGrid(stream.items, args)}
                <LoadMore hasMore={stream.more} loading={stream.q.isFetchingNextPage} onMore={stream.next}
                  count={stream.items.length} rootMargin={AHEAD}
                  error={stream.q.isFetchNextPageError ? `Could not load more — ${stream.q.error?.message ?? ""}` : null}
                  label={`Show more · ${stream.items.length} of ${stream.total}`} />
              </>
            )
          ) : runsQ.isLoading ? (
            <div className="h-40 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
          ) : runsQ.isError && !runs.length ? (
            <p className="text-sm text-warning" role="alert">Could not read Made — {runsQ.error.message}</p>
          ) : runs.length === 0 ? (
            <EmptyState
              title={q ? "Nothing matches" : view.kind === "folder" ? "This folder is empty"
                : view.kind === "all" ? "Nothing here yet" : "Nothing here"}
              description={q ? "Try other words."
                : view.kind === "folder" ? "Drag results onto it in the list of folders."
                : "What you make appears here."}
            />
          ) : (
            <>
              {/* the grid cut by day, newest first: each band says how many
                  results it holds and how many each model made. Inside a
                  band, runs of one result flow together as tiles; a run of
                  several is its own group. Tiles are sized by the room beside
                  the tree; a click on a grid's background clears the selection */}
              {dayBands(runs).map((band, i) => (
                <section key={`${band.day}-${i}`} className="space-y-2" aria-label={band.label}>
                  <h2 className="flex flex-wrap items-baseline gap-x-3 gap-y-1 border-b border-border-subtle pb-1">
                    <span className="text-sm text-fg">{band.label}</span>
                    <span className="text-xs text-fg-muted">
                      {band.count} {band.count === 1 ? "result" : "results"}
                      {band.models.slice(0, 3).map((m) => ` · ${m.name} ${m.n}`).join("")}
                      {band.models.length > 3 ? ` · ${band.models.length - 3} more models` : ""}
                    </span>
                  </h2>
                  {blocks(band.runs, args)}
                </section>
              ))}
              <LoadMore hasMore={!!hasNextPage} loading={isFetchingNextPage} onMore={nextPage}
                count={runs.length} rootMargin={AHEAD}
                error={isFetchNextPageError ? `Could not load more — ${runsQ.error?.message ?? ""}` : null}
                label={`Show more${head ? ` · ${runs.length} of ${head.runs_total} runs` : ""}`} />
            </>
          )}
        </div>
      </div>

      {/* the label that follows the pointer while results are dragged */}
      <MadeDragGhost />

      {/* playlists: made and ordered in the dialog, played full screen over everything */}
      {playlistsOpen && (
        <PlaylistsDialog open onClose={() => setPlaylistsOpen(false)}
          onPlay={(playlist, start = 0) => { setPlaylistsOpen(false); setPlaying({ playlist, start }); }} />
      )}
      {playing && (
        <PlaylistPlayer name={playing.playlist.name} items={playing.playlist.items} start={playing.start}
          onClose={() => setPlaying(null)} />
      )}

      {/* Over the grid, in the lightbox every Produce detail uses: ←/→ walk
          every result of this view, ↑/↓ jump run to run (GET /api/made/sequence). */}
      {open && (
        <ItemCard id={open.id} onClose={() => setOpen(null)} onOpenMake={onOpenMake}
          nav={nav} onOpenCompare={openTried} />
      )}
    </ProduceDock>
  );
}

/** The view as ONE continuous stream, newest first (GET /api/made, a page of
 *  results after the ones loaded), loaded as its end scrolls near. */
function useFlatStream(args: MadeViewArgs, enabled: boolean) {
  const q = useInfiniteQuery({
    queryKey: ["made", "stream", args],
    queryFn: ({ pageParam }) => madeApi.list({ ...args, limit: FLAT_PAGE, offset: pageParam }),
    initialPageParam: 0,
    getNextPageParam: (last, all) => {
      const loaded = all.reduce((n, p) => n + (p.items?.length ?? 0), 0);
      return (last.items?.length ?? 0) > 0 && loaded < (last.total ?? 0) ? loaded : undefined;
    },
    enabled,
  });
  const pages = q.data?.pages;
  // every result once (a page refetched meanwhile never doubles one)
  const items = useMemo(() => {
    const seen = new Set<string>();
    return (pages ?? []).flatMap((p) => p.items ?? []).filter((it) => !seen.has(it.id) && !!seen.add(it.id));
  }, [pages]);
  const { fetchNextPage } = q;
  const next = useCallback(() => void fetchNextPage(), [fetchNextPage]);
  return { q, items, next, more: !!q.hasNextPage, total: pages?.[0]?.total ?? items.length };
}

/** The view settings, beside the selection line (owner 2026-11-04): kept
 *  until changed (lib/made-view). The menu stays open while they change. */
function ViewMenu({ prefs, onChange }: {
  prefs: MadeViewPrefs;
  onChange: (change: Partial<MadeViewPrefs>) => void;
}) {
  const keep = (e: Event) => e.preventDefault();
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="xs" title="How the grid looks">
          <SlidersHorizontal aria-hidden="true" />
          View
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Group</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={prefs.groupBy}
          onValueChange={(v) => onChange({ groupBy: v as GroupBy })}>
          {GROUPINGS.map((g) => (
            <DropdownMenuRadioItem key={g.id} value={g.id} onSelect={keep}>{g.label}</DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuCheckboxItem checked={prefs.names} onSelect={keep}
          onCheckedChange={(v) => onChange({ names: v === true })}>
          Names under the tiles
        </DropdownMenuCheckboxItem>
        <DropdownMenuSeparator />
        {/* a slider inside a menu: its arrow keys move the slider, not the menu */}
        <div className="space-y-1 px-2 py-1.5" onKeyDown={(e) => e.stopPropagation()}>
          <label htmlFor="made-tile-size" className="flex justify-between text-xs text-fg-muted">
            <span>Tile size</span>
            <span className="tabular-nums">{Math.round(prefs.size * rootPx())} px</span>
          </label>
          <input id="made-tile-size" type="range" min={TILE_SIZE.min} max={TILE_SIZE.max}
            step={TILE_SIZE.step} value={prefs.size} className="w-full accent-accent"
            onChange={(e) => onChange({ size: Number(e.target.value) })} />
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** One folder's part of the grid, grouped by folder. */
interface FolderPart {
  key: string;
  title: string;
  when: string | null;
  /** the folders above it, by their titles ("" at the top) */
  path: string;
  count: number;
  args: MadeViewArgs;
}

/** The parts "Group by folder" cuts the view into: on All every folder that
 *  holds results, in the list's order, then "No folder"; on a folder that
 *  holds folders, it (when it holds results itself) and every folder below
 *  it. Any other view is not cut (null). */
function folderSections(tree: MadeFolders, view: MadeView, args: MadeViewArgs,
  prefs: MadeViewPrefs): FolderPart[] | null {
  const levels = folderLevels(tree.folders, prefs.folderSort);
  const byId = new Map(tree.folders.map((f) => [f.id, f] as const));
  const pathOf = (f: MadeFolder) => {
    const names: string[] = [];
    const seen = new Set<string>([f.id]);
    let up = f.parent_id ? byId.get(f.parent_id) : undefined;
    while (up && !seen.has(up.id)) {
      seen.add(up.id);
      names.unshift(folderTitle(up).title);
      up = up.parent_id ? byId.get(up.parent_id) : undefined;
    }
    return names.join(" › ");
  };
  const part = (f: MadeFolder): FolderPart => {
    const t = folderTitle(f);
    return { key: f.id, title: t.title, when: t.day ? `${t.day} ${t.time}` : null, path: pathOf(f),
      count: f.count, args: { ...args, folder: f.id } };
  };
  const holding = (from: string | null) =>
    folderOrder(levels, from).filter(({ f }) => f.count > 0).map(({ f }) => part(f));
  if (view.kind === "all") {
    const out = holding(null);
    if (tree.none > 0) {
      out.push({ key: "none", title: "No folder", when: null, path: "", count: tree.none,
        args: { ...args, folder: "none" } });
    }
    return out;
  }
  if (view.kind === "folder" && tree.folders.some((f) => f.parent_id === view.id)) {
    const self = byId.get(view.id);
    return [...(self && self.count > 0 ? [part(self)] : []), ...holding(view.id)];
  }
  return null;
}

type Grid = (items: readonly MadeItem[], viewArgs: MadeViewArgs) => React.ReactNode;

function FolderSections({ parts, grid, onItems }: {
  parts: FolderPart[];
  grid: Grid;
  onItems: (key: string, items: MadeItem[]) => void;
}) {
  if (!parts.length) {
    return <EmptyState title="No folder holds results yet" description="Drag results onto a folder in the list." />;
  }
  return (
    <div className="space-y-6">
      {parts.map((p) => <FolderSection key={p.key} part={p} grid={grid} onItems={onItems} />)}
    </div>
  );
}

/** One folder's part: its name, how many results, and its results as one
 *  continuous stream — asked for only as the part scrolls near, page after
 *  page. A part with nothing of this view in it (a kind, words) is left out. */
function FolderSection({ part, grid, onItems }: {
  part: FolderPart;
  grid: Grid;
  onItems: (key: string, items: MadeItem[]) => void;
}) {
  const [ref, near] = useInView<HTMLElement>({ once: true, rootMargin: AHEAD });
  const stream = useFlatStream(part.args, near);
  const { q, items } = stream;
  useEffect(() => onItems(part.key, items), [part.key, items, onItems]);
  if (q.isSuccess && items.length === 0) return null;
  const count = q.data ? stream.total : part.count;
  return (
    <section ref={ref} className="space-y-2" aria-label={`Folder: ${part.path ? `${part.path} › ` : ""}${part.title}`}>
      {/* one line: a long path truncates, the count stays */}
      <h2 className="flex items-baseline gap-3 border-b border-border-subtle pb-1"
        title={`${part.path ? `${part.path} › ` : ""}${part.title}${part.when ? ` · ${part.when}` : ""}`}>
        <span className="min-w-0 truncate text-sm text-fg">
          {part.path && <span className="text-fg-muted">{part.path} › </span>}
          {part.title}
        </span>
        <span className="shrink-0 text-xs tabular-nums text-fg-muted">
          {[part.when, `${count} ${count === 1 ? "result" : "results"}`].filter(Boolean).join(" · ")}
        </span>
      </h2>
      {!near || q.isLoading ? (
        <div className="h-24 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />
      ) : q.isError && !items.length ? (
        <p className="text-sm text-warning" role="alert">Could not read this folder — {q.error.message}</p>
      ) : (
        <>
          {grid(items, part.args)}
          <LoadMore hasMore={stream.more} loading={q.isFetchingNextPage} onMore={stream.next}
            count={items.length} rootMargin={AHEAD} variant="ghost" size="xs"
            error={q.isFetchNextPageError ? `Could not load more — ${q.error?.message ?? ""}` : null}
            label={`Show more · ${items.length} of ${stream.total}`} />
        </>
      )}
    </section>
  );
}

/**
 * The lightbox's place in the WHOLE view, from the server — loaded or not:
 * ←/→ = the result before / after in display order (run → model → item),
 * ↑/↓ = the first result of the run before / after; "Item N of TOTAL". A
 * step waits for the answer about where it stands (a quick key press between
 * two answers is ignored); the results either side are fetched ahead.
 */
function useMadeNav(
  open: Open | null,
  args: MadeViewArgs,
  setOpen: (o: Open) => void,
): { pager?: LightboxPager; outer?: LightboxPager } {
  const qc = useQueryClient();
  // the continuous stream walks flat (no runs, no ↑/↓)
  const flat = !!open?.flat;
  const seqQ = useQuery({
    queryKey: ["made", "sequence", open?.run ?? null, open?.id ?? null, args, flat],
    queryFn: () => madeApi.sequence({ id: open!.id, run: open!.run }, args, flat),
    enabled: !!open,
    placeholderData: keepPreviousData,
  });
  const s = seqQ.data;
  const ready = !!s && !seqQ.isPlaceholderData;
  useEffect(() => {
    if (!ready || !s) return;
    for (const at of [s.next, s.prev]) {
      if (at) void qc.prefetchQuery({ queryKey: ["made", "item", at.id], queryFn: () => madeApi.get(at.id) });
    }
  }, [ready, s, qc]);
  if (!open || !s || s.index === null || s.index === undefined) return {};
  const go = (at: MadeAt | undefined) => {
    if (ready && at) setOpen({ run: at.run, id: at.id });
  };
  const run = s.run;
  return {
    pager: { index: s.index, count: s.total, noun: "Item", onStep: (d) => go(d === 1 ? s.next : s.prev) },
    outer: s.runs && s.runs.count > 1 ? {
      index: s.runs.index, count: s.runs.count, noun: "Run",
      detail: run && run.count > 1 ? `item ${run.index + 1} of ${run.count} in it` : undefined,
      onStep: (d) => go(d === 1 ? s.runs?.next : s.runs?.prev),
    } : undefined,
  };
}

/**
 * A run of several results — one click's — as one group: what it made and
 * how ("8 pictures · Draw", its words), its results cut by model when it has
 * several (each part named by its model, with how many it made), and the
 * rest of a long run loaded as its end scrolls near. A list run or a
 * several-model make opens its own grid ("Open group").
 */
function RunGroup({
  run, args, onItems, moreKey = `|${run.key}`, tile, onBackground, onSelectAll, onOpenGroup,
}: {
  run: MadeRun;
  args: MadeViewArgs;
  /** the results loaded beyond the page, for the page's selection */
  onItems: (key: string, items: MadeItem[]) => void;
  /** the key those results are kept under ("<folder's part>|<run>") */
  moreKey?: string;
  tile: (run: string, it: MadeItem) => React.ReactNode;
  onBackground: () => void;
  onSelectAll: () => void;
  onOpenGroup?: () => void;
}) {
  const [want, setWant] = useState(false);
  const restQ = useInfiniteQuery({
    queryKey: ["made", "run", run.key, args, run.next],
    queryFn: ({ pageParam }) => madeApi.runItems(run.key, { ...args, cursor: pageParam }),
    initialPageParam: run.next,
    getNextPageParam: (last) => last.next ?? undefined,
    enabled: want && !!run.next,
  });
  const extra = useMemo(() => (restQ.data?.pages ?? []).flatMap((p) => p.items ?? []), [restQ.data]);
  useEffect(() => {
    if (extra.length) onItems(moreKey, extra);
  }, [extra, moreKey, onItems]);
  const loaded = useMemo(() => mergeItems(run.items, extra), [run.items, extra]);
  const rest = !!run.next && (!restQ.data || restQ.hasNextPage);
  const { isFetchingNextPage, isFetching, fetchNextPage, refetch, data, isError } = restQ;
  // the first page of the rest switches the query on; then page after page
  const more = useCallback(() => {
    if (!want) setWant(true);
    else if (data) void fetchNextPage();
    else void refetch();
  }, [want, data, fetchNextPage, refetch]);

  const first = loaded[0];
  const { what, how } = runLabel(run, first);
  const making = run.group && (run.group.state === "running" || run.group.state === "paused");
  const Icon = run.kind === "compare" ? GitCompareArrows : Layers;
  const parts = run.models.length > 1 ? modelParts(run, loaded) : [{ model: null, items: loaded }];
  // the run's head is an element of Made's Dock: Select all · Open group (element mode)
  const member = "ui:produce.made-actions";
  const pick = useDockPick();
  const head = useDockElement(`run:${run.key}`, { items: [
    { id: "el:select-all", icon: ListChecks, member, label: `Select all ${run.count}`, primary: !onOpenGroup,
      onSelect: () => { pick?.clear("Select all"); onSelectAll(); } },
    ...(onOpenGroup ? [{ id: "el:open-group", icon: LayoutGrid, member, primary: true,
      label: run.kind === "list" ? "Open group — its grid by the list's sets" : "Open group — its grid by model, side by side",
      onSelect: () => { pick?.clear("Open group"); onOpenGroup(); } }] : []),
  ] }, { shape: "tile" });
  return (
    <section aria-label={`Run: ${run.name ? `${run.name} · ` : ""}${what} · ${how}`} data-run={run.key}
      className="space-y-2 rounded-md border border-border-subtle p-2">
      <header {...head} className="flex min-h-6 flex-wrap items-center gap-x-3 gap-y-1 rounded-sm">
        <span className="flex items-center gap-1 text-sm text-fg">
          <Icon className="size-3.5 shrink-0" aria-hidden="true" />
          {run.name ?? what}
        </span>
        <span className="text-xs text-fg-muted">{run.name ? `${what} · ` : ""}{how}{making ? " · making" : ""}</span>
        <span className="min-w-0 flex-1 truncate text-xs text-fg-muted" title={first?.words ?? undefined}>
          {run.group ? <GroupWords prompt={run.group.prompt} /> : first?.words || first?.name}
        </span>
      </header>
      {parts.map((p) => (
        <div key={p.model ? `m-${p.model.id ?? ""}` : "all"} className="space-y-1">
          {p.model && (
            <h3 className="text-xs text-fg-muted">
              <span className="text-fg">{p.model.name}</span> · {p.model.count}
            </h3>
          )}
          <div className={TILES} onClick={(ev) => { if (ev.target === ev.currentTarget) onBackground(); }}>
            {p.items.map((it) => tile(run.key, it))}
          </div>
        </div>
      ))}
      <LoadMore hasMore={rest} loading={isFetchingNextPage || (want && !data && isFetching)}
        onMore={more} count={loaded.length} rootMargin={AHEAD} variant="ghost" size="xs"
        error={isError ? "Could not load the rest of this run" : null}
        label={`Show the rest · ${run.count - loaded.length} more`} />
    </section>
  );
}

/** One result in Made's grid: a click selects it, a double-click opens it,
 *  it drags onto a folder or an extension action (made-cell). */
function MadeTile({ it, onOpen, cell, names = true, px }: {
  it: MadeItem;
  onOpen: () => void;
  cell: GridCell;
  /** the name under the tile (the viewer's setting) */
  names?: boolean;
  /** about how wide the tile is: the preview's size hint */
  px?: number;
}) {
  return (
    <button
      type="button"
      {...cellProps(cell, onOpen)}
      aria-label={it.read_only ? `${it.name} · ${FROM_NORMAL}` : it.name}
      title={it.read_only ? `${it.name} · ${FROM_NORMAL}` : it.name}
      data-okuro-member="ui:produce.made-results"
      data-okuro-value={it.name}
      className={cn(
        "relative min-w-0 space-y-1 overflow-hidden rounded-md text-left transition-opacity hover:opacity-80",
        // a pointer drag (made-drag): its picture never starts the platform's
        // own drag, and a drag across names never selects text
        cell.onPress && "select-none [&_img]:pointer-events-none",
        cell.selected && SELECTED,
      )}
    >
      <MadeThumb item={it} px={px} />
      {it.read_only && <FromNormalMark />}
      {names && <span className="line-clamp-2 text-xs text-fg-muted">{it.name}</span>}
    </button>
  );
}

/** The words of a result read through from normal okuro inside an isolation. */
const FROM_NORMAL = "from normal okuro";

/** The small mark on a tile of normal okuro's (inside an isolation it is read
 *  here, never changed: media/made_scope). */
function FromNormalMark() {
  return (
    <span data-slot="from-normal"
      className="pointer-events-none absolute left-1 top-1 rounded-sm bg-surface/85 px-1 text-3xs text-fg-muted">
      From normal
    </span>
  );
}

/** The selected results: open the one cell they are, file them into a
 *  folder (or out of every folder), run an extension action on them (each
 *  asks first), clear. Always rendered, on one quiet line that never wraps
 *  (it scrolls sideways when narrow) and keeps one height (min-h-6, the
 *  height of its xs controls), so the grid never moves under a first click;
 *  with nothing selected it only says how selecting works — its controls
 *  come with a selection. */
function SelectionBar({
  ids, targets, readOnly = [], folders, sort, onClear, onOpen, onDeleted,
}: {
  ids: string[];
  targets: ActionTarget[];
  /** the selected results that are normal okuro's (inside an isolation): never deleted here */
  readOnly?: string[];
  folders: MadeFolder[];
  /** the folder list's order (the viewer's setting): the menu lists them so */
  sort: FolderSort;
  onClear: () => void;
  /** the selection is exactly one cell (a result or a group card) */
  onOpen?: () => void;
  onDeleted: () => void;
}) {
  const qc = useQueryClient();
  const actions = useExtensionsUi().data?.item_actions ?? [];
  const [asking, setAsking] = useState<ExtItemAction | null>(null);
  // Snapshot the ids at confirmation time: later selection changes cannot
  // change which files the confirmation refers to.
  const [deleting, setDeleting] = useState<string[] | null>(null);
  // how many of that selection are normal okuro's and stay (inside an isolation)
  const [staying, setStaying] = useState(0);
  const [busy, setBusy] = useState(false);
  const none = ids.length === 0;
  const kept = new Set(readOnly);
  const deletable = ids.filter((id) => !kept.has(id));
  // folders as the list shows them: its order, its names, its dates
  const ordered = useMemo(() => folderOrder(folderLevels(folders, sort)), [folders, sort]);
  const metas = useMemo(() => folderMetas(folders), [folders]);
  async function file(folder: string | null) {
    try {
      const { filed } = await madeFoldersApi.put(ids, folder);
      toast(folder ? `Filed ${filed} in ${metas.get(folder)?.title ?? "the folder"}`
        : `Took ${filed} out of their folder`);
      onClear();
      await qc.invalidateQueries({ queryKey: ["made"] });
    } catch (e) {
      toastError("Could not file these", e);
    }
  }
  async function remove() {
    if (!deleting || busy) return;
    setBusy(true);
    try {
      const { deleted } = await madeApi.delete(deleting);
      onDeleted();
      setDeleting(null);
      await qc.invalidateQueries({ queryKey: ["made"] });
      toast.success(`Deleted ${deleted.length} ${deleted.length === 1 ? "result" : "results"} from Made`);
    } catch (e) {
      toastError("Could not delete these results", e);
    } finally {
      setBusy(false);
    }
  }
  // CO-PRESENCE: the bar of what is selected (add to playlist, actions, delete)
  const { ref: coSelectionRef } = useCopresenceTarget("ui:produce.made-selection", "Selected results");
  return (
    <div ref={coSelectionRef} role="toolbar" aria-label="Selected results" data-okuro-members="button"
      className="flex min-h-6 flex-nowrap items-center gap-2 overflow-x-auto whitespace-nowrap">
      {none ? (
        <span className="text-xs text-fg-muted">Click to select · double-click to open</span>
      ) : (
        <span className="text-xs font-medium tabular-nums text-fg">{ids.length} selected</span>
      )}
      {onOpen && (
        <Button variant="outline" size="xs" onClick={onOpen} title="Or double-click it">Open</Button>
      )}
      {!none && (
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button variant="outline" size="xs">
              <FolderInput aria-hidden="true" />
              Move to folder
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start">
            {ordered.length === 0 && (
              <DropdownMenuItem disabled>No folders yet</DropdownMenuItem>
            )}
            {ordered.map(({ f, depth }) => (
              <DropdownMenuItem key={f.id} onClick={() => void file(f.id)}
                style={{ paddingLeft: `calc(var(--sh-s-8) + ${depth} * var(--sh-s-12))` }}>
                <span className="min-w-0 flex-1 truncate">{metas.get(f.id)?.title ?? f.name}</span>
                {metas.get(f.id)?.date && (
                  <span className="shrink-0 text-3xs tabular-nums text-fg-muted">{metas.get(f.id)?.date}</span>
                )}
              </DropdownMenuItem>
            ))}
            <DropdownMenuSeparator />
            <DropdownMenuItem onClick={() => void file(null)}>No folder</DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      )}
      {!none && <AddToPlaylist ids={ids} onDone={onClear} />}
      {!none && actions.map((a) => (
        <Button key={a.id} variant="ghost" size="xs" onClick={() => setAsking(a)}>{a.label}</Button>
      ))}
      {!none && (
        <Button variant="ghost" size="xs" disabled={deletable.length === 0}
          title={deletable.length === 0 ? `These are ${FROM_NORMAL}: switch this mode off to delete them` : undefined}
          onClick={() => { setDeleting(deletable); setStaying(ids.length - deletable.length); }}>
          <Trash2 aria-hidden="true" /> Delete
        </Button>
      )}
      {!none && (
        <Button variant="ghost" size="xs" className="ml-auto" onClick={onClear}
          aria-label="Clear the selection">
          <X aria-hidden="true" />
          Clear
        </Button>
      )}
      {asking && (
        <ItemActionDialog action={asking} targets={targets} onClose={() => setAsking(null)}
          onDone={() => onClear()} />
      )}
      <Dialog open={deleting !== null} onOpenChange={(o) => { if (!o && !busy) setDeleting(null); }}>
        <DialogContent>
          <DialogTitle>Delete {deleting?.length} {deleting?.length === 1 ? "result" : "results"} from Made?</DialogTitle>
          <DialogDescription>
            These results will disappear from Made and its folders. Source files and existing uses in Studio or chat are kept.
            {staying > 0 && ` ${staying} selected ${staying === 1 ? "is" : "are"} ${FROM_NORMAL} and stay${staying === 1 ? "s" : ""}.`}
          </DialogDescription>
          <DialogFooter>
            <Button variant="outline" disabled={busy} onClick={() => setDeleting(null)}>Cancel</Button>
            <Button variant="destructive" disabled={busy} onClick={() => void remove()}>{busy ? "Deleting…" : "Delete results"}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

/** "Write down a recording" — the title bar's add control while Made is open. */
export function MadeRecord({ onOpenMake }: { onOpenMake: () => void }) {
  const listen = useListenDrop(onOpenMake);
  return (
    <AttachButton label="Write down a recording" accept="audio/*,video/*"
      busy={listen.busy} onFile={(f) => void listen.take(f)} />
  );
}

/**
 * Listen from Made: a recording or video dropped on the page (or picked) is
 * written down; the text lands in Made. Pictures are for Make's box.
 */
function useListenDrop(onOpenMake: () => void) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState(false);
  async function take(f: File) {
    if (!/^(audio|video)\//.test(f.type) && !/\.(mp3|wav|m4a|flac|ogg|webm|mp4|mov)$/i.test(f.name)) {
      toast.error("Drop a recording or a video to write it down");
      return;
    }
    setBusy(true);
    try {
      const input = await uploadInput(f);
      const job = await makeApi.submit({
        words: "", ability: "listen", quality: "quick", settings: { audio: input.id },
      });
      trackMakeJob(job);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      toast("Listening — the text lands in Made", { action: { label: "Open Make", onClick: onOpenMake } });
    } catch (e) {
      toastError("Could not write this down", e);
    } finally {
      setBusy(false);
    }
  }
  return { busy, take, drop: useDropFile((f) => void take(f)) };
}

/** The chosen item, full size in the lightbox: what it is, and what can be
 *  done with its recipe. `set` = the items around it (the grid it was opened
 *  from): ←/→ and a swipe walk them without closing (owner rule 0299d57f).
 *  `nav` instead = a pager the page keeps itself (Made's grid: the server's
 *  sequence of the whole view, and run to run). */
export function ItemCard({
  id,
  onClose,
  onOpenMake,
  onUse,
  set,
  onPick,
  onOpenCompare,
  onOpenInMake,
  nav,
}: {
  id: string;
  onClose: () => void;
  onOpenMake: () => void;
  /** "Use in Make" where Make is on the page (its own lightbox); absent =
   *  open Make with this result as its input (?use=) */
  onUse?: (it: MadeItem) => void;
  set?: string[];
  onPick?: (id: string) => void;
  /** "Try other models" started: open its new compare group (model shelf M2);
   *  absent = the card offers no try */
  onOpenCompare?: (group: string) => void;
  /** "Open in Make" where Make is on the page (its own lightbox); absent =
   *  open Make filled from this result (?open=) */
  onOpenInMake?: (id: string) => void;
  /** ←/→ (`pager`) and ↑/↓ (`outer`) the page keeps; given, `set` is not read */
  nav?: { pager?: LightboxPager; outer?: LightboxPager };
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const itemQ = useQuery({ queryKey: ["made", "item", id], queryFn: () => madeApi.get(id) });
  const [busy, setBusy] = useState<string | null>(null);
  // "More of this" opens the Make dialog, prefilled from this item (owner 2026-11-03)
  const [moreOpen, setMoreOpen] = useState(false);
  // a change of THIS item that was started: Before · After in place
  const [started, setStarted] = useState<StartedChange | null>(null);
  const it: MadeItem | undefined = itemQ.data;
  const changing = started && started.of === id ? started : null;

  const noRecipe = "This one was made before okuro kept recipes.";
  async function act(action: "again" | "longer") {
    setBusy(action);
    try {
      const job = await makeApi.fromItem(id, action);
      trackMakeJob(job);
      await qc.invalidateQueries({ queryKey: ["make", "state"] });
      toast("Added to your requests", {
        action: { label: "Open Make", onClick: onOpenMake },
      });
    } catch (e) {
      toastError("Could not start this", e);
    } finally {
      setBusy(null);
    }
  }

  // THE OPENED RESULT'S LINE: the lightbox's own Dock holds what it does (Q4)
  const thumbs = useThumbs(it);
  const judge = useJudgeToggle(it && !it.read_only ? it : null);
  // "Try other models" joins the original to the compare — a write normal okuro's result
  // refuses here (read_only_normal): no try for it
  const compared = onOpenCompare && !it?.read_only ? onOpenCompare : undefined;
  const change = useChangeOffered(it, !!compared);
  const [changeOpen, setChangeOpen] = useState(false);
  const [viewsOpen, setViewsOpen] = useState(false);
  const extActions = useExtensionsUi().data?.item_actions ?? [];
  const [asking, setAsking] = useState<ExtItemAction | null>(null);
  // a change opened on one result is not open on the next one
  const [openOn, setOpenOn] = useState(id);
  if (openOn !== id) {
    setOpenOn(id);
    setChangeOpen(false);
    setViewsOpen(false);
  }
  const { ref: coItemDockRef } = useCopresenceTarget("ui:produce.made-item-dock", "A result's tools");
  const member = "ui:produce.made-item-dock";
  const items: DockItem[] = !it ? [] : [
    ...(thumbs.can ? thumbItems(thumbs, member) : []),
    ...(judge.available ? [{ id: "item:judge", icon: Scale, member, active: judge.open,
      label: `Judge${judge.tapped ? ` · ${judge.tapped}` : ""}`, detail: "on each criterion: good, ok or poor",
      onSelect: judge.toggle }] : []),
    ...(change.offered ? [{ id: "item:change", icon: PenLine, member, active: changeOpen,
      label: "Change…", onSelect: () => setChangeOpen((o) => !o) }] : []),
    ...(it.kind === "picture" ? [{ id: "item:views", icon: Rotate3d, member, active: viewsOpen, fold: true,
      label: "Make views of this person…", detail: "its front, sides and back", onSelect: () => setViewsOpen((o) => !o) }] : []),
    ...(it.kind === "clip" ? [{ id: "item:longer", icon: Clapperboard, member, fold: true, busy: busy === "longer",
      disabled: !it.can_longer || !!busy, label: it.can_longer ? "Animate longer" : `Animate longer — ${noRecipe}`,
      onSelect: () => void act("longer") }] : []),
    ...(madeToInput(it) ? [{ id: "item:use-in-make", icon: ImagePlus, member, fold: true,
      label: "Use in Make", detail: "a new request that starts from this result", onSelect: () => {
        if (onUse) return onUse(it);
        onClose();
        navigate(`/deliver/produce?view=make&use=${encodeURIComponent(it.id)}`);
      } }] : []),
    ...(it.can_chat !== false ? [{ id: "item:use-in-chat", icon: MessageSquare, member, fold: true,
      label: "Use in chat", detail: "a conversation with this result attached",
      onSelect: () => navigate("/work/chat", { state: { attach: [it.id], prompt: "" } }) }] : []),
    ...extActions.map((a) => ({ id: `item:ext:${a.id}`, icon: Plug, member, fold: true, label: a.label,
      onSelect: () => setAsking(a) })),
    ...(changing ? [{ id: "item:back", icon: Undo2, member, label: "Back to this one", onSelect: () => setStarted(null) }] : []),
    { id: "item:open-in-make", icon: SquarePen, member, disabled: !it.can_again || !!busy,
      label: it.can_again ? "Open in Make" : `Open in Make — ${noRecipe}`,
      detail: "its words, model, Recipe version and settings in the Make box — edit, then Run",
      onSelect: () => {
        if (onOpenInMake) return onOpenInMake(it.id);
        onClose();
        navigate(`/deliver/produce?view=make&open=${encodeURIComponent(it.id)}`);
      } },
    { id: "item:more", icon: Sparkles, member, primary: true, disabled: !it.can_again || !!busy,
      label: it.can_again ? "Make more like this" : `Make more like this — ${noRecipe}`, onSelect: () => setMoreOpen(true) },
  ];
  const line: DockGroup[] | null = it ? [{ id: "act", items }] : null;

  const line0 = it ? detailLine(it) : "";
  const [name = "", ...rest] = line0.split(" · ");
  const at = set ? set.indexOf(id) : -1;
  const pager = nav ? nav.pager : set && onPick && at >= 0 && set.length > 1
    ? {
        index: at, count: set.length, noun: "Item",
        onStep: (d: 1 | -1) => onPick(set[(at + d + set.length) % set.length] as string),
      }
    : undefined;
  return (
    <CompareLightbox open onOpenChange={(o) => !o && onClose()}
      dock={{ id: "made-item", label: "Result tools", rootRef: coItemDockRef }}
      title={changing ? `Before · After · ${changing.label ?? WAY_LABEL[changing.action]}` : it ? name : "Loading…"}
      description={changing
        ? [changing.says, changing.note ? `Your note: ${changing.note}` : ""].filter(Boolean).join(" ")
        : rest.length ? rest.join(" · ") : undefined}
      count={changing ? 2 : 1}
      pager={pager}
      outer={nav?.outer}
      footer={it ? (
        <>
        <DockLine owner={`item:${it.id}`} groups={line} />
        <MadeWith item={it} />
        <AskedFor item={it} />
        <TheWords item={it} />
        <GenerationComments comments={it.generation_comments} />
        <TheCamera item={it} />
        {it.read_only && (
          <p className="text-xs text-fg-muted" data-slot="from-normal">
            From normal okuro — read here, used to make something new; switch this mode off to change it.
          </p>
        )}
        {!it.read_only && (
          <div className="w-full max-w-sm sm:w-64">
            <NoteBox key={`note-${it.id}`} id={it.id} initial={it.comment} compact />
          </div>
        )}
        {judge.open && (
          <div className="basis-full">
            <JudgeSheet item={it} overall={false} note={false} inline />
          </div>
        )}
        {/* Owner decision 2026-10-18: "Make again" and "More like this" are ONE
            function — a new picture with the same words (new seed); owner
            2026-11-03: it opens the Make dialog, prefilled from this item. */}
        {moreOpen && (
          <MoreDialog itemId={it.id} open={moreOpen} onOpenChange={setMoreOpen}
            onStarted={() => toast("Added to your requests", {
              action: { label: "Open Make", onClick: onOpenMake },
            })} />
        )}
        <ChangeEntry key={`change-${it.id}`} item={it} onStarted={(s) => { setChangeOpen(false); setStarted(s); }}
          onCompared={compared ? (a) => compared(a.compare.group) : undefined}
          open={changeOpen} onOpenChange={setChangeOpen} />
        {/* Make views (CHAR-V): keep this picture for every shot, then make its
            front, sides and back with one model; the views join the kept person */}
        {it.kind === "picture" && (
          <MakeViews key={`views-${it.id}`} place="made" asset={it.id} scope={scopeNow() ?? "-"}
            open={viewsOpen} onOpenChange={setViewsOpen} />
        )}
        {/* okuro extensions: their actions on a result (each asks first) */}
        {asking && (
          <ItemActionDialog action={asking} targets={[{ id: it.id, model: it.model?.id ?? null }]}
            onClose={() => setAsking(null)} onDone={onClose} />
        )}
        <ItemIdentity key={it.id} item={it} />
        </>
      ) : undefined}>
      {changing ? (
        <BeforeAfterCells item={it ?? null} jobId={changing.jobId} />
      ) : (
        <LightboxCell index={0} label={it?.name ?? ""} item={it ?? null} waiting="Loading…"
          failed={itemQ.isError ? "Could not load this one" : undefined} />
      )}
    </CompareLightbox>
  );
}

/** The same exact reference for every kind of Made result, including legacy
 *  items without a saved Recipe. Selectable even when clipboard access fails. */
function ItemIdentity({ item }: { item: MadeItem }) {
  const { id } = item;
  const input = useRef<HTMLInputElement>(null);
  // CO-PRESENCE: the result's details (its asset id to copy)
  const { ref: coDetailsRef } = useCopresenceTarget("ui:produce.made-item-details", "Details of a result");
  const size = item.byte_size == null ? "Not recorded"
    : item.byte_size < 1024 ? `${item.byte_size} B`
    : item.byte_size < 1024 ** 2 ? `${(item.byte_size / 1024).toFixed(1)} KiB`
    : `${(item.byte_size / 1024 ** 2).toFixed(1)} MiB`;
  const created = item.made_at ? new Date(item.made_at) : null;

  async function copy() {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(id);
      } else {
        // Clipboard API is unavailable on plain HTTP LAN origins.
        input.current?.focus();
        input.current?.select();
        if (!document.execCommand("copy")) throw new Error("Clipboard unavailable");
      }
      toast.success("Asset ID copied");
    } catch {
      input.current?.focus();
      input.current?.select();
      toast.error("Could not copy automatically. The ID is selected for you to copy.");
    }
  }

  return (
    <details ref={coDetailsRef} data-okuro-members="input, button" className="rounded-md border border-border-subtle bg-surface-subtle px-2 py-1">
      <summary className="cursor-pointer text-xs text-fg-muted">Details</summary>
      <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-1 text-xs">
        <dt className="text-fg-muted">Size</dt><dd className="text-fg">{size}</dd>
        <dt className="text-fg-muted">File type</dt><dd className="break-words text-fg">{[item.file_type, item.mime].filter(Boolean).join(" · ") || "Not recorded"}</dd>
        <dt className="text-fg-muted">Resolution</dt><dd className="text-fg">{item.width && item.height ? `${item.width} × ${item.height} px`
          : item.kind === "picture" || item.kind === "clip" ? "Not recorded" : "Not applicable"}</dd>
        <dt className="text-fg-muted">Created</dt><dd className="text-fg">{created && !Number.isNaN(created.getTime())
          ? <time dateTime={item.made_at!}>{created.toLocaleString()}</time> : "Not recorded"}</dd>
      </dl>
      <div className="mt-2 flex flex-wrap items-end gap-2">
        <label className="min-w-0 flex-1 text-xs text-fg-muted">
          Asset ID
          <input ref={input} readOnly value={id} onFocus={(e) => e.currentTarget.select()}
            className="mt-1 block w-full rounded-sm border border-border bg-surface px-2 py-1 font-mono text-xs text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent" />
        </label>
        <Button type="button" variant="outline" size="xs" onClick={() => void copy()}>Copy ID</Button>
      </div>
    </details>
  );
}

/** "Made with FLUX · you picked it for this make." — which model made it (the
 *  server's `item.model`, model shelf M2's one reader) and why (M1's pick);
 *  "Model not recorded" when the record names none. */
function MadeWith({ item }: { item: MadeItem }) {
  const line = madeWithLine(item);
  if (!line) return null;
  return <p className="text-xs text-fg-muted" data-slot="made-with">{line}</p>;
}

/** "Asked for 9 seconds · 3 hops" — what the run was asked for, in the server's words
 *  (`item.format_label`, media/run_format's one reader); nothing for a result made at
 *  the Recipe's own default. */
function AskedFor({ item }: { item: MadeItem }) {
  if (!item.format_label) return null;
  return <p className="text-xs text-fg-muted" data-slot="asked-for">Asked for {item.format_label}</p>;
}

/** The user's own words next to the words the model got — shown when the
 *  model did not get them as typed (the Recipe's translator, P2). A changed
 *  result ("Change it") also shows the notes it carries. */
function TheWords({ item }: { item: MadeItem }) {
  if (!item.model_words) return null;
  const notes = item.tweak?.changes ?? [];
  const rows: [string, string][] = [
    ["Your words", item.words || "—"],
    ...(notes.length ? [["Your change", notes.join("\n")] as [string, string]] : []),
    ["What the model got", item.model_words],
  ];
  return (
    <dl role="group" aria-label="The words"
      className={`grid gap-x-4 gap-y-1 text-xs ${rows.length > 2 ? "md:grid-cols-3" : "md:grid-cols-2"}`}>
      {rows.map(([label, text]) => (
        <div key={label} className="min-w-0">
          <dt className="font-medium text-fg-muted">{label}</dt>
          <dd className="max-h-16 overflow-y-auto whitespace-pre-wrap break-words text-fg">{text}</dd>
        </div>
      ))}
    </dl>
  );
}
