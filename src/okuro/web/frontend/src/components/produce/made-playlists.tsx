// <!-- AGENT_HEADER
// role: code
// purpose: Made PLAYLISTS, the part the owner touches before pressing Play:
//   AddToPlaylist (the selection bar's menu — the clips among the selected
//   results go to a playlist, or to a new one; what is not a clip is skipped
//   and said) and PlaylistsDialog (every playlist of the scope the page runs
//   in: make one, rename it, put its clips in order with ▲ ▼, take one out,
//   delete the list — and Play it, or play from one clip). The lists are
//   server-side and per scope (lib/made-playlist): in an isolated scope the
//   dialog lists, saves and plays that scope's own and none of okuro's.
//   Playing closes the dialog (a modal dialog would hold the focus and clicks
//   the full-screen player needs) and hands the list to the page
//   (made-playlist-player). The dialog hosts its own Dock (element mode, owner
//   2026-11-27, Q4): a clip of the list is an element — a click picks it and
//   the Dock at it holds Move up · Move down · Take out (Undo; saved when its
//   message ends) · Play from here; the clip rows carry no buttons.
// index: AddToPlaylist | PlaylistsDialog | PlaylistEditor | ClipLine
// AGENT_HEADER_END -->
import { useCallback, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowDown, ArrowUp, ListPlus, ListVideo, Play, Trash2, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogTitle } from "@/components/ui/dialog";
import {
  DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { EmptyState } from "@/components/ui/empty-state";
import { Input } from "@/components/ui/input";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { cn } from "@/lib/utils";
import { moveItem, PLAYLIST_KEY, playlistApi, removeAt, type Playlist } from "@/lib/made-playlist";
import { MadeThumb } from "./made-thumb";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { DOCK, DOCK_LIST } from "@/components/ui/dock";
import { DockSurface, useDockElement, useHeldBack } from "./produce-dock";

const clips = (n: number) => `${n} ${n === 1 ? "clip" : "clips"}`;

/** "Added 3 clips to Reel (2 were not clips or already in it)". */
function addedWords(name: string, added: number, skipped: number): string {
  const rest = skipped ? ` (${skipped} ${skipped === 1 ? "was" : "were"} not a clip or already in it)` : "";
  return added ? `Added ${clips(added)} to ${name}${rest}` : `Nothing to add to ${name}${rest}`;
}

/** The selection bar's "Add to playlist": an existing playlist, or a new one. */
export function AddToPlaylist({ ids, onDone }: { ids: string[]; onDone: () => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [naming, setNaming] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  // asked when the menu opens, not for every selection
  const listQ = useQuery({ queryKey: PLAYLIST_KEY.all, queryFn: playlistApi.list, enabled: open });
  const lists = listQ.data?.playlists ?? [];

  async function addTo(id: string, name: string) {
    try {
      const { added, skipped } = await playlistApi.add(id, ids);
      toast(addedWords(name, added, skipped));
      await qc.invalidateQueries({ queryKey: ["made", "playlist"] });
      await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.all });
      onDone();
    } catch (e) {
      toastError("Could not add these to the playlist", e);
    }
  }
  async function createWith() {
    const name = (naming ?? "").trim();
    if (!name || busy) return;
    setBusy(true);
    try {
      const made = await playlistApi.create(name);
      const { added, skipped } = await playlistApi.add(made.id, ids);
      toast(addedWords(made.name, added, skipped));
      await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.all });
      setNaming(null);
      onDone();
    } catch (e) {
      toastError("Could not make the playlist", e);
    } finally {
      setBusy(false);
    }
  }

  // CO-PRESENCE: "Add to playlist" in the selection bar, and its naming form
  const { ref: coAddRef } = useCopresenceTarget("ui:produce.add-to-playlist", "Add to playlist");
  return (
    <>
      <DropdownMenu open={open} onOpenChange={setOpen}>
        <DropdownMenuTrigger asChild>
          <Button ref={coAddRef} variant="outline" size="xs">
            <ListPlus aria-hidden="true" />
            Add to playlist
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start">
          {lists.map((p) => (
            <DropdownMenuItem key={p.id} onClick={() => void addTo(p.id, p.name)}>
              <span className="min-w-0 flex-1 truncate">{p.name}</span>
              <span className="shrink-0 text-3xs tabular-nums text-fg-muted">{p.count}</span>
            </DropdownMenuItem>
          ))}
          {lists.length > 0 && <DropdownMenuSeparator />}
          <DropdownMenuItem onClick={() => setNaming("")}>New playlist…</DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
      <Dialog open={naming !== null} onOpenChange={(o) => { if (!o && !busy) setNaming(null); }}>
        <DialogContent>
          <DialogTitle>New playlist</DialogTitle>
          <DialogDescription>
            The clips among the {ids.length} selected go into it, in the order you picked them.
          </DialogDescription>
          <form className="contents" onSubmit={(e) => { e.preventDefault(); void createWith(); }}>
            <Input data-okuro-member="ui:produce.add-to-playlist" autoFocus value={naming ?? ""} placeholder="Name" aria-label="Playlist name"
              onChange={(e) => setNaming(e.target.value)} />
            <DialogFooter>
              <Button data-okuro-member="ui:produce.add-to-playlist" type="button" variant="outline" disabled={busy} onClick={() => setNaming(null)}>Cancel</Button>
              <Button data-okuro-member="ui:produce.add-to-playlist" type="submit" disabled={busy || !(naming ?? "").trim()}>
                {busy ? "Making…" : "Make playlist"}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}

/** Every playlist of this scope, to make, order and play. */
export function PlaylistsDialog({ open, onClose, onPlay }: {
  open: boolean;
  onClose: () => void;
  /** play `playlist` from clip `start` (the dialog closes) */
  onPlay: (playlist: Playlist, start?: number) => void;
}) {
  const qc = useQueryClient();
  const listQ = useQuery({ queryKey: PLAYLIST_KEY.all, queryFn: playlistApi.list, enabled: open });
  const [picked, setPicked] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const lists = listQ.data?.playlists ?? [];
  const current = lists.find((p) => p.id === picked) ?? lists[0] ?? null;

  async function create() {
    const n = name.trim();
    if (!n || busy) return;
    setBusy(true);
    try {
      const made = await playlistApi.create(n);
      setName("");
      setPicked(made.id);
      await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.all });
    } catch (e) {
      toastError("Could not make the playlist", e);
    } finally {
      setBusy(false);
    }
  }

  // CO-PRESENCE: the playlists dialog — pick, make, edit and play a playlist; its Dock
  const { ref: coPlaylistsRef } = useCopresenceTarget("ui:produce.playlists", "Playlists");
  const { ref: coClipDockRef } = useCopresenceTarget("ui:produce.playlist-dock", "A clip's functions");
  const contentRef = useRef<HTMLDivElement | null>(null);
  const setContent = useCallback((el: HTMLDivElement | null) => {
    contentRef.current = el;
    return coPlaylistsRef(el);
  }, [coPlaylistsRef]);
  return (
    <Dialog open={open} onOpenChange={(o) => { if (!o) onClose(); }}>
      <DialogContent ref={setContent} data-okuro-members="button, input" className="max-w-3xl"
        style={{ paddingBottom: DOCK.BAR + DOCK.EDGE }}>
        <DockSurface boxRef={contentRef} id="playlist" label="Clip tools" rootRef={coClipDockRef}>
        <DialogTitle>Playlists</DialogTitle>
        <DialogDescription>
          Clips that play full screen, one after another, again and again. Select clips in Made and
          choose Add to playlist.
        </DialogDescription>
        <div className="grid gap-4 md:grid-cols-[16rem_minmax(0,1fr)]">
          <div className="space-y-2">
            <ul className="space-y-1" aria-label="Playlists">
              {lists.map((p) => (
                <li key={p.id}>
                  <button type="button" aria-current={p.id === current?.id}
                    onClick={() => setPicked(p.id)}
                    className={cn("flex w-full items-center gap-2 rounded-md px-2 py-1 text-left text-xs hover:bg-surface-subtle",
                      p.id === current?.id ? "bg-surface-subtle font-medium text-fg" : "text-fg-muted")}>
                    <ListVideo className="size-3 shrink-0" aria-hidden="true" />
                    <span className="min-w-0 flex-1 truncate">{p.name}</span>
                    <span className="shrink-0 text-3xs tabular-nums">{p.count}</span>
                  </button>
                </li>
              ))}
            </ul>
            <form className="space-y-1" onSubmit={(e) => { e.preventDefault(); void create(); }}>
              <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Name of a new playlist"
                aria-label="New playlist name" className="h-8 text-xs md:text-xs" />
              <Button type="submit" variant="outline" size="sm" className="w-full" disabled={busy || !name.trim()}>
                Make playlist
              </Button>
            </form>
          </div>
          <div className="min-w-0">
            {listQ.isError ? (
              <p className="text-sm text-warning" role="alert">Could not read the playlists — {listQ.error.message}</p>
            ) : current ? (
              <PlaylistEditor key={current.id} id={current.id} onPlay={onPlay}
                onGone={() => setPicked(null)} />
            ) : (
              <EmptyState title="No playlists yet"
                description="Make one here, or select clips in Made and choose Add to playlist." />
            )}
          </div>
        </div>
        </DockSurface>
      </DialogContent>
    </Dialog>
  );
}

/** One playlist: its name, Play, its clips in order, delete. */
function PlaylistEditor({ id, onPlay, onGone }: {
  id: string;
  onPlay: (playlist: Playlist, start?: number) => void;
  onGone: () => void;
}) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: PLAYLIST_KEY.one(id), queryFn: () => playlistApi.get(id) });
  const [draft, setDraft] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [sure, setSure] = useState(false);
  const p = q.data;
  // a clip taken out with its Undo still open: off the list at once, saved when its message ends
  const holdBack = useHeldBack();
  const [out, setOut] = useState<ReadonlySet<number>>(new Set());
  const shownItems = (p?.items ?? []).map((it, i) => ({ it, i })).filter(({ i }) => !out.has(i));

  const refresh = async (next?: Playlist) => {
    if (next) qc.setQueryData(PLAYLIST_KEY.one(id), next);
    await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.all });
  };
  async function save(items: Playlist["items"]) {
    if (!p || busy) return;
    setBusy(true);
    try {
      await refresh(await playlistApi.save(id, items.map((i) => i.id)));
    } catch (e) {
      toastError("Could not save the order", e);
      await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.one(id) });
    } finally {
      setBusy(false);
    }
  }
  async function rename() {
    const n = (draft ?? "").trim();
    setDraft(null);
    if (!p || !n || n === p.name) return;
    try {
      await refresh(await playlistApi.rename(id, n));
    } catch (e) {
      toastError("Could not rename the playlist", e);
    }
  }
  async function remove() {
    if (busy) return;
    setBusy(true);
    try {
      await playlistApi.remove(id);
      qc.removeQueries({ queryKey: PLAYLIST_KEY.one(id) });
      await qc.invalidateQueries({ queryKey: PLAYLIST_KEY.all });
      onGone();
    } catch (e) {
      toastError("Could not delete the playlist", e);
      setBusy(false);
    }
  }

  if (q.isError) return <p className="text-sm text-warning" role="alert">Could not read this playlist — {q.error.message}</p>;
  if (!p) return <div className="h-24 animate-pulse rounded-md border border-border-subtle bg-surface-elevated" />;
  return (
    // its controls are members of the playlists dialog it is shown in
    <div className="space-y-3" data-okuro-member="ui:produce.playlists">
      <div className="flex flex-wrap items-center gap-2">
        <Input value={draft ?? p.name} aria-label="Playlist name" className="h-8 min-w-0 flex-1 text-sm md:text-sm"
          onChange={(e) => setDraft(e.target.value)} onBlur={() => void rename()}
          onKeyDown={(e) => {
            if (e.key === "Enter") e.currentTarget.blur();
            if (e.key === "Escape") { setDraft(null); e.stopPropagation(); }
          }} />
        <Button size="sm" disabled={p.items.length === 0} onClick={() => onPlay(p, 0)}>
          <Play aria-hidden="true" /> Play
        </Button>
        {sure ? (
          <>
            <Button size="sm" variant="destructive" disabled={busy} onClick={() => void remove()}>Delete the playlist</Button>
            <Button size="sm" variant="outline" onClick={() => setSure(false)}>Keep</Button>
          </>
        ) : (
          <Button size="sm" variant="ghost" onClick={() => setSure(true)} aria-label="Delete this playlist">
            <Trash2 aria-hidden="true" />
          </Button>
        )}
      </div>
      <p className="text-xs text-fg-muted">
        {p.items.length === 0 ? "No clips yet — select clips in Made and choose Add to playlist."
          : `${clips(p.items.length)} · plays in this order and starts again after the last`}
      </p>
      <ol className="max-h-[50vh] space-y-1 overflow-y-auto" {...DOCK_LIST("Clips in play order")}>
        {shownItems.map(({ it, i }, at) => (
          <ClipLine key={`${it.id}-${i}`} name={it.name} n={at + 1} item={it} busy={busy}
            first={at === 0} last={at === shownItems.length - 1}
            onPlay={() => onPlay(p, i)}
            onUp={() => void save(moveItem(p.items, i, i - 1))}
            onDown={() => void save(moveItem(p.items, i, i + 1))}
            onOut={() => holdBack(`out:${id}:${i}:${it.id}`, `Took ${it.name} out of ${p.name}`, {
              hide: () => setOut((o) => new Set(o).add(i)),
              show: () => setOut((o) => {
                const next = new Set(o);
                next.delete(i);
                return next;
              }),
              send: async () => {
                await save(removeAt(p.items, i));
                setOut(new Set());
              },
            })} />
        ))}
      </ol>
    </div>
  );
}

/** One clip of the list, in play order: an element of the dialog's Dock — Move up · Move down ·
 *  Take out · Play from here (primary). */
function ClipLine({ name, n, item, busy, first, last, onPlay, onUp, onDown, onOut }: {
  name: string;
  n: number;
  item: Playlist["items"][number];
  busy: boolean;
  first: boolean;
  last: boolean;
  onPlay(): void;
  onUp(): void;
  onDown(): void;
  onOut(): void;
}) {
  const member = "ui:produce.playlist-dock";
  const el = useDockElement(`clip:${n}:${item.id}`, { items: [
    { id: "clip:up", icon: ArrowUp, member, disabled: busy || first, label: `Move ${name} up`, onSelect: onUp },
    { id: "clip:down", icon: ArrowDown, member, disabled: busy || last, label: `Move ${name} down`, onSelect: onDown },
    { id: "clip:out", icon: X, member, disabled: busy, label: `Take ${name} out`, onSelect: onOut },
    { id: "clip:play", icon: Play, member, primary: true, label: `Play from ${name}`, onSelect: onPlay },
  ] }, { shape: "option" });
  return (
    <li {...el} className="flex items-center gap-2 rounded-md border border-border-subtle p-1">
      <span className="w-5 shrink-0 text-right text-xs tabular-nums text-fg-muted">{n}</span>
      <div className="w-14 shrink-0"><MadeThumb item={item} px={56} /></div>
      <span className="min-w-0 flex-1 truncate text-xs text-fg" title={name}>{name}</span>
    </li>
  );
}
