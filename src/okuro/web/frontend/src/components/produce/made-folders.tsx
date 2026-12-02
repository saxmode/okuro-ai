// <!-- AGENT_HEADER
// role: code
// purpose: PRODUCE · Made — the folder tree beside the grid (media/made_folders).
//   All · No folder · the user's folders (nested; double-click renames; a
//   folder is an element of Made's Dock (element mode, owner 2026-11-27): a click
//   shows it and picks it, right-click / long-press picks it, and the Dock at it
//   holds New subfolder · Rename · Delete · Show — the row carries no icons; a
//   delete leaves at once with Undo and goes when its toast ends, moving its
//   results and child folders to its parent, never losing one) · Runs (owner
//   2026-11-17: every run of several results by its NEUTRAL name —
//   media/run_names, never a model's — newest first, the newest RUNS_SHOWN
//   until "Show all"; picked, the grid shows that run and its details). A
//   run is DERIVED from the results (made_runs), never a folder: it is in
//   Folders only once dragged there. "Folders" and "Runs" fold by their
//   heading (owner 2026-11-17), kept per viewer (SECTIONS_KEY) · and every
//   extension action on results as a place to drop on (an isolation's "move"),
//   placed under No folder so it stays in reach while dragging.
//   Native drag and drop, no library, as the notes tree: results (a tile, a
//   selection, a group card), a folder or a run dropped on a folder
//   files them there; on "No folder" takes them out (a folder goes to
//   the top level); on an extension action asks first (ItemActionDialog) — a
//   whole folder that went through is then removed here, its subfolders too.
//   In an isolated scope every call reads that scope's own folders.
//   Owner 2026-11-04: the list sorts (newest / oldest first by the newest
//   result in a folder and below it, most / fewest results first — the
//   viewer's setting, lib/made-view); the number is every result in the
//   folder and below it. Owner 2026-11-05: a folder named after its models
//   showed their human names — retired 2026-11-17: a folder shows its OWN
//   name (folderTitle), never a model's; its date quiet on the right —
//   the day, the time only to tell twins apart (folderMetas); every row sits
//   on ONE geometry (components/ui/tree-row: 24 px, 12 px names, 10 px meta).
// index: MADE_DND | MadeDrag | MadeView | RUNS_SHOWN | dragData | readDrag | useFolded | MadeFolderTree
//   | FolderRow | RunRow | DropRow
// AGENT_HEADER_END -->
import { useCallback, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowDownUp,
  Eye,
  FolderClosed,
  FolderOpen,
  FolderPlus,
  FolderX,
  Inbox,
  Layers,
  Pencil,
  Sparkles,
  Trash2,
} from "lucide-react";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { toastError } from "@/lib/error-toast";
import { FOLDER_SORTS, folderLevels, folderMetas, runDay, type FolderSort } from "@/lib/made-view";
import { TreeLabel, TreeRow } from "@/components/ui/tree-row";
import { pressToDrag, useMadeDrag, useMadeDrops, type StepDrag } from "./made-drag";
import type { ExtItemAction } from "@/lib/extensions-api";
import { madeApi, madeFoldersApi, type MadeFolder, type MadeFolders, type MadeRunEntry } from "@/lib/make-api";
import { ItemActionDialog, useExtensionsUi, type ActionTarget } from "./extensions";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { useDockElement, useDockPick, useHeldBack } from "./produce-dock";

/** What Made drags: results, a folder, or one run (by its key). */
export const MADE_DND = "application/x-okuro-made";
export type MadeDrag =
  | { items: ActionTarget[] }
  | { folder: string }
  | { run: string };

/** What the grid shows: everything, the results in no folder, one folder's
 *  own results, or one run's. */
export type MadeView =
  | { kind: "all" }
  | { kind: "none" }
  | { kind: "folder"; id: string }
  | { kind: "run"; key: string };

/** The newest runs the list shows until "Show all". */
export const RUNS_SHOWN = 30;

export function dragData(e: React.DragEvent, d: MadeDrag) {
  e.dataTransfer.setData(MADE_DND, JSON.stringify(d));
  e.dataTransfer.effectAllowed = "move";
}

export function readDrag(e: React.DragEvent): MadeDrag | null {
  try {
    const raw = e.dataTransfer.getData(MADE_DND);
    return raw ? (JSON.parse(raw) as MadeDrag) : null;
  } catch {
    return null;
  }
}

const isMadeDrag = (e: React.DragEvent) => e.dataTransfer.types.includes(MADE_DND);
const EXPAND_KEY = "made-tree-expanded";
/** The tree's sections folded by their heading, kept per viewer. */
const SECTIONS_KEY = "made-tree-folded";
type Section = "folders" | "runs";

/** Which sections are folded, and a toggle that keeps the choice. */
function useFolded(): [Set<Section>, (s: Section) => void] {
  const [folded, setFolded] = useState<Set<Section>>(() => {
    try {
      const raw = localStorage.getItem(SECTIONS_KEY);
      if (raw) return new Set((JSON.parse(raw) as Section[]).filter((x) => x === "folders" || x === "runs"));
    } catch {
      /* ignore */
    }
    return new Set();
  });
  const toggle = useCallback((s: Section) => setFolded((prev) => {
    const next = new Set(prev);
    if (next.has(s)) next.delete(s);
    else next.add(s);
    try {
      localStorage.setItem(SECTIONS_KEY, JSON.stringify([...next]));
    } catch {
      /* ignore */
    }
    return next;
  }), []);
  return [folded, toggle];
}

function readExpanded(): Set<string> {
  try {
    const raw = localStorage.getItem(EXPAND_KEY);
    if (raw) return new Set(JSON.parse(raw) as string[]);
  } catch {
    /* ignore */
  }
  return new Set();
}

/** The results a drag stands for, with their models. */
async function targetsOf(d: MadeDrag): Promise<ActionTarget[]> {
  if ("items" in d) return d.items;
  const got = "folder" in d ? await madeFoldersApi.ids(d.folder) : await madeApi.runIds(d.run, {});
  return got.ids.map((id) => ({ id, model: got.models?.[id] ?? null }));
}

export function MadeFolderTree({
  data,
  view,
  onView,
  sort = "newest",
  onSort,
}: {
  data: MadeFolders | undefined;
  view: MadeView;
  onView: (v: MadeView) => void;
  /** how each level of the list is ordered (the viewer's setting) */
  sort?: FolderSort;
  onSort?: (s: FolderSort) => void;
}) {
  const qc = useQueryClient();
  // CO-PRESENCE: the folder list is a part of Made okuro's guide reads out.
  const { ref: coFoldersRef } = useCopresenceTarget("ui:produce.made-folders", "Folders");
  // the Runs section is one target; its buttons (Show all, a run) are its members
  const { ref: coRunsRef } = useCopresenceTarget("ui:produce.made-runs", "Runs");
  const ext = useExtensionsUi();
  const actions = ext.data?.item_actions ?? [];
  const [expanded, setExpanded] = useState<Set<string>>(readExpanded);
  // the row under a drag: a folder id, "none", or "x:<action id>"
  const [over, setOver] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<string | null>(null);
  // folders deleted with Undo still open: off the list at once, gone when the toast ends
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const holdBack = useHeldBack();
  const [allRuns, setAllRuns] = useState(false);
  const [folded, fold] = useFolded();
  // an extension action asked on dropped results; `folder` = remove it after
  const [asking, setAsking] = useState<{
    action: ExtItemAction; targets: ActionTarget[]; folder?: string;
  } | null>(null);

  const shown = useMemo(() => (data?.folders ?? []).filter((f) => !hidden.has(f.id)), [data?.folders, hidden]);
  const byParent = useMemo(() => folderLevels(shown, sort), [shown, sort]);
  // each folder's title (its models' human names) and its quiet date
  const metas = useMemo(() => folderMetas(data?.folders ?? []), [data?.folders]);

  const refresh = () => qc.invalidateQueries({ queryKey: ["made"] });
  const fail = (what: string) => (e: unknown) => toastError(what, e);

  const toggle = (id: string, open?: boolean) =>
    setExpanded((prev) => {
      const next = new Set(prev);
      if (open ?? !next.has(id)) next.add(id);
      else next.delete(id);
      try {
        localStorage.setItem(EXPAND_KEY, JSON.stringify([...next]));
      } catch {
        /* ignore */
      }
      return next;
    });

  async function newFolder(parent: string | null) {
    try {
      const f = await madeFoldersApi.create("New folder", parent);
      if (parent) toggle(parent, true);
      await refresh();
      setRenaming(f.id);
    } catch (e) {
      fail("Could not make the folder")(e);
    }
  }

  async function remove(f: MadeFolder) {
    try {
      await madeFoldersApi.remove(f.id);
      await refresh();
    } catch (e) {
      fail("Could not delete the folder")(e);
    } finally {
      setHidden((h) => {
        if (!h.has(f.id)) return h;
        const next = new Set(h);
        next.delete(f.id);
        return next;
      });
    }
  }

  // Delete: never a confirm — off the list at once, Undo in the toast, sent when it ends
  const removeLater = (f: MadeFolder, title: string) => holdBack(`folder:${f.id}`, `Deleted ${title} — its results go to the folder above`, {
    hide: () => {
      setHidden((h) => new Set(h).add(f.id));
      if (view.kind === "folder" && view.id === f.id) {
        onView(f.parent_id ? { kind: "folder", id: f.parent_id } : { kind: "all" });
      }
    },
    show: () => setHidden((h) => {
      const next = new Set(h);
      next.delete(f.id);
      return next;
    }),
    send: () => remove(f),
  });

  /** A drop on a folder (`folder`) or on "No folder" (null). */
  async function fileInto(d: MadeDrag, folder: string | null) {
    setOver(null);
    try {
      if ("folder" in d) {
        if (d.folder === folder) return;
        await madeFoldersApi.move(d.folder, folder);
        if (folder) toggle(folder, true);
      } else {
        const ids = (await targetsOf(d)).map((t) => t.id);
        if (ids.length) await madeFoldersApi.put(ids, folder);
      }
      await refresh();
    } catch (e) {
      fail(folder ? "Could not file this there" : "Could not take this out")(e);
    }
  }

  async function dropOnAction(d: MadeDrag, action: ExtItemAction) {
    setOver(null);
    try {
      const targets = await targetsOf(d);
      setAsking({ action, targets, folder: "folder" in d ? d.folder : undefined });
    } catch (e) {
      fail(`Could not ${action.label.toLowerCase()}`)(e);
    }
  }

  // a POINTER drag (made-drag: results, a folder, a run) dropped on a place —
  // the same as an HTML5 drop there; and the place under it lights up
  const drag = useMadeDrag();
  const overKey = drag?.over ?? over;
  useMadeDrops(useCallback((key: string, d: MadeDrag | StepDrag) => {
    // a Studio step is no result: it files into nothing
    if ("step" in d) return;
    if (key === "none") return void fileInto(d, null);
    if (key.startsWith("x:")) {
      const a = actions.find((x) => `x:${x.id}` === key);
      return a ? void dropOnAction(d, a) : undefined;
    }
    if ((data?.folders ?? []).some((f) => f.id === key)) void fileInto(d, key);
    // fileInto / dropOnAction read only state setters and props
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [actions, data?.folders]));

  const dropProps = (key: string, onDrop: (d: MadeDrag) => void) => ({
    "data-made-drop": key,
    onDragOver: (e: React.DragEvent) => {
      if (!isMadeDrag(e)) return;
      e.preventDefault();
      e.stopPropagation();
      setOver(key);
    },
    onDragLeave: (e: React.DragEvent) => {
      if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setOver((o) => (o === key ? null : o));
    },
    onDrop: (e: React.DragEvent) => {
      e.preventDefault();
      e.stopPropagation();
      const d = readDrag(e);
      setOver(null);
      if (d) onDrop(d);
    },
  });

  const viewIs = (v: MadeView) =>
    view.kind === v.kind
    && (v.kind !== "folder" || (view.kind === "folder" && view.id === v.id))
    && (v.kind !== "run" || (view.kind === "run" && view.key === v.key));

  const rowProps = { byParent, metas, expanded, over: overKey, renaming, viewIs, onView, toggle, newFolder,
    remove: removeLater, setRenaming, refresh, fail, dropProps, fileInto };

  return (
    <nav ref={coFoldersRef} aria-label="Folders" className="space-y-[var(--sh-s-12)]">
      <div>
        <DropRow icon={<Layers />} label="All" count={data?.all}
          active={viewIs({ kind: "all" })} onClick={() => onView({ kind: "all" })} />
        <DropRow icon={<Inbox />} label="No folder" count={data?.none}
          active={viewIs({ kind: "none" })} onClick={() => onView({ kind: "none" })}
          over={overKey === "none"} title="Drop here to take results out of their folder"
          {...dropProps("none", (d) => void fileInto(d, null))} />
      </div>

      {/* at the top: in reach while dragging, however long the tree grows */}
      {actions.length > 0 && (
        <div>
          {actions.map((a) => (
            <DropRow key={a.id} icon={<FolderX />} label={a.label}
              title={`Drop results, a folder or a run here: ${a.title}`} dashed
              over={overKey === `x:${a.id}`}
              {...dropProps(`x:${a.id}`, (d) => void dropOnAction(d, a))} />
          ))}
        </div>
      )}

      <div>
        <TreeLabel end={(
          <>
            {onSort && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <button type="button" title={`Sort: ${FOLDER_SORTS.find((x) => x.id === sort)?.label ?? ""}`}
                    aria-label="Sort the folders"
                    className="flex h-[var(--sh-s-24)] shrink-0 items-center gap-[var(--sh-s-4)] whitespace-nowrap rounded-sm px-[var(--sh-s-4)] text-3xs text-tertiary hover:bg-surface-elevated hover:text-fg">
                    <ArrowDownUp className="size-[var(--sh-s-12)]" aria-hidden="true" />
                    {FOLDER_SORTS.find((x) => x.id === sort)?.short}
                  </button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  <DropdownMenuLabel>Sort the folders</DropdownMenuLabel>
                  <DropdownMenuRadioGroup value={sort} onValueChange={(v) => onSort(v as FolderSort)}>
                    {FOLDER_SORTS.map((o) => (
                      <DropdownMenuRadioItem key={o.id} value={o.id}>{o.label}</DropdownMenuRadioItem>
                    ))}
                  </DropdownMenuRadioGroup>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
            <button type="button" onClick={() => void newFolder(null)} title="New folder"
              aria-label="New folder"
              className="flex size-[var(--sh-s-24)] items-center justify-center rounded-sm text-tertiary hover:bg-surface-elevated hover:text-fg">
              <FolderPlus className="size-[14px]" />
            </button>
          </>
        )} open={!folded.has("folders")} onToggle={() => fold("folders")}>Folders</TreeLabel>
        {folded.has("folders") ? null : (byParent.get(null) ?? []).length === 0 ? (
          <p className="px-[var(--sh-s-4)] text-2xs text-fg-muted">No folders yet. Make one, then drag results onto it.</p>
        ) : (
          (byParent.get(null) ?? []).map((f) => <FolderRow key={f.id} folder={f} depth={0} {...rowProps} />)
        )}
      </div>

      {!!data?.runs?.length && (
        <div ref={coRunsRef} data-okuro-members="button">
          <TreeLabel open={!folded.has("runs")} onToggle={() => fold("runs")}
            end={!folded.has("runs") && data.runs.length > RUNS_SHOWN ? (
            <button type="button" onClick={() => setAllRuns((a) => !a)}
              className="flex h-[var(--sh-s-24)] shrink-0 items-center whitespace-nowrap rounded-sm px-[var(--sh-s-4)] text-3xs text-tertiary hover:bg-surface-elevated hover:text-fg">
              {allRuns ? `Newest ${RUNS_SHOWN}` : `Show all ${data.runs.length}`}
            </button>
          ) : undefined}>Runs</TreeLabel>
          {!folded.has("runs") && (allRuns ? data.runs : data.runs.slice(0, RUNS_SHOWN)).map((r) => (
            <RunRow key={r.key} run={r} active={viewIs({ kind: "run", key: r.key })}
              onPick={() => onView({ kind: "run", key: r.key })} />
          ))}
        </div>
      )}

      {asking && (
        <ItemActionDialog action={asking.action} targets={asking.targets} folder={asking.folder}
          onClose={() => setAsking(null)}
          onDone={async (done) => {
            if (!asking.folder) return;
            // the extension moved the folder itself (folder_path); else a
            // folder whose results all went through leaves with its subfolders
            if (!asking.action.folder_path && done.length === asking.targets.length) {
              await madeFoldersApi.remove(asking.folder, true).catch(() => undefined);
            }
          }} />
      )}
    </nav>
  );
}

type RowProps = {
  byParent: Map<string | null, MadeFolder[]>;
  metas: Map<string, { title: string; date: string | null }>;
  expanded: Set<string>;
  over: string | null;
  renaming: string | null;
  viewIs: (v: MadeView) => boolean;
  onView: (v: MadeView) => void;
  toggle: (id: string, open?: boolean) => void;
  newFolder: (parent: string | null) => Promise<void>;
  remove: (f: MadeFolder, title: string) => void;
  setRenaming: (id: string | null) => void;
  refresh: () => Promise<void>;
  fail: (what: string) => (e: unknown) => void;
  dropProps: (key: string, onDrop: (d: MadeDrag) => void) => Record<string, unknown>;
  fileInto: (d: MadeDrag, folder: string | null) => Promise<void>;
};

function FolderRow({ folder, depth, ...p }: { folder: MadeFolder; depth: number } & RowProps) {
  const children = p.byParent.get(folder.id) ?? [];
  const open = p.expanded.has(folder.id);
  const active = p.viewIs({ kind: "folder", id: folder.id });
  const renaming = p.renaming === folder.id;
  const [draft, setDraft] = useState(folder.name);
  const meta = p.metas.get(folder.id);
  const title = meta?.title ?? folder.name;
  const total = folder.total ?? folder.count;

  async function commit() {
    p.setRenaming(null);
    const name = draft.trim();
    if (!name || name === folder.name) {
      setDraft(folder.name);
      return;
    }
    try {
      await madeFoldersApi.rename(folder.id, name);
      await p.refresh();
    } catch (e) {
      setDraft(folder.name);
      p.fail("Could not rename the folder")(e);
    }
  }

  const startRename = () => { setDraft(folder.name); p.setRenaming(folder.id); };
  const show = () => p.onView({ kind: "folder", id: folder.id });
  // CO-PRESENCE: a folder's functions are members of Made's Dock while it is at the folder
  const member = "ui:produce.made-actions";
  const pick = useDockPick();
  const el = useDockElement(`folder:${folder.id}`, renaming ? null : { items: [
    { id: "el:subfolder", icon: FolderPlus, member, label: `New folder in ${title}`,
      onSelect: () => { pick?.clear("New subfolder"); void p.newFolder(folder.id); } },
    { id: "el:rename", icon: Pencil, member, label: `Rename ${title}`,
      onSelect: () => { pick?.clear("Rename"); startRename(); } },
    { id: "el:delete", icon: Trash2, member, label: `Delete ${title} (its results go to the folder above)`,
      onSelect: () => { pick?.clear("Delete"); p.remove(folder, title); } },
    { id: "el:show", icon: Eye, member, primary: true, label: `Show ${title}`, disabled: active,
      onSelect: () => { pick?.clear("Show"); show(); } },
    // a named group: the tree row holds its own expand and pick buttons, which a widget role would swallow
  ] }, { shape: "group", label: title });
  return (
    <>
      <TreeRow
        {...el}
        depth={depth}
        expanded={children.length > 0 ? open : undefined}
        onExpand={() => p.toggle(folder.id)}
        toggleLabel={open ? `Collapse ${title}` : `Expand ${title}`}
        icon={open || active ? <FolderOpen /> : <FolderClosed />}
        active={active}
        over={p.over === folder.id}
        onPointerDown={(e) => {
          if (!renaming) pressToDrag(e, () => ({ what: { folder: folder.id }, label: title }));
        }}
        {...p.dropProps(folder.id, (d) => void p.fileInto(d, folder.id))}
        title={`${folder.name}${total ? ` · ${total} ${total === 1 ? "result" : "results"}` : ""}${
          total !== folder.count ? ` (${folder.count} in it)` : ""} — double-click to rename`}
        onPick={renaming ? undefined : show}
        onRename={startRename}
        label={renaming ? (
          <input
            autoFocus
            aria-label="Folder name"
            onFocus={(e) => e.currentTarget.select()}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onBlur={() => void commit()}
            onKeyDown={(e) => {
              if (e.key === "Enter") void commit();
              if (e.key === "Escape") {
                setDraft(folder.name);
                p.setRenaming(null);
              }
            }}
            className="h-[calc(var(--sh-s-24)-var(--sh-s-4))] w-full rounded-sm border border-border bg-surface px-[var(--sh-s-4)] text-2xs text-fg outline-none focus:border-accent"
          />
        ) : title}
        meta={renaming ? null : (
          <span className="flex items-baseline gap-[var(--sh-s-8)]">
            {meta?.date && <span>{meta.date}</span>}
            {/* a fixed 3-digit column: every date ends at the same x */}
            <span className="min-w-[3ch] text-right">{total > 0 ? total : ""}</span>
          </span>
        )}
      />
      {open && children.map((c) => <FolderRow key={c.id} folder={c} depth={depth + 1} {...p} />)}
    </>
  );
}

/** One run in the list: its neutral name, its day quiet on the right, how
 *  many results; a click shows it, a drag files all of its results. */
function RunRow({ run, active, onPick }: { run: MadeRunEntry; active: boolean; onPick: () => void }) {
  const day = runDay(run.latest);
  return (
    <TreeRow icon={<Sparkles />} label={run.name} active={active} onPick={onPick}
      title={`${run.name} · ${run.count} results — drag to file them all`}
      onPointerDown={(e) => pressToDrag(e, () => ({ what: { run: run.key }, label: run.name }))}
      meta={(
        <span className="flex items-baseline gap-[var(--sh-s-8)]">
          {day && <span>{day}</span>}
          <span className="min-w-[3ch] text-right">{run.count}</span>
        </span>
      )} />
  );
}

/** One fixed row of the tree: All, No folder, an extension's
 *  drop place — on the same geometry as a folder (components/ui/tree-row),
 *  its icon in the folders' column. Clickable when it is a view, a drop
 *  target when given drop handlers, draggable when given a drag start. */
function DropRow({
  icon,
  label,
  count,
  active,
  over,
  dashed,
  title,
  onClick,
  ...rest
}: {
  icon: React.ReactNode;
  label: string;
  count?: number;
  active?: boolean;
  over?: boolean;
  dashed?: boolean;
  title?: string;
  onClick?: () => void;
} & React.HTMLAttributes<HTMLDivElement> & { draggable?: boolean }) {
  return (
    <TreeRow {...rest} title={title ?? label} icon={icon} label={label} active={active} over={over}
      dashed={dashed} onPick={onClick} className={dashed ? "text-fg-muted" : undefined}
      meta={count !== undefined && count > 0 ? count : null} />
  );
}
