import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { knowCorporaScope, usePublishViewContext } from "@/shell/chat/view-context";
import { coTargetRef, useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  RefreshCw,
  Loader2,
  Plus,
  Trash2,
  BookOpen,
  FolderOpen,
  Globe,
  CircleCheck,
  Search,
  FileText,
  Layers,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dock,
  dockRow,
  useDockSelection,
  useDockToast,
  type DockItem,
  type DockSelection,
} from "@/components/ui/dock";
import {
  ChangeSummary,
  SourceStatusBadge,
} from "@/components/sources/source-status";
import { EmptyState } from "@/components/ui/empty-state";
import { toast } from "@/components/ui/toast";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { formatAge } from "@/lib/format";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { PathPicker } from "@/components/ui/path-picker";
import { CorpusMediaPanel } from "@/components/corpora/corpus-media";
import { JobProgress } from "@/components/jobs/job-progress";
import type { AttachmentSummary, CaptionSummary, CorpusSyncAccepted } from "@/lib/corpus-media";
import { conflictJobId, splitJob, type Job, type JobHandle } from "@/lib/jobs-api";

/**
 * /corpora — make non-git document sources searchable.
 *
 * Paste a Confluence link or a folder path → okuro materializes it as markdown
 * under ~/.okuro/corpora/<workspace>/<name>, registers it as a project (→ cortex
 * root), and indexes it. Agents then query it with the ordinary cortex_* tools:
 * cortex_search(query, project="<workspace>__<name>"). There is no separate
 * wiki-search tool by design.
 *
 * Backend: /api/corpora/* (src/okuro/orchestrator/api/corpora.py).
 */

// ── Types ────────────────────────────────────────────────────────────

type SourceType = "confluence" | "local_folder";

type CorpusChange = {
  added: number;
  updated: number;
  unchanged: number;
  removed: number;
  failed: number;
  errors?: string[];
  cortex?: { indexed: boolean; files_seen?: number; files_indexed?: number };
  /** image captions this sync — see components/corpora/corpus-media.tsx */
  captions?: CaptionSummary;
  /** attachments ingested as files this sync */
  attachments?: AttachmentSummary;
};

type Corpus = {
  id: string;
  source_type: SourceType;
  source_ref: string;
  workspace: string;
  name: string;
  path: string;
  materialized: boolean;
  config: Record<string, unknown>;
  status: "pending" | "fetching" | "indexing" | "ready" | "error";
  project_id: string | null;
  item_count: number;
  error: string | null;
  last_change: CorpusChange | null;
  last_synced_at: string | null;
};

type Detected = {
  source_type: SourceType;
  config: Record<string, unknown>;
  suggested_name: string;
  label: string;
};

type AddPayload = {
  url: string;
  workspace: string;
  name?: string;
  token_key?: string;
  username?: string;
};

type SearchHit = {
  path: string;
  score: number;
  snippet: string;
  purpose: string | null;
};

// ── API ──────────────────────────────────────────────────────────────

const corporaApi = {
  list: () => api<Corpus[]>("/api/corpora"),
  detect: (url: string) =>
    api<Detected>("/api/corpora/detect", {
      method: "POST",
      body: JSON.stringify({ url }),
    }),
  add: (p: AddPayload) =>
    api<{ id: string; status: string; message: string }>("/api/corpora", {
      method: "POST",
      body: JSON.stringify(p),
    }),
  /** always a corpus_sync job (202) — poll it with useJob */
  sync: ({ id, full = false }: { id: string; full?: boolean }) =>
    api<CorpusSyncAccepted>(
      `/api/corpora/${encodeURIComponent(id)}/sync${full ? "?full=true" : ""}`,
      { method: "POST" },
    ),
  /** ONE corpus_sync job over `ids` (absent when every corpus was busy) */
  syncAll: (full = false) =>
    api<{ accepted: number; ids: string[]; message: string } & Partial<JobHandle>>(
      `/api/corpora/sync-all${full ? "?full=true" : ""}`,
      { method: "POST" },
    ),
  remove: (id: string, deleteFiles: boolean) =>
    api<Record<string, unknown>>(
      `/api/corpora/${encodeURIComponent(id)}?delete_files=${deleteFiles}`,
      { method: "DELETE" },
    ),
  search: (id: string, q: string) =>
    api<{ query: string; project: string; results: SearchHit[] }>(
      `/api/corpora/${encodeURIComponent(id)}/search?q=${encodeURIComponent(q)}&n=12`,
    ),
};

const BUSY = new Set(["pending", "fetching", "indexing"]);

const SOURCE_ICON: Record<SourceType, typeof Globe> = {
  confluence: Globe,
  local_folder: FolderOpen,
};

// ── Change summary + status badge: SHARED WITH REPOS ─────────────────
// The badge was byte-identical to `repos.tsx`'s. Q10 ruled option A (share the
// primitives, keep two leaves), so both live in
// `components/sources/source-status.tsx` and this file maps its own data in.

/** What the last sync moved. Silence on "nothing changed" would read as a
 *  failed sync, so an all-unchanged run says so explicitly — the rule now
 *  lives in the shared component, where both leaves inherit it. */
function CorpusChangeSummary({ change }: { change: CorpusChange | null }) {
  if (!change) return null;
  const parts: React.ReactNode[] = [];
  if (change.added > 0)
    parts.push(
      <span key="a" className="text-success">
        +{change.added}
      </span>,
    );
  if (change.updated > 0)
    parts.push(
      <span key="u" className="text-foreground">
        ~{change.updated}
      </span>,
    );
  if (change.removed > 0)
    parts.push(
      <span key="r" className="text-error">
        −{change.removed}
      </span>,
    );
  if (change.failed > 0)
    parts.push(
      <span key="x" className="text-warning" title={change.errors?.join("\n")}>
        {change.failed} failed
      </span>,
    );
  return (
    <ChangeSummary
      parts={parts}
      idleLabel={`up to date · ${change.unchanged} unchanged`}
    />
  );
}

// ── Page ─────────────────────────────────────────────────────────────

/** The section rail (CORPORA · FILES · …) is the KNOW/CORPORA mount's; this
 *  page's plate carries only its own two actions. */
export function CorporaPage() {
  const qc = useQueryClient();
  const [addOpen, setAddOpen] = useState(false);
  const [searching, setSearching] = useState<Corpus | null>(null);
  /** the corpus whose images-and-attachments panel is open */
  const [openId, setOpenId] = useState<string | null>(null);
  /** corpus id → the corpus_sync job it follows; `settled` once that job ended.
   *  sync-all is ONE job over several corpora, so they share an entry's job. */
  const [syncJobs, setSyncJobs] = useState<Record<string, JobHandle & { settled?: boolean }>>({});
  const follow = (ids: string[], job: JobHandle) =>
    setSyncJobs((cur) => ({ ...cur, ...Object.fromEntries(ids.map((id) => [id, { ...job }])) }));

  const { data: corpora = [], isLoading } = useQuery({
    queryKey: ["corpora"],
    queryFn: corporaApi.list,
    // Poll while any corpus is mid fetch/index so status flips to ready live.
    refetchInterval: (q) => {
      const rows = (q.state.data as Corpus[] | undefined) ?? [];
      return rows.some((c) => BUSY.has(c.status)) ? 2000 : false;
    },
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["corpora"] });

  // Chat side panel (D5): the corpus in focus (open panel or search) + the list.
  const focused = corpora.find((c) => c.id === (openId ?? searching?.id));
  usePublishViewContext(knowCorporaScope("corpora"), {
    mode: "librarian",
    focus: focused ? { kind: "corpus", id: focused.id, title: focused.name } : null,
    entities: corpora.map((c) => ({ kind: "corpus", id: c.id, title: c.name, rel: "listed" })),
  });

  /** A sync job ended: the corpus record is read again, so the row's change
   *  summary and the panel's last-sync rows show what it did. */
  const syncSettled = (job: Job) => {
    setSyncJobs((cur) =>
      Object.fromEntries(
        Object.entries(cur).map(([id, j]) => [id, j.job_id === job.id ? { ...j, settled: true } : j]),
      ),
    );
    void invalidate();
  };
  const syncRunning = (id: string) => !!syncJobs[id] && !syncJobs[id].settled;

  const addMut = useMutation({
    mutationFn: corporaApi.add,
    onSuccess: () => {
      toast.success("Fetch started — indexing in the background");
      setAddOpen(false);
      invalidate();
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "add failed"),
  });

  const syncMut = useMutation({
    mutationFn: corporaApi.sync,
    onSuccess: (r, vars) => {
      const started = splitJob(r);
      if (started.job) follow([vars.id], started.job);
      else toast.success(vars.full ? "Full re-fetch started" : "Sync started");
      invalidate();
    },
    onError: (e: unknown, vars) => {
      // already syncing: follow the running job instead of reporting an error
      const running = conflictJobId(e);
      if (running) return follow([vars.id], { job_id: running, label: `sync ${vars.id}` });
      toast.error(e instanceof Error ? e.message : "sync failed");
    },
  });

  const syncAllMut = useMutation({
    mutationFn: corporaApi.syncAll,
    onSuccess: (r, full) => {
      if (r.job_id) follow(r.ids, { ...r, job_id: r.job_id });
      const verb = full ? "Re-fetching" : "Syncing";
      toast.success(
        r.accepted > 0
          ? `${verb} ${r.accepted} ${r.accepted === 1 ? "corpus" : "corpora"}…`
          : "Nothing to sync — all corpora busy",
      );
      invalidate();
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "sync-all failed"),
  });

  // REMOVE WITH UNDO (owner 2026-11-27: destructive = an Undo toast, never a confirm): the corpus
  // leaves the list at once and the DELETE is sent when the Dock's toast is gone "ended"; a refused
  // DELETE brings it back and says so.
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const unhide = useCallback((ids: string[]) => setHidden((h) => {
    const next = new Set(h);
    ids.forEach((i) => next.delete(i));
    return next;
  }), []);
  const removeMut = useMutation({
    mutationFn: ({ id, deleteFiles }: { id: string; deleteFiles: boolean }) =>
      corporaApi.remove(id, deleteFiles),
    onSettled: async (_r, _e, v) => {
      await invalidate();
      unhide([v.id]);
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? `${e.message} — the corpus is back in the list` : "remove failed"),
  });

  const anyBusy = corpora.some((c) => BUSY.has(c.status));

  const grouped = useMemo(() => {
    const m = new Map<string, Corpus[]>();
    for (const c of corpora) {
      if (hidden.has(c.id)) continue;
      const arr = m.get(c.workspace) ?? [];
      arr.push(c);
      m.set(c.workspace, arr);
    }
    return [...m.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }, [corpora, hidden]);

  // CO-PRESENCE: the controls okuro can SHOW here (ui_point targets).
  const { ref: coSyncAllRef } = useCopresenceTarget("ui:corpora.sync-all", "Sync every corpus");
  const { ref: coAddRef } = useCopresenceTarget("ui:corpora.add", "Add a wiki or folder");

  /* ELEMENT MODE (owner 2026-11-27): a corpus row carries no icons of its own — a click picks it and
     the page's Dock comes under (or over) it with Search · Sync · Re-fetch · Remove · Images and
     attachments; Esc, a tap on empty space or the person's scroll send it away. The page has no home
     line (its tools are the plate's), so the Dock is drawn only while a row is picked. The open
     panel's own switches stay in the panel (they set the corpus, they are not its functions). */
  const pageRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(pageRef);
  const dockToast = useDockToast();
  const { ref: coCorpusActions } = useCopresenceTarget("ui:corpora.corpus-actions", "Corpus functions");
  const pending = useRef(new Map<string, () => void>());
  useEffect(() => {
    const waiting = pending.current;
    const flush = () => { for (const [k, send] of [...waiting]) { waiting.delete(k); send(); } };
    window.addEventListener("pagehide", flush);
    return () => {
      window.removeEventListener("pagehide", flush);
      flush();
    };
  }, []);
  const removeWithUndo = (c: Corpus, deleteFiles: boolean) => {
    setHidden((h) => new Set([...h, c.id]));
    if (openId === c.id) setOpenId(null);
    pending.current.set(c.id, () => removeMut.mutate({ id: c.id, deleteFiles }));
    dockToast(deleteFiles ? `Removed ${c.name} and okuro's copy` : `Removed ${c.name}`, {
      action: { label: "Undo", onClick: () => unhide([c.id]) },
      onGone: (how) => {
        const send = pending.current.get(c.id);
        pending.current.delete(c.id);
        if (how === "ended") send?.();
      },
    });
  };
  const picked = sel.selected?.key.startsWith("corpus:")
    ? corpora.find((c) => `corpus:${c.id}` === sel.selected!.key && !hidden.has(c.id))
    : undefined;
  const corpusItems = (c: Corpus): DockItem[] => {
    const busy = BUSY.has(c.status) || syncRunning(c.id) || syncMut.isPending;
    const m = "ui:corpora.corpus-actions";
    const panelOpen = openId === c.id;
    return [
      { id: "el:search", icon: Search, label: "Search this corpus", member: m, disabled: c.status !== "ready",
        onSelect: () => { sel.clear("Search"); setSearching(c); } },
      { id: "el:sync", icon: RefreshCw, label: "Sync — re-fetch only what changed at the source", member: m, disabled: busy,
        onSelect: () => { sel.clear("Sync"); syncMut.mutate({ id: c.id, full: false }); } },
      { id: "el:refetch", icon: Layers, label: "Full re-fetch — re-download every item and force a re-index", member: m,
        fold: true, disabled: busy, onSelect: () => { sel.clear("Re-fetch"); syncMut.mutate({ id: c.id, full: true }); } },
      { id: "el:remove", icon: Trash2, label: "Remove — Undo in the message", member: m, fold: true,
        // in place: nothing of the person's is copied, so there is nothing of okuro's to delete
        ...(c.materialized
          ? { open: () => ({ kind: "values" as const, closeOnAnswer: true, values: [
            { id: "keep", label: "Keep okuro's copy" },
            { id: "delete", label: "Delete okuro's copy" },
          ], onPick: (how: string) => { sel.clear("Remove"); removeWithUndo(c, how === "delete"); } }) }
          : { onSelect: () => { sel.clear("Remove"); removeWithUndo(c, false); } }) },
      // a toggle in place: the panel opens under the row, the pick stays
      { id: "el:panel", icon: panelOpen ? ChevronUp : ChevronDown, primary: true, member: m,
        label: panelOpen ? "Close images and attachments" : "Images and attachments — estimate, sync options, last sync",
        onSelect: () => setOpenId(panelOpen ? null : c.id) },
    ];
  };
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items: corpusItems(picked), onClear: (how) => sel.clear(how) }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coCorpusActions(el) : undefined), [coCorpusActions, showing]);

  /* THE TWO CHROME ACTIONS GO TO THE PLATE — the sketch's ADD slot and the
     leaf's one bulk action. */
  const header = useMemo(
    () => ({
      actions: (
        <>
          <Button
            ref={coSyncAllRef}
            variant="outline"
            className="gap-2"
            disabled={corpora.length === 0 || anyBusy || syncAllMut.isPending}
            onClick={() => syncAllMut.mutate(false)}
            title="Sync every corpus — only changed items are re-fetched"
          >
            <RefreshCw className={cn((anyBusy || syncAllMut.isPending) && "animate-spin")} />
            Sync all
          </Button>
          <Button ref={coAddRef} onClick={() => setAddOpen(true)} className="gap-2">
            <Plus /> Add corpus
          </Button>
        </>
      ),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [corpora.length, anyBusy, syncAllMut.isPending, coSyncAllRef, coAddRef],
  );
  useSectionTitle(header);

  return (
    /* R1 + R2 — the same two deletions as REPOS, its twin, and the same
       measurements: `p-6` was 27.6px inside the shell's ring and `max-w-5xl`
       (1024px) bound above a ~1050px pane. The two controls (Sync all, Add
       corpus) are on the PLATE as of A-1 step 3b — they were relocated into
       the first content block first, which was still under the plate. */
    // the page is the Dock's surface
    <div ref={pageRef} className="relative flex w-full flex-col gap-6">
      {/* SYNC-ALL AND ADD ARE ON THE PLATE NOW — see the memo above. The
          sentence stays as the block's lead. */}
      <p className="type-small text-fg-muted">
        Make wikis, docs, and folders searchable by agents.
      </p>

      {isLoading ? (
        <div className="flex justify-center py-16 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : corpora.length === 0 ? (
        <EmptyState
          icon={<BookOpen className="size-6" />}
          title="No corpora yet"
          description="Paste a Confluence link or a folder path to index it for agent search."
          action={
            <Button onClick={() => setAddOpen(true)} className="gap-2">
              <Plus className="size-4" /> Add your first corpus
            </Button>
          }
        />
      ) : (
        <div className="flex flex-col gap-8">
          {grouped.map(([ws, rows]) => (
            <section key={ws} className="flex flex-col gap-3">
              <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
                {ws}
              </h2>
              <div className="flex flex-col divide-y divide-border rounded-lg border border-border">
                {rows.map((c) => {
                  const Icon = SOURCE_ICON[c.source_type] ?? Globe;
                  const open = openId === c.id;
                  const sj = syncJobs[c.id];
                  return (
                    <div key={c.id} ref={coTargetRef(`corpus:${c.id}`)} className="flex flex-col">
                      {/* the row (not its open panel) is an element of the page's Dock */}
                      <div {...dockRow(`corpus:${c.id}`, { shape: "tile" })} className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-2">
                            <Icon className="size-4 shrink-0 text-fg-muted" />
                            <span className="truncate font-medium">{c.name}</span>
                            <SourceStatusBadge status={c.status} />
                            <CoMark entity={`corpus:${c.id}`} />
                            {!c.materialized && (
                              <span
                                className="case-label text-xs text-fg-muted"
                                title="Indexed in place — okuro did not copy your files"
                              >
                                in place
                              </span>
                            )}
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-3 text-xs text-fg-muted">
                            <span
                              className="inline-flex items-center gap-1"
                              title={c.source_ref}
                            >
                              <FileText className="size-3" />
                              {c.item_count} {c.item_count === 1 ? "item" : "items"}
                            </span>
                            {c.last_synced_at && (
                              <span
                                className="inline-flex items-center gap-1"
                                title={`Last synced ${c.last_synced_at} UTC`}
                              >
                                <RefreshCw className="size-3" />
                                {formatAge(c.last_synced_at)}
                              </span>
                            )}
                            <CorpusChangeSummary change={c.last_change} />
                            {c.status === "ready" && c.project_id && (
                              <span
                                className="font-mono text-fg-muted"
                                title="Query it with cortex_search(query, project=…)"
                              >
                                {c.project_id}
                              </span>
                            )}
                            {c.status === "error" && c.error && (
                              <span className="truncate text-error" title={c.error}>
                                {c.error}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                      {/* the sync job shows in the panel when it is open, under the row when not */}
                      {sj && !open && (
                        <JobProgress
                          jobId={sj.job_id}
                          label={sj.label}
                          onSettled={syncSettled}
                          className="border-t border-border-subtle px-4 py-2"
                        />
                      )}
                      {open && (
                        <CorpusMediaPanel
                          corpus={c}
                          busy={BUSY.has(c.status) || syncRunning(c.id)}
                          onSynced={invalidate}
                          job={sj}
                          onJob={(job) => follow([c.id], job)}
                          onJobSettled={syncSettled}
                        />
                      )}
                    </div>
                  );
                })}
              </div>
            </section>
          ))}
        </div>
      )}

      <AddCorpusDialog
        open={addOpen}
        onOpenChange={setAddOpen}
        submitting={addMut.isPending}
        onSubmit={(p) => addMut.mutate(p)}
      />

      <SearchDialog
        corpus={searching}
        onOpenChange={(o) => !o && setSearching(null)}
      />

      {/* THE PAGE'S DOCK — at the picked corpus only (the page's own tools are the plate's) */}
              <Dock id="corpora" label="Corpus functions" containerRef={pageRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </div>
  );
}

// ── Add dialog ───────────────────────────────────────────────────────

/**
 * One field carries the whole interaction: paste a link or a path.
 *
 * The url is resolved server-side (pure string parsing, no network) and the
 * result is echoed back before submit, so the user sees "Confluence space PS on
 * …" rather than discovering a wrong guess a minute later in a background
 * failure. Credentials only appear once a source that can need them is
 * detected — a folder never asks for a token.
 */
function AddCorpusDialog({
  open,
  onOpenChange,
  submitting,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  submitting: boolean;
  onSubmit: (p: AddPayload) => void;
}) {
  const [url, setUrl] = useState("");
  const [workspace, setWorkspace] = useState("default");
  const [name, setName] = useState("");
  const [nameTouched, setNameTouched] = useState(false);
  const [tokenKey, setTokenKey] = useState("");
  const [username, setUsername] = useState("");
  const [detected, setDetected] = useState<Detected | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  const [detecting, setDetecting] = useState(false);

  // Reset on close so a second open never inherits the previous source.
  useEffect(() => {
    if (!open) {
      setUrl("");
      setName("");
      setNameTouched(false);
      setTokenKey("");
      setUsername("");
      setDetected(null);
      setDetectError(null);
    }
  }, [open]);

  // Debounced detect. 400ms is long enough that typing a url does not fire a
  // request per character, short enough that the echo feels immediate.
  useEffect(() => {
    const u = url.trim();
    if (!u) {
      setDetected(null);
      setDetectError(null);
      return;
    }
    let cancelled = false;
    setDetecting(true);
    const t = setTimeout(() => {
      corporaApi
        .detect(u)
        .then((d) => {
          if (cancelled) return;
          setDetected(d);
          setDetectError(null);
          if (!nameTouched) setName(d.suggested_name);
        })
        .catch((e: unknown) => {
          if (cancelled) return;
          setDetected(null);
          setDetectError(e instanceof Error ? e.message : "not recognised");
        })
        .finally(() => !cancelled && setDetecting(false));
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(t);
      setDetecting(false);
    };
  }, [url, nameTouched]);

  const submit = () => {
    if (!url.trim() || !detected) return;
    onSubmit({
      url: url.trim(),
      workspace: workspace.trim() || "default",
      name: name.trim() || undefined,
      token_key: tokenKey.trim() || undefined,
      username: username.trim() || undefined,
    });
  };

  const field =
    "w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring";

  const needsCredentials = detected?.source_type === "confluence";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add corpus</DialogTitle>
          <DialogDescription>
            Paste a wiki link or a folder path. okuro indexes it and agents query
            it with the normal cortex tools.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-4 py-2">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">Link or folder path</span>
            {/* A link is typed or pasted; a folder can also be browsed. */}
            <PathPicker
              mode="directory"
              placeholder="https://site.atlassian.net/wiki/spaces/KEY  ·  ~/docs"
              value={url}
              onChange={setUrl}
              autoFocus
            />
            <span className="min-h-4 text-xs">
              {detecting ? (
                <span className="text-fg-muted">resolving…</span>
              ) : detected ? (
                <span className="inline-flex items-center gap-1 text-success">
                  <CircleCheck className="size-3" /> {detected.label}
                </span>
              ) : detectError && url.trim() ? (
                <span className="text-error">{detectError}</span>
              ) : null}
            </span>
          </label>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Name</span>
              <input
                className={field}
                placeholder="derived from the source"
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  setNameTouched(true);
                }}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Workspace</span>
              <input
                className={field}
                value={workspace}
                onChange={(e) => setWorkspace(e.target.value)}
              />
            </label>
          </div>

          {needsCredentials && (
            <div className="grid grid-cols-2 gap-3">
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-fg-muted">
                  Keyring token name{" "}
                  <span className="text-fg-muted">(private spaces only)</span>
                </span>
                <input
                  className={field}
                  placeholder="leave empty if public"
                  value={tokenKey}
                  onChange={(e) => setTokenKey(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-fg-muted">
                  Account email{" "}
                  <span className="text-fg-muted">(with token)</span>
                </span>
                <input
                  className={field}
                  placeholder="you@example.com"
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                />
              </label>
            </div>
          )}
        </div>

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            onClick={submit}
            disabled={submitting || !detected}
            className="gap-2"
          >
            {submitting && <Loader2 className="size-4 animate-spin" />}
            Fetch &amp; index
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ── Search dialog ────────────────────────────────────────────────────

/** Proves a corpus is queryable, against the same vectors cortex_search uses. */
function SearchDialog({
  corpus,
  onOpenChange,
}: {
  corpus: Corpus | null;
  onOpenChange: (o: boolean) => void;
}) {
  const [q, setQ] = useState("");
  const [submitted, setSubmitted] = useState("");

  useEffect(() => {
    if (!corpus) {
      setQ("");
      setSubmitted("");
    }
  }, [corpus]);

  const { data, isFetching } = useQuery({
    queryKey: ["corpus-search", corpus?.id, submitted],
    queryFn: () => corporaApi.search(corpus!.id, submitted),
    enabled: !!corpus && submitted.length > 0,
  });

  const field =
    "w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring";

  return (
    <Dialog open={!!corpus} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Search className="size-4" /> Search {corpus?.name}
          </DialogTitle>
          <DialogDescription>
            The same index agents reach via cortex_search(query, project=
            <span className="font-mono">{corpus?.project_id}</span>).
          </DialogDescription>
        </DialogHeader>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            setSubmitted(q.trim());
          }}
        >
          <input
            className={field}
            placeholder="What do you want to find?"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            autoFocus
          />
        </form>

        <div className="max-h-[55vh] overflow-y-auto">
          {isFetching ? (
            <div className="flex justify-center py-12 text-fg-muted">
              <Loader2 className="size-5 animate-spin" />
            </div>
          ) : !submitted ? (
            <p className="py-8 text-center text-sm text-fg-muted">
              Type a query and press Enter.
            </p>
          ) : !data || data.results.length === 0 ? (
            <p className="py-8 text-center text-sm text-fg-muted">
              No matches.
            </p>
          ) : (
            <ul className="flex flex-col gap-3 py-2">
              {data.results.map((r, i) => (
                <li key={`${r.path}-${i}`} className="flex flex-col gap-1">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="truncate text-xs font-medium" title={r.path}>
                      {r.path}
                    </span>
                    <span className="shrink-0 text-xs tabular-nums text-fg-muted">
                      {r.score.toFixed(2)}
                    </span>
                  </div>
                  <p className="line-clamp-3 text-xs text-fg-muted">
                    {r.snippet}
                  </p>
                </li>
              ))}
            </ul>
          )}
        </div>
      </DialogContent>
    </Dialog>
  );
}
