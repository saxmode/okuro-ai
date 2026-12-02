import { type DragEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  RefreshCw,
  Upload,
  Loader2,
  Plus,
  Trash2,
  GitBranch,
  Network,
  CircleAlert,
  CircleCheck,
  Sparkles,
  Boxes,
  Layers,
  Pencil,
  Search,
  GripVertical,
  ChevronUp,
  ChevronDown,
} from "lucide-react";
import { useNavigate } from "react-router";
import { Button } from "@/components/ui/button";
import {
  Dock,
  DOCK_GRID,
  dockRow,
  useDockSelection,
  useDockToast,
  type DockItem,
  type DockSelection,
} from "@/components/ui/dock";
import { Badge } from "@/components/ui/badge";
import {
  ChangeSummary,
  SourceStatusBadge,
} from "@/components/sources/source-status";
import { EmptyState } from "@/components/ui/empty-state";
import { Progress } from "@/components/ui/progress";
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
import { formatAge, parseApiDate } from "@/lib/format";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * /repos — clone and manage repositories for AI code work.
 *
 * Clone a remote repo → okuro stores it under ~/.okuro/repos/<workspace>/<name>,
 * registers it as a project (→ cortex root), and code-graph ingests it so agents
 * can query it via cortex_* and kg_* tools. Browse jumps to the /knowledge graph
 * scoped to the repo's project.
 *
 * Backend: /api/repos/* (src/okuro/orchestrator/api/repos.py).
 */

// ── Types ────────────────────────────────────────────────────────────

/** Retrieval depth (managed_repos.tier). Not the edition: air/advanced/pro
 *  name the edition only (cortex/tier_policy.py owns this vocabulary). */
type Tier = "graph" | "semantic";

/** The one Sync all / Re-tier all batch the server runs (GET /sync-all/status). */
type BatchStatus = {
  running: boolean;
  full?: boolean;
  total?: number;
  done?: number;
  ok?: number;
  current?: string | null;
  failed?: { id: string; error: string }[];
  finished_at?: string | null;
};

type Repo = {
  id: string;
  url: string;
  /** Storage workspace — part of the id and clone dir; never changes. */
  workspace: string;
  display_workspace?: string | null;
  name: string;
  path: string;
  tier: Tier;
  status: "pending" | "cloning" | "indexing" | "ready" | "error";
  last_indexed_sha: string | null;
  error: string | null;
  default_branch: string | null;
  project_id: string | null;
  // Credential reference, not a secret: token_key names a keyring entry, and the
  // two usernames are account ids. Both are returned by RepoOut and edited in
  // EditRepoDialog — they were missing here, which `tsc -b` caught and
  // `tsc --noEmit` did not.
  token_key: string | null;
  username: string | null;
  pr_username: string | null;
  last_synced_at: string | null;
  last_change: RepoChange | null;
  created_at: string | null;
  updated_at: string | null;
};

type RepoChange = {
  prev_sha: string | null;
  new_sha: string | null;
  commits: number;
  files: number;
  insertions: number;
  deletions: number;
};

type AddPayload = {
  url: string;
  workspace: string;
  tier: Tier;
  name?: string;
  token_key?: string;
  username?: string;
  pr_username?: string;
};

type UpdatePayload = {
  url?: string;
  tier?: Tier;
  default_branch?: string;
  token_key?: string | null;
  username?: string | null;
  pr_username?: string | null;
  display_workspace?: string;
  verify?: boolean;
  force?: boolean;
};

/** A display group on this page (repos.workspaces) — not the storage
 *  workspace, which stays part of the repo id and clone dir. */
type Workspace = { name: string; position: number; repo_count: number };

/** /repos workspace the repo shows in; older rows fall back to storage. */
const shownIn = (r: Repo) => r.display_workspace ?? r.workspace;

/** What the backend proves before it writes a credential. */
type VerifyResult = {
  git: { ok: boolean; detail: string };
  rest?: { ok: boolean; detail: string };
};

type UpdateResult = {
  id: string;
  updated: Record<string, unknown>;
  verified: VerifyResult | null;
  status: string;
  refused?: string;
  /** Set when the depth moved to graph: that repo's embeddings were deleted. */
  vectors_dropped?: number;
};

/** One repo's answer to a (multi-)edit — a result, or the request's error. */
type EditOutcome = { id: string; result?: UpdateResult; error?: string };

type DiscoveredRepo = {
  name: string;
  full_name: string;
  url: string;
  default_branch: string | null;
  updated_on: string | null;
  private: boolean | null;
  language: string | null;
  description: string | null;
  host: string;
  managed: boolean;
  repo_id: string | null;
  managed_status: string | null;
  last_synced_at: string | null;
  token_key: string | null;
  username: string | null;
  pr_username: string | null;
};

type DiscoverResult = {
  sources: { host: string | null; workspace: string | null; token_key: string | null }[];
  repos: DiscoveredRepo[];
  managed: number;
  new: number;
  errors: { host: string; workspace: string | null; token_key: string | null; detail: string }[];
};

type GodNode = {
  node: string;
  degree: number;
  in: number;
  out: number;
  layer: string | null;
};

type Insights = {
  project: string;
  god_nodes: GodNode[];
  communities: { community: string; files: number }[];
  community_count: number;
};

// ── API ──────────────────────────────────────────────────────────────

const reposApi = {
  list: () => api<Repo[]>("/api/repos"),
  add: (p: AddPayload) =>
    api<{ id: string; status: string; message: string }>("/api/repos", {
      method: "POST",
      body: JSON.stringify(p),
    }),
  sync: ({ id, full = false }: { id: string; full?: boolean }) =>
    api<{ id: string; status: string }>(
      `/api/repos/${encodeURIComponent(id)}/sync${full ? "?full=true" : ""}`,
      { method: "POST" },
    ),
  syncAll: (full = false) =>
    api<{ accepted: number; ids: string[]; message: string }>(
      `/api/repos/sync-all${full ? "?full=true" : ""}`,
      { method: "POST" },
    ),
  batchStatus: () => api<BatchStatus>("/api/repos/sync-all/status"),
  push: (id: string) =>
    api<{
      id: string;
      source_branch: string | null;
      dest_branch: string;
      pushed: boolean;
      up_to_date: boolean;
      pr_status: "opened" | "failed" | "skipped";
      pr_url: string | null;
      pr_error: string | null;
      detail: string;
    }>(`/api/repos/${encodeURIComponent(id)}/push`, { method: "POST" }),
  remove: (id: string, deleteFiles: boolean) =>
    api<Record<string, unknown>>(
      `/api/repos/${encodeURIComponent(id)}?delete_files=${deleteFiles}`,
      { method: "DELETE" },
    ),
  update: ({ id, ...body }: UpdatePayload & { id: string }) =>
    api<UpdateResult>(`/api/repos/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  workspaces: () => api<Workspace[]>("/api/repos/workspaces"),
  createWorkspace: (name: string) =>
    api<Workspace>("/api/repos/workspaces", { method: "POST", body: JSON.stringify({ name }) }),
  renameWorkspace: ({ from, to }: { from: string; to: string }) =>
    api<Workspace>(`/api/repos/workspaces/${encodeURIComponent(from)}`, {
      method: "PATCH",
      body: JSON.stringify({ name: to }),
    }),
  deleteWorkspace: (name: string) =>
    api<{ name: string; deleted: boolean }>(
      `/api/repos/workspaces/${encodeURIComponent(name)}`,
      { method: "DELETE" },
    ),
  reorderWorkspaces: (names: string[]) =>
    api<Workspace[]>("/api/repos/workspaces", { method: "PUT", body: JSON.stringify({ names }) }),
  discover: () => api<DiscoverResult>("/api/repos/discover/forge"),
  insights: (id: string) =>
    api<Insights>(`/api/repos/${encodeURIComponent(id)}/insights?top_n=15`),
};

const TIERS: { value: Tier; label: string; hint: string }[] = [
  { value: "graph", label: "Code graph", hint: "no model needed · tree-sitter graph + keyword search" },
  { value: "semantic", label: "Code graph + Semantic", hint: "adds local embeddings · needs an embedding model" },
];

const tierLabel = (tier: Tier) => TIERS.find((t) => t.value === tier)?.label ?? tier;

// Drag payloads. Distinct types so a dragged workspace never reads as repos
// (dragover can see the types, never the data).
const REPO_MIME = "application/x-okuro-repos";
const WS_MIME = "application/x-okuro-workspace";

/** ``list`` with the item at ``from`` moved to ``to`` — drop onto a workspace
 *  takes its slot, so the first and the last slot are both reachable. */
function moveItem<T>(list: T[], from: number, to: number): T[] {
  const next = [...list];
  const [item] = next.splice(from, 1);
  if (item !== undefined) next.splice(to, 0, item);
  return next;
}

const BUSY = new Set(["pending", "cloning", "indexing"]);

// Matches the backend's cortex annotation threshold (one nightly-sync cycle plus
// slack). Keep the two in step: a row the UI calls fresh must not be a row that
// cortex flags stale.
const STALE_AFTER_DAYS = 7;

function ageDays(iso: string | null): number | null {
  if (!iso) return null;
  const d = parseApiDate(iso).getTime();
  return Number.isNaN(d) ? null : (Date.now() - d) / 86_400_000;
}

// ── Change summary + status badge: SHARED WITH CORPORA ───────────────
// Both were written twice, byte-identically for the badge. Q10 ruled option A
// (share the primitives, keep two leaves), so they live in
// `components/sources/source-status.tsx` and this file maps its own data into
// them. See that file for the measurements and for why `ui/status-badge.tsx`
// is not the answer.

/** What the last sync pulled in: commits + file delta, or "up to date". */
function RepoChangeSummary({ change }: { change: RepoChange | null }) {
  if (!change) return null;
  const parts =
    change.commits === 0
      ? []
      : [
          <span key="c" className="text-foreground">
            ↑{change.commits} {change.commits === 1 ? "commit" : "commits"}
          </span>,
          ...(change.files > 0
            ? [
                <span key="f">
                  {change.files} {change.files === 1 ? "file" : "files"}
                  {(change.insertions > 0 || change.deletions > 0) && (
                    <>
                      {" "}
                      {change.insertions > 0 && (
                        <span className="text-success">+{change.insertions}</span>
                      )}
                      {change.deletions > 0 && (
                        <span className="text-error">
                          {change.insertions > 0 ? " " : ""}−{change.deletions}
                        </span>
                      )}
                    </>
                  )}
                </span>,
              ]
            : []),
        ];
  return <ChangeSummary parts={parts} idleLabel="up to date" />;
}

// ── Page ─────────────────────────────────────────────────────────────

export function ReposPage() {
  const qc = useQueryClient();
  // CO-PRESENCE: Add repo and the list are steps of okuro's guide.
  const { ref: coAddRef } = useCopresenceTarget("ui:repos.add", "Add repo");
  const { ref: coListRef } = useCopresenceTarget("ui:repos.list", "The repositories");
  const [addOpen, setAddOpen] = useState(false);
  /** R5 — the full re-index of EVERY repo is armed before it fires. */
  const [armRetier, setArmRetier] = useState(false);
  /** The repos the edit dialog writes to — one (the Dock's Edit) or the selection. */
  const [editingIds, setEditingIds] = useState<string[]>([]);
  const [discoverOpen, setDiscoverOpen] = useState(false);
  const [insightsOf, setInsightsOf] = useState<Repo | null>(null);
  /** Multi-edit — the repos the selection bar opens the edit dialog on. */
  const [selected, setSelected] = useState<Set<string>>(new Set());
  /** Workspace being renamed inline, and the new-workspace input. */
  const [renaming, setRenaming] = useState<string | null>(null);
  const [newWorkspace, setNewWorkspace] = useState<string | null>(null);
  /** The workspace a drag is hovering over — highlighted as the drop target. */
  const [dropTarget, setDropTarget] = useState<string | null>(null);

  // The bulk batch is polled on its own: between two repos no row is busy, so
  // the row poll alone used to stop mid-batch and the page went silent.
  const { data: batch } = useQuery({
    queryKey: ["repos-batch"],
    queryFn: reposApi.batchStatus,
    refetchInterval: (q) => ((q.state.data as BatchStatus | undefined)?.running ? 2000 : false),
  });
  const batchRunning = !!batch?.running;

  const { data: repos = [], isLoading } = useQuery({
    queryKey: ["repos"],
    queryFn: reposApi.list,
    // Poll while any repo is mid clone/ingest so status flips to ready live.
    refetchInterval: (q) => {
      const rows = (q.state.data as Repo[] | undefined) ?? [];
      return batchRunning || rows.some((r) => BUSY.has(r.status)) ? 2000 : false;
    },
  });

  const { data: workspaces = [] } = useQuery({
    queryKey: ["repo-workspaces"],
    queryFn: reposApi.workspaces,
  });

  // When a batch ends, say how it went — once, with the first failure named.
  const wasRunning = useRef(false);
  useEffect(() => {
    if (wasRunning.current && batch && !batch.running) {
      const kind = batch.full ? "Re-tier all" : "Sync all";
      const failed = batch.failed ?? [];
      const first = failed[0];
      if (!first) {
        toast.success(`${kind} finished — ${batch.ok}/${batch.total} repos up to date`);
      } else {
        const more = failed.length > 1 ? ` (+${failed.length - 1} more, see the red rows)` : "";
        toast.error(`${kind} finished — ${batch.ok} ok, ${failed.length} failed`, {
          description: `${first.id}: ${first.error}${more}`,
          duration: 20_000,
        });
      }
      qc.invalidateQueries({ queryKey: ["repos"] });
    }
    wasRunning.current = batchRunning;
  }, [batch, batchRunning, qc]);

  // Workspace counts move with every repo change, so both refresh together.
  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["repos"] });
    qc.invalidateQueries({ queryKey: ["repo-workspaces"] });
  };

  const addMut = useMutation({
    mutationFn: reposApi.add,
    onSuccess: () => {
      toast.success("Clone started — indexing in the background");
      setAddOpen(false);
      invalidate();
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "add failed"),
  });

  const syncMut = useMutation({
    mutationFn: reposApi.sync,
    onSuccess: (_r, vars) => {
      toast.success(vars.full ? "Full re-index started" : "Sync started");
      invalidate();
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "sync failed"),
  });

  const syncAllMut = useMutation({
    mutationFn: reposApi.syncAll,
    onSuccess: (r, full) => {
      const verb = full ? "Full re-indexing" : "Syncing";
      toast.success(
        r.accepted > 0
          ? `${verb} ${r.accepted} ${r.accepted === 1 ? "repo" : "repos"}…`
          : "Nothing to sync — all repos busy",
      );
      invalidate();
      qc.invalidateQueries({ queryKey: ["repos-batch"] });
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "sync-all failed"),
  });

  const pushMut = useMutation({
    mutationFn: reposApi.push,
    onSuccess: (r) => {
      if (r.up_to_date) {
        toast.success("Nothing to push — up to date with the remote");
      } else if (r.pr_status === "opened") {
        toast.success(`PR opened → ${r.dest_branch}${r.pr_url ? `: ${r.pr_url}` : ""}`);
      } else if (r.pr_status === "failed") {
        toast.error(
          `Pushed branch ${r.source_branch}, but opening the PR failed: ${r.pr_error ?? "unknown"}. Open it manually.`,
        );
      } else {
        toast.success(`Pushed to branch ${r.source_branch}`);
      }
      invalidate();
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? e.message : "push failed"),
  });

  const anyBusy = batchRunning || repos.some((r) => BUSY.has(r.status));

  // REMOVE WITH UNDO (owner 2026-11-27: destructive = an Undo toast, never a confirm). The repo
  // leaves the list at once; the DELETE is sent when the Dock's toast is gone "ended" — "undone"
  // brings it back untouched. A refused DELETE brings the row back and says so.
  const [hidden, setHidden] = useState<Set<string>>(new Set());
  const unhide = useCallback((keys: string[]) => setHidden((h) => {
    const next = new Set(h);
    keys.forEach((k) => next.delete(k));
    return next;
  }), []);
  const removeMut = useMutation({
    mutationFn: ({ id, deleteFiles }: { id: string; deleteFiles: boolean }) =>
      reposApi.remove(id, deleteFiles),
    // the row comes back only once the list is read again (gone, or back after a refusal)
    onSettled: async (_r, _e, v) => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["repos"] }),
        qc.invalidateQueries({ queryKey: ["repo-workspaces"] }),
      ]);
      unhide([`repo:${v.id}`]);
    },
    onError: (e: unknown) =>
      toast.error(e instanceof Error ? `${e.message} — the repo is back in the list` : "remove failed"),
  });

  // One PATCH per repo, each caught on its own, so one failure or refusal
  // never hides how the others went. A credential field is still probed per
  // repo by the backend — repos behind one token can differ in access.
  const editMut = useMutation({
    mutationFn: (items: (UpdatePayload & { id: string })[]): Promise<EditOutcome[]> =>
      Promise.all(
        items.map((it) =>
          reposApi.update(it).then(
            (result) => ({ id: it.id, result }),
            (e: unknown) => ({ id: it.id, error: e instanceof Error ? e.message : "update failed" }),
          ),
        ),
      ),
    onSuccess: (outcomes) => {
      invalidate();
      // A refusal is a 200 with a reason — the credential was PROVEN bad and
      // deliberately not written. Surfacing it as success would be a lie.
      const bad = outcomes.filter((o) => o.error || o.result?.refused);
      const first = bad[0];
      if (first) {
        const why = first.result?.refused ?? first.error ?? "update failed";
        if (outcomes.length === 1) toast.error(why);
        else
          toast.error(`${outcomes.length - bad.length} updated, ${bad.length} not saved`, {
            description: `${first.id}: ${why}`,
            duration: 20_000,
          });
        return;
      }
      const fields = [...new Set(outcomes.flatMap((o) => Object.keys(o.result?.updated ?? {})))];
      const verified = outcomes.some((o) => o.result?.verified?.git.ok);
      const dropped = outcomes.reduce((n, o) => n + (o.result?.vectors_dropped ?? 0), 0);
      toast.success(
        fields.length === 0
          ? "No changes"
          : `Updated ${fields.join(", ")}${
              outcomes.length > 1 ? ` on ${outcomes.length} repos` : ""
            }${verified ? " — credential verified" : ""}${
              dropped > 0 ? ` · ${dropped} embeddings removed` : ""
            }`,
      );
      if (outcomes.length > 1) setSelected(new Set());
      setEditingIds([]);
    },
  });

  // Drag-and-drop between workspaces: display_workspace only, so no probe.
  const moveMut = useMutation({
    mutationFn: ({ ids, to }: { ids: string[]; to: string }) =>
      Promise.all(
        ids.map((id) =>
          reposApi.update({ id, display_workspace: to }).then(
            () => null,
            (e: unknown) => ({ id, error: e instanceof Error ? e.message : "move failed" }),
          ),
        ),
      ),
    onSuccess: (outcomes, { ids, to }) => {
      invalidate();
      const failed = outcomes.filter((o) => o !== null);
      const first = failed[0];
      if (first)
        toast.error(`${ids.length - failed.length} moved, ${failed.length} failed`, {
          description: `${first.id}: ${first.error}`,
        });
      else toast.success(`Moved ${ids.length} ${ids.length === 1 ? "repo" : "repos"} to ${to}`);
    },
  });

  const wsError = (verb: string) => (e: unknown) =>
    toast.error(e instanceof Error ? e.message : `${verb} failed`);
  const createWsMut = useMutation({
    mutationFn: reposApi.createWorkspace,
    onSuccess: (w) => {
      toast.success(`Workspace ${w.name} created`);
      setNewWorkspace(null);
      invalidate();
    },
    onError: wsError("create"),
  });
  const renameWsMut = useMutation({
    mutationFn: reposApi.renameWorkspace,
    onSuccess: () => {
      setRenaming(null);
      invalidate();
    },
    onError: wsError("rename"),
  });
  // an empty workspace's Delete has its Undo too (sent when the toast ends)
  const deleteWsMut = useMutation({
    mutationFn: reposApi.deleteWorkspace,
    onSettled: async (_r, _e, name) => {
      await Promise.all([
        qc.invalidateQueries({ queryKey: ["repos"] }),
        qc.invalidateQueries({ queryKey: ["repo-workspaces"] }),
      ]);
      unhide([`ws:${name}`]);
    },
    onError: wsError("delete"),
  });
  const reorderWsMut = useMutation({
    mutationFn: reposApi.reorderWorkspaces,
    onSuccess: () => invalidate(),
    onError: wsError("reorder"),
  });

  // Derived from the live list, so a repo removed elsewhere drops out of the
  // selection instead of being PATCHed into a 404.
  const chosen = repos.filter((r) => selected.has(r.id));
  const editingRepos = repos.filter((r) => editingIds.includes(r.id));
  const toggleSelected = (ids: string[], on: boolean) =>
    setSelected((prev) => {
      const next = new Set(prev);
      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }
      return next;
    });

  // Every workspace in its stored order, empty ones included. A repo whose
  // group is missing from the list (written by an older client) still shows,
  // in a trailing group, rather than vanishing.
  // (a removal waiting for its toast to end is not listed — `hidden`)
  const grouped = useMemo(() => {
    const m = new Map<string, Repo[]>(
      workspaces.filter((w) => !hidden.has(`ws:${w.name}`)).map((w) => [w.name, []]),
    );
    for (const r of repos) {
      if (hidden.has(`repo:${r.id}`)) continue;
      const arr = m.get(shownIn(r)) ?? [];
      arr.push(r);
      m.set(shownIn(r), arr);
    }
    return [...m.entries()];
  }, [repos, workspaces, hidden]);
  const order = workspaces.map((w) => w.name);
  const reorder = (name: string, to: number) => {
    const from = order.indexOf(name);
    if (from < 0 || to < 0 || to >= order.length || from === to) return;
    reorderWsMut.mutate(moveItem(order, from, to));
  };

  /* ELEMENT MODE (owner 2026-11-27): a repo row, a workspace's head and a discovered repo carry no
     icons of their own — a click picks one and the page's Dock comes under (or over) it with that
     item's functions; Esc, a tap on empty space or the person's scroll send it away. The page has
     no home line (its tools are the plate's), so the Dock is drawn only while something is picked. */
  const pageRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(pageRef);
  const navigate = useNavigate();
  const dockToast = useDockToast();
  const { ref: coRepoActions } = useCopresenceTarget("ui:repos.repo-actions", "Repo functions");
  const { ref: coWsActions } = useCopresenceTarget("ui:repos.workspace-actions", "Workspace functions");
  const { ref: coFoundActions } = useCopresenceTarget("ui:repos.discover-actions", "Add a discovered repo");
  // the discovered repos, read from Discover's own query (it fetches; this only watches the cache)
  const { data: found } = useQuery({ queryKey: ["repos", "discover"], queryFn: reposApi.discover, enabled: false });
  // deletes waiting for their toast; the page leaving sends them now, never left half-done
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
  const withUndo = (key: string, text: string, send: () => void) => {
    setHidden((h) => new Set([...h, key]));
    pending.current.set(key, send);
    dockToast(text, {
      action: { label: "Undo", onClick: () => unhide([key]) },
      onGone: (how) => {
        const go = pending.current.get(key);
        pending.current.delete(key);
        if (how === "ended") go?.();
      },
    });
  };

  const picked = sel.selected?.key ?? "";
  const pickedRepo = picked.startsWith("repo:") ? repos.find((r) => `repo:${r.id}` === picked) : undefined;
  const pickedWs = picked.startsWith("ws:") ? grouped.find(([w]) => `ws:${w}` === picked) : undefined;
  const pickedFound = picked.startsWith("found:") ? found?.repos.find((r) => `found:${r.url}` === picked) : undefined;
  const home = (how: string) => sel.clear(how);
  const repoItems = (r: Repo): DockItem[] => {
    const ready = r.status === "ready";
    const busy = BUSY.has(r.status) || syncMut.isPending;
    const m = "ui:repos.repo-actions";
    return [
      { id: "el:insights", icon: Sparkles, label: "Insights — hub symbols and subsystems", member: m, disabled: !ready,
        onSelect: () => { home("Insights"); setInsightsOf(r); } },
      { id: "el:sync", icon: RefreshCw, label: "Sync — git pull and an incremental re-ingest", member: m, disabled: busy,
        onSelect: () => { home("Sync"); syncMut.mutate({ id: r.id, full: false }); } },
      { id: "el:reindex", icon: Layers, fold: true, member: m, disabled: busy,
        label: "Full re-index — re-parse every file to re-tier the code graph (extracted / inferred / ambiguous)",
        onSelect: () => { home("Full re-index"); syncMut.mutate({ id: r.id, full: true }); } },
      { id: "el:push", icon: Upload, fold: true, member: m, disabled: BUSY.has(r.status) || pushMut.isPending,
        label: "Push — local commits to a new branch and a PR (never the default branch)",
        onSelect: () => { home("Push"); pushMut.mutate(r.id); } },
      { id: "el:edit", icon: Pencil, fold: true, member: m, label: "Edit — credentials, url, depth, branch, workspace",
        onSelect: () => { home("Edit"); editMut.reset(); setEditingIds([r.id]); } },
      { id: "el:remove", icon: Trash2, fold: true, member: m, label: "Remove — Undo in the message",
        open: () => ({ kind: "values", closeOnAnswer: true, values: [
          { id: "keep", label: "Keep the files" },
          { id: "delete", label: "Delete the files" },
        ], onPick: (how) => {
          home("Remove");
          const deleteFiles = how === "delete";
          withUndo(`repo:${r.id}`, deleteFiles ? `Removed ${r.name} and its files` : `Removed ${r.name}`,
            () => removeMut.mutate({ id: r.id, deleteFiles }));
        } }) },
      { id: "el:open", icon: Network, primary: true, member: m, disabled: !ready,
        label: ready ? "Open code intelligence" : "Open code intelligence — once the repo is ready",
        onSelect: () => { home("Open"); navigate(`/know/repos/${encodeURIComponent(r.id)}`); } },
    ];
  };
  const wsItems = (ws: string, rows: Repo[]): DockItem[] => {
    const pos = order.indexOf(ws);
    const m = "ui:repos.workspace-actions";
    return [
      // a move keeps the pick: the head moves and the bar goes with it
      { id: "el:up", icon: ChevronUp, label: "Move up", member: m, disabled: pos <= 0 || reorderWsMut.isPending,
        onSelect: () => reorder(ws, pos - 1) },
      { id: "el:down", icon: ChevronDown, label: "Move down", member: m,
        disabled: pos === order.length - 1 || reorderWsMut.isPending, onSelect: () => reorder(ws, pos + 1) },
      { id: "el:rename", icon: Pencil, label: "Rename — the name becomes editable", member: m,
        onSelect: () => { home("Rename"); setRenaming(ws); } },
      ...(rows.length === 0 ? [{ id: "el:delete", icon: Trash2, label: "Delete this empty workspace — Undo in the message",
        member: m, onSelect: () => { home("Delete"); withUndo(`ws:${ws}`, `Deleted workspace ${ws}`, () => deleteWsMut.mutate(ws)); } }] : []),
    ];
  };
  const foundItems = (r: DiscoveredRepo): DockItem[] => {
    const m = "ui:repos.discover-actions";
    return r.managed
      ? [{ id: "el:open", icon: Network, primary: true, member: m, label: "Open — already managed",
        onSelect: () => { home("Open"); navigate(`/know/repos/${encodeURIComponent(r.repo_id ?? "")}`); } }]
      : [{ id: "el:add", icon: Plus, primary: true, member: m, disabled: addMut.isPending,
        label: "Add — clone and index it with the credential that listed it",
        onSelect: () => {
          home("Add");
          // Send the credential that LISTED this repo. Omitting it does NOT make add_repo infer one —
          // it stores null and clones anonymously, which fails on every private repo.
          addMut.mutate({ url: r.url, workspace: "default", tier: "graph", token_key: r.token_key ?? undefined,
            username: r.username ?? undefined, pr_username: r.pr_username ?? undefined });
        } }];
  };
  const dockItems = pickedRepo ? repoItems(pickedRepo) : pickedWs ? wsItems(pickedWs[0], pickedWs[1])
    : pickedFound ? foundItems(pickedFound) : [];
  const dockSelection: DockSelection | null = sel.selected && dockItems.length
    ? { key: sel.selected.key, element: sel.selected.element, items: dockItems, onClear: home }
    : null;
  const coActions = pickedRepo ? coRepoActions : pickedWs ? coWsActions : coFoundActions;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coActions(el) : undefined), [coActions, showing]);

  const dropOn = (ws: string) => (e: DragEvent) => {
    e.preventDefault();
    setDropTarget(null);
    const repoIds = e.dataTransfer.getData(REPO_MIME);
    if (repoIds) {
      const ids = (JSON.parse(repoIds) as string[]).filter((id) => {
        const r = repos.find((x) => x.id === id);
        return r && shownIn(r) !== ws;
      });
      if (ids.length) moveMut.mutate({ ids, to: ws });
      return;
    }
    const dragged = e.dataTransfer.getData(WS_MIME);
    if (dragged) reorder(dragged, order.indexOf(ws));
  };
  const overWs = (ws: string) => (e: DragEvent) => {
    const t = e.dataTransfer.types;
    if (t.includes(REPO_MIME) || t.includes(WS_MIME)) {
      e.preventDefault();
      setDropTarget(ws);
    }
  };

  /* THE FOUR CHROME ACTIONS GO TO THE PLATE — the sketch's ADD slot plus the
     leaf's three bulk actions. R5's TWO-STEP ARM travels with Re-tier all: it
     is one button in two states, so moving half of it would leave the confirm
     behind in a page the arm can no longer be seen from. */
  const header = useMemo(
    () => ({
      actions: (
        <>
          <Button
            variant="outline"
            className="gap-2"
            disabled={repos.length === 0 || anyBusy || syncAllMut.isPending}
            onClick={() => syncAllMut.mutate(false)}
            title="Sync every repo (git pull + incremental re-ingest)"
          >
            <RefreshCw className={cn((anyBusy || syncAllMut.isPending) && "animate-spin")} />
            Sync all
          </Button>
          {armRetier ? (
            <Button
              variant="destructive"
              className="gap-2"
              disabled={repos.length === 0 || anyBusy || syncAllMut.isPending}
              onClick={() => {
                setArmRetier(false);
                syncAllMut.mutate(true);
              }}
              title={`Re-parse every file of all ${repos.length} repos`}
            >
              <Layers />
              Confirm re-tier all
            </Button>
          ) : (
            <Button
              variant="outline"
              className="gap-2"
              disabled={repos.length === 0 || anyBusy || syncAllMut.isPending}
              onClick={() => setArmRetier(true)}
              title="Full re-index every repo — re-parses all files to re-tier the code graph (extracted / inferred / ambiguous). Use once after upgrading the tier engine."
            >
              <Layers />
              Re-tier all
            </Button>
          )}
          <Button
            variant="outline"
            className="gap-2"
            onClick={() => setDiscoverOpen((o) => !o)}
            title="List every repo your stored credentials can see on their forge"
          >
            <Search /> Discover
          </Button>
          <Button ref={coAddRef} onClick={() => setAddOpen(true)} className="gap-2">
            <Plus /> Add repo
          </Button>
        </>
      ),
    }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [repos.length, anyBusy, syncAllMut.isPending, armRetier, coAddRef],
  );
  useSectionTitle(header);

  return (
    /* R1 (86b8f1f0) + R2 (8546865f) — THE SHELL OWNS THE TITLE AND THE RING.
       The page's own `<h1>Repos</h1>` is gone: `TopicBar` renders it. The four
       real controls (Sync all, Re-tier all, Discover, Add repo) are on the
       PLATE as of A-1 step 3b — they were relocated into the leaf's first
       block first, which was still underneath it.

       `p-6` AND `max-w-5xl` ARE GONE TOO, and both were measured defects of the
       move: `p-6` computed 27.6px INSIDE the shell's 55.2/36.8/0/55.2 ring (net
       inset 82.8 left, 64.4 right, and 27.6 at the bottom where the contract
       says 0), and `max-w-5xl` is 1024px, which binds the moment the pane is
       wider — at 1900 the pane is 1262px and the list sat in a 1024px column
       with ~120px of dead gutter each side. R2 rules that pages absorb the
       pane; a second width authority inside the ring is the old frame's
       assumption surviving the move (p3 Q-R1, recommendation A). */
    // the page is the Dock's surface
    <div ref={pageRef} className="relative flex w-full flex-col gap-6">
      {/* THE FOUR CONTROLS ARE ON THE PLATE NOW — see the memo above. The
          sentence stays as the block's lead. */}
      <p className="type-small text-fg-muted">
        Clone repositories and prepare them for precise AI code work.
      </p>

      {batchRunning && batch && (
        <div className="flex flex-col gap-2" role="status" aria-live="polite">
          <div className="type-small flex flex-wrap items-center gap-x-3 gap-y-1">
            <Loader2 className="size-4 animate-spin" />
            <span className="text-foreground">
              {batch.full ? "Re-tier all" : "Sync all"} · {batch.done}/{batch.total}
            </span>
            {batch.current && <span className="text-fg-muted">now: {batch.current}</span>}
            {(batch.failed?.length ?? 0) > 0 && (
              <span className="text-error">{batch.failed!.length} failed</span>
            )}
          </div>
          <Progress value={batch.total ? ((batch.done ?? 0) / batch.total) * 100 : 0} />
        </div>
      )}

      {isLoading ? (
        <div className="flex justify-center py-16 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : repos.length === 0 ? (
        <EmptyState
          icon={<Network className="size-6" />}
          title="No repositories yet"
          description="Add a git URL to clone, index, and query a codebase."
          action={
            <Button onClick={() => setAddOpen(true)} className="gap-2">
              <Plus className="size-4" /> Add your first repo
            </Button>
          }
        />
      ) : (
        <div ref={coListRef} className="flex flex-col gap-8">
          {chosen.length > 0 && (
            <div
              role="region"
              aria-label="Edit selected repos"
              className="flex flex-wrap items-center gap-3 rounded-lg border border-border px-4 py-3"
            >
              <span className="text-sm font-medium">{chosen.length} selected</span>
              <Button
                size="sm"
                className="gap-2"
                onClick={() => {
                  editMut.reset();
                  setEditingIds(chosen.map((r) => r.id));
                }}
              >
                <Pencil className="size-4" />
                Edit {chosen.length} {chosen.length === 1 ? "repo" : "repos"}
              </Button>
              <span className="text-xs text-fg-muted">or drag them onto a workspace</span>
              <Button size="sm" variant="ghost" onClick={() => setSelected(new Set())}>
                Clear
              </Button>
            </div>
          )}
          {grouped.map(([ws, rows]) => {
            const pos = order.indexOf(ws);
            const all = rows.length > 0 && rows.every((r) => selected.has(r.id));
            const some = rows.some((r) => selected.has(r.id));
            return (
              <section
                key={ws}
                aria-label={`Workspace ${ws}`}
                className={cn(
                  "flex flex-col gap-3 rounded-lg transition-colors",
                  dropTarget === ws && "bg-accent-subtle ring-1 ring-accent",
                )}
                onDragOver={overWs(ws)}
                onDragLeave={(e) => {
                  if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDropTarget(null);
                }}
                onDrop={dropOn(ws)}
              >
                {/* ONE GRID PER WORKSPACE (todo 2afb4931, option A): its head and its repos are the
                    grid's rows; each row's one gridcell is the pick (↑ / ↓ walk them, Enter / Space
                    picks) and holds the row's checkbox, rename field and drag handle — a widget that
                    holds controls, where a focusable named group (or a focusable div row) is none. */}
                <div {...DOCK_GRID(`Repos in ${ws}`)} className="flex flex-col gap-3">
                {/* the head is an element of the page's Dock (Move up · Move down · Rename · Delete) —
                    not while its name is being edited: the selection's keys (Space, Enter) would
                    act on the head instead of typing into the field. A row of the grid either way */}
                <div role="row">
                  <div
                    role="gridcell"
                    className="flex items-center gap-2 rounded-md"
                    {...(pos >= 0 && renaming !== ws ? dockRow(`ws:${ws}`, { shape: "cell" }) : {})}
                  >
                  {pos >= 0 && (
                    <span
                      draggable
                      onDragStart={(e) => {
                        e.dataTransfer.setData(WS_MIME, ws);
                        e.dataTransfer.effectAllowed = "move";
                      }}
                      onDragEnd={() => setDropTarget(null)}
                      title="Drag to reorder workspaces"
                      className="cursor-grab text-fg-muted active:cursor-grabbing"
                    >
                      <GripVertical className="size-4" />
                    </span>
                  )}
                  <input
                    type="checkbox"
                    aria-label={`Select all repos in ${ws}`}
                    // ticking is the multi-select's, never a pick of the head (the Dock's pick comes after
                    // the page's own click, so stopping it here keeps the bar where it was)
                    onClick={(e) => e.stopPropagation()}
                    disabled={rows.length === 0}
                    checked={all}
                    ref={(el) => {
                      if (el) el.indeterminate = some && !all;
                    }}
                    onChange={(e) => toggleSelected(rows.map((r) => r.id), e.target.checked)}
                  />
                  {renaming === ws ? (
                    <input
                      autoFocus
                      aria-label={`Rename workspace ${ws}`}
                      defaultValue={ws}
                      className="rounded-md border border-border bg-background px-2 py-0.5 text-xs outline-none focus:ring-2 focus:ring-ring"
                      onKeyDown={(e) => {
                        if (e.key === "Escape") setRenaming(null);
                        if (e.key !== "Enter") return;
                        const to = e.currentTarget.value.trim();
                        if (to && to !== ws) renameWsMut.mutate({ from: ws, to });
                        else setRenaming(null);
                      }}
                      onBlur={() => setRenaming(null)}
                    />
                  ) : (
                    <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
                      {ws}
                    </h2>
                  )}
                  <span className="text-xs text-fg-muted">{rows.length}</span>
                  </div>
                </div>
                <div
                  role="rowgroup"
                  className={cn(
                    "flex flex-col divide-y divide-border rounded-lg border border-border",
                    rows.length === 0 && "border-dashed",
                  )}
                >
                  {rows.length === 0 && (
                    <div role="row">
                      <p role="gridcell" className="px-4 py-6 text-center text-xs text-fg-muted">
                        Empty — drag repos here
                      </p>
                    </div>
                  )}
                  {rows.map((r) => (
                    <div
                      key={r.id}
                      draggable
                      onDragStart={(e) => {
                        // A selected row carries the whole selection, like the note tree.
                        const ids =
                          selected.has(r.id) && chosen.length > 1 ? chosen.map((c) => c.id) : [r.id];
                        e.dataTransfer.setData(REPO_MIME, JSON.stringify(ids));
                        e.dataTransfer.effectAllowed = "move";
                      }}
                      onDragEnd={() => setDropTarget(null)}
                      role="row"
                    >
                      {/* an element of the page's Dock: its functions are the bar's, never icons here.
                          The row's one gridcell is the element; its checkbox lives in it */}
                      <div
                        {...dockRow(`repo:${r.id}`, { shape: "cell" })}
                        className="flex cursor-grab flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3 active:cursor-grabbing"
                      >
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-2">
                          <input
                            type="checkbox"
                            aria-label={`Select ${r.name}`}
                            // ticking is the multi-select's, never a pick of the row
                            onClick={(e) => e.stopPropagation()}
                            checked={selected.has(r.id)}
                            onChange={(e) => toggleSelected([r.id], e.target.checked)}
                          />
                          <span className="truncate font-medium">{r.name}</span>
                          <SourceStatusBadge status={r.status} />
                          <span className="case-label text-xs text-fg-muted">
                            {tierLabel(r.tier)}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center gap-3 text-xs text-fg-muted">
                          {r.default_branch && (
                            <span className="inline-flex items-center gap-1">
                              <GitBranch className="size-3" />
                              {r.default_branch}
                            </span>
                          )}
                          {r.last_indexed_sha && (
                            <span className="font-mono">
                              {r.last_indexed_sha.slice(0, 8)}
                            </span>
                          )}
                          {r.last_synced_at && (
                            <span
                              className={cn(
                                "inline-flex items-center gap-1",
                                (ageDays(r.last_synced_at) ?? 0) >= STALE_AFTER_DAYS &&
                                  "font-medium text-warning",
                              )}
                              title={
                                (ageDays(r.last_synced_at) ?? 0) >= STALE_AFTER_DAYS
                                  ? `Stale — last synced ${r.last_synced_at} UTC. Answers drawn from this repo may describe old code.`
                                  : `Last synced ${r.last_synced_at} UTC`
                              }
                            >
                              <RefreshCw className="size-3" />
                              {formatAge(r.last_synced_at)}
                              {(ageDays(r.last_synced_at) ?? 0) >= STALE_AFTER_DAYS && " · stale"}
                            </span>
                          )}
                          <RepoChangeSummary change={r.last_change} />
                          {r.status === "error" && r.error && (
                            <span className="truncate text-error" title={r.error}>
                              {r.error}
                            </span>
                          )}
                        </div>
                      </div>
                      </div>
                    </div>
                  ))}
                </div>
                </div>
              </section>
            );
          })}
          {newWorkspace === null ? (
            <Button
              variant="ghost"
              size="sm"
              className="gap-2 self-start"
              onClick={() => setNewWorkspace("")}
            >
              <Plus className="size-4" /> New workspace
            </Button>
          ) : (
            <form
              className="flex items-center gap-2"
              onSubmit={(e) => {
                e.preventDefault();
                if (newWorkspace.trim()) createWsMut.mutate(newWorkspace.trim());
              }}
            >
              <input
                autoFocus
                aria-label="New workspace name"
                placeholder="Workspace name"
                value={newWorkspace}
                onChange={(e) => setNewWorkspace(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape") setNewWorkspace(null);
                }}
                className="rounded-md border border-border bg-background px-3 py-1.5 text-sm outline-none focus:ring-2 focus:ring-ring"
              />
              <Button size="sm" type="submit" disabled={!newWorkspace.trim() || createWsMut.isPending}>
                Create
              </Button>
              <Button size="sm" variant="ghost" type="button" onClick={() => setNewWorkspace(null)}>
                Cancel
              </Button>
            </form>
          )}
        </div>
      )}

      <DiscoverSection
        open={discoverOpen}
        onToggle={() => setDiscoverOpen((o) => !o)}
      />

      <AddRepoDialog
        workspaces={order}
        open={addOpen}
        onOpenChange={setAddOpen}
        submitting={addMut.isPending}
        onSubmit={(p) => addMut.mutate(p)}
      />

      {/* Keyed on the repo set, so each open seeds the form from what is
          stored now; the live rows still feed it, so a retry only re-sends
          what has not landed yet. */}
      <EditRepoDialog
        key={editingIds.join(",")}
        repos={editingRepos}
        workspaces={order}
        onOpenChange={(o) => !o && setEditingIds([])}
        submitting={editMut.isPending}
        outcomes={editMut.data ?? null}
        onSubmit={(items) => editMut.mutate(items)}
      />

      <InsightsDialog
        repo={insightsOf}
        onOpenChange={(o) => !o && setInsightsOf(null)}
      />

      {/* THE PAGE'S DOCK — at the picked item only (the page's own tools are the plate's) */}
              <Dock id="repos" label="Repo functions" containerRef={pageRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </div>
  );
}

// ── Insights dialog ──────────────────────────────────────────────────

function InsightsDialog({
  repo,
  onOpenChange,
}: {
  repo: Repo | null;
  onOpenChange: (o: boolean) => void;
}) {
  const { data, isLoading, isError } = useQuery({
    queryKey: ["repo-insights", repo?.id],
    queryFn: () => reposApi.insights(repo!.id),
    enabled: !!repo,
  });

  const maxDeg = data?.god_nodes[0]?.degree ?? 1;
  const maxFiles = data?.communities[0]?.files ?? 1;

  return (
    <Dialog open={!!repo} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="size-4" /> {repo?.name} — insights
          </DialogTitle>
          <DialogDescription>
            The hub symbols everything flows through, and the detected subsystems.
          </DialogDescription>
        </DialogHeader>

        {isLoading ? (
          <div className="flex justify-center py-12 text-fg-muted">
            <Loader2 className="size-5 animate-spin" />
          </div>
        ) : isError || !data ? (
          <p className="py-8 text-center text-sm text-fg-muted">
            No code graph yet — try syncing the repo.
          </p>
        ) : (
          <div className="grid max-h-[60vh] gap-6 overflow-y-auto py-2 md:grid-cols-2">
            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-xs font-medium case-label tracking-wider text-fg-muted">
                <Network className="size-3.5" /> God nodes
              </h3>
              {data.god_nodes.length === 0 ? (
                <p className="text-sm text-fg-muted">None found.</p>
              ) : (
                <ul className="flex flex-col gap-1.5">
                  {data.god_nodes.map((g) => (
                    <li key={g.node} className="flex flex-col gap-0.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="truncate font-mono text-xs" title={g.node}>
                          {g.node}
                        </span>
                        <span className="shrink-0 text-xs tabular-nums text-fg-muted">
                          {g.degree}
                        </span>
                      </div>
                      <div className="h-1 rounded-full bg-muted">
                        <div
                          className="h-1 rounded-full bg-primary"
                          style={{ width: `${(g.degree / maxDeg) * 100}%` }}
                        />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="flex flex-col gap-2">
              <h3 className="flex items-center gap-1.5 text-xs font-medium case-label tracking-wider text-fg-muted">
                <Boxes className="size-3.5" /> Subsystems ({data.community_count})
              </h3>
              {data.communities.length === 0 ? (
                <p className="text-sm text-fg-muted">None detected.</p>
              ) : (
                <ul className="flex flex-col gap-1.5">
                  {data.communities.slice(0, 15).map((c) => (
                    <li key={c.community} className="flex flex-col gap-0.5">
                      <div className="flex items-baseline justify-between gap-2">
                        <span className="truncate text-xs">{c.community}</span>
                        <span className="shrink-0 text-xs tabular-nums text-fg-muted">
                          {c.files} {c.files === 1 ? "file" : "files"}
                        </span>
                      </div>
                      <div className="h-1 rounded-full bg-muted">
                        <div
                          className="h-1 rounded-full bg-success"
                          style={{ width: `${(c.files / maxFiles) * 100}%` }}
                        />
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </section>
          </div>
        )}
      </DialogContent>
    </Dialog>
  );
}

// ── Add dialog ───────────────────────────────────────────────────────

function AddRepoDialog({
  open,
  onOpenChange,
  submitting,
  onSubmit,
  workspaces,
}: {
  open: boolean;
  onOpenChange: (o: boolean) => void;
  submitting: boolean;
  onSubmit: (p: AddPayload) => void;
  /** Existing workspaces, offered as suggestions; a new name creates one. */
  workspaces: string[];
}) {
  // CO-PRESENCE: the address and Clone & index are steps of okuro's guide. The address is
  // marked private (a git URL may carry a token); Clone & index is the user's.
  const { ref: coUrlRef } = useCopresenceTarget("ui:repos.url", "Git URL");
  const { ref: coCloneRef } = useCopresenceTarget("ui:repos.add-confirm", "Clone & index");
  const [url, setUrl] = useState("");
  const [workspace, setWorkspace] = useState("default");
  const [tier, setTier] = useState<Tier>("graph");
  const [tokenKey, setTokenKey] = useState("");
  const [username, setUsername] = useState("");
  const [prUsername, setPrUsername] = useState("");

  const submit = () => {
    if (!url.trim()) return;
    onSubmit({
      url: url.trim(),
      workspace: workspace.trim() || "default",
      tier,
      token_key: tokenKey.trim() || undefined,
      username: username.trim() || undefined,
      pr_username: prUsername.trim() || undefined,
    });
  };

  const field =
    "w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring";

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Add repository</DialogTitle>
          <DialogDescription>
            Clone a git repo, index its code graph, and make it queryable.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-4 py-2">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">Git URL</span>
            <input
              ref={coUrlRef}
              data-okuro-private
              className={field}
              placeholder="https://github.com/org/repo"
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              autoFocus
            />
          </label>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Workspace</span>
              <input
                className={field}
                list="repo-workspace-names"
                value={workspace}
                onChange={(e) => setWorkspace(e.target.value)}
              />
              <datalist id="repo-workspace-names">
                {workspaces.map((w) => (
                  <option key={w} value={w} />
                ))}
              </datalist>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Retrieval depth</span>
              <select
                className={field}
                value={tier}
                onChange={(e) => setTier(e.target.value as Tier)}
              >
                {TIERS.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label} — {t.hint}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">
                Keyring token name{" "}
                <span className="text-fg-muted">(private repos)</span>
              </span>
              <input
                className={field}
                placeholder="e.g. github-pat"
                value={tokenKey}
                onChange={(e) => setTokenKey(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">
                Git username{" "}
                <span className="text-fg-muted">(Bitbucket = username, not email)</span>
              </span>
              <input
                className={field}
                placeholder="auto per host"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
              />
            </label>
          </div>

          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">
              PR author{" "}
              <span className="text-fg-muted">
                (opening pull requests — Bitbucket = Atlassian account email)
              </span>
            </span>
            <input
              className={field}
              placeholder="you@example.com"
              value={prUsername}
              onChange={(e) => setPrUsername(e.target.value)}
            />
          </label>
        </div>

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button ref={coCloneRef} onClick={submit} disabled={submitting || !url.trim()} className="gap-2">
            {submitting && <Loader2 className="size-4 animate-spin" />}
            Clone & index
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

// ── Discover section ─────────────────────────────────────────────────

/**
 * What can my credentials actually SEE that I am not indexing yet?
 *
 * Adding a repo used to require typing a clone url from memory — you cannot
 * type what you have forgotten, and a typo becomes a failed clone instead of a
 * missing repo. This lists the forge's answer and offers the gap as one-click
 * adds. Fetched on demand, not on page load: it is N live forge calls.
 */
/** The forge's repos. Each row is an element of the page's Dock — Add (or Open) is its function
 *  there; this section only lists. */
function DiscoverSection({
  open,
  onToggle,
}: {
  open: boolean;
  onToggle: () => void;
}) {
  const [showManaged, setShowManaged] = useState(false);
  const { data, isFetching, refetch, error } = useQuery({
    queryKey: ["repos", "discover"],
    queryFn: reposApi.discover,
    enabled: open,
    staleTime: 60_000,
  });

  if (!open) return null;

  const rows = (data?.repos ?? []).filter((r) => showManaged || !r.managed);

  return (
    <section className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
          Discover
        </h2>
        {data && (
          <span className="text-xs text-fg-muted">
            {data.new} not indexed · {data.managed} already managed ·{" "}
            {data.sources.length}{" "}
            {data.sources.length === 1 ? "source" : "sources"}
          </span>
        )}
        <div className="ml-auto flex items-center gap-2">
          <label className="flex items-center gap-1.5 text-xs text-fg-muted">
            <input
              type="checkbox"
              checked={showManaged}
              onChange={(e) => setShowManaged(e.target.checked)}
            />
            Show already-managed
          </label>
          <Button
            variant="ghost"
            size="sm"
            onClick={() => refetch()}
            disabled={isFetching}
            title="Re-ask every forge"
          >
            <RefreshCw className={cn("size-4", isFetching && "animate-spin")} />
          </Button>
          <Button variant="ghost" size="sm" onClick={onToggle}>
            Hide
          </Button>
        </div>
      </div>

      {/* A failed source is named, never swallowed: the repos behind a healthy
          credential still list, and the dead one says which it was. */}
      {data?.errors?.map((e) => (
        <div
          key={`${e.host}/${e.workspace ?? ""}`}
          className="flex items-start gap-2 rounded-md border border-error/30 bg-error/5 px-3 py-2 text-xs"
        >
          <CircleAlert className="mt-0.5 size-3.5 shrink-0 text-error" />
          <span className="min-w-0">
            <span className="font-medium">
              {e.host}
              {e.workspace ? `/${e.workspace}` : ""}
            </span>
            <span className="block break-words text-fg-muted">{e.detail}</span>
          </span>
        </div>
      ))}

      {error ? (
        <div className="rounded-lg border border-error/30 bg-error/5 px-4 py-3 text-sm text-error">
          {error instanceof Error ? error.message : "discovery failed"}
        </div>
      ) : isFetching && !data ? (
        <div className="flex justify-center py-10 text-fg-muted">
          <Loader2 className="size-5 animate-spin" />
        </div>
      ) : rows.length === 0 ? (
        <div className="rounded-lg border border-border px-4 py-6 text-center text-sm text-fg-muted">
          {data?.repos.length
            ? "Everything your credentials can see is already indexed."
            : "No repositories found. Check that a credential is stored for this forge."}
        </div>
      ) : (
        <div className="flex flex-col divide-y divide-border rounded-lg border border-border">
          {rows.map((r) => (
            // an element of the page's Dock: Add (or Open, once managed) is the bar's
            <div
              key={r.url}
              {...dockRow(`found:${r.url}`, { shape: "tile" })}
              className="flex flex-wrap items-center gap-x-4 gap-y-2 px-4 py-3"
            >
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="truncate font-medium">{r.full_name}</span>
                  {r.managed && (
                    <Badge className="gap-1 bg-success/15 text-success">
                      <CircleCheck className="size-3" /> managed
                    </Badge>
                  )}
                  {r.private === false && (
                    <span className="case-label text-xs text-fg-muted">
                      public
                    </span>
                  )}
                </div>
                <div className="mt-0.5 flex items-center gap-3 text-xs text-fg-muted">
                  {r.default_branch && (
                    <span className="inline-flex items-center gap-1">
                      <GitBranch className="size-3" />
                      {r.default_branch}
                    </span>
                  )}
                  {r.language && <span>{r.language}</span>}
                  {r.updated_on && (
                    <span title={`Last activity on the forge: ${r.updated_on}`}>
                      pushed {formatAge(r.updated_on)}
                    </span>
                  )}
                  {r.description && (
                    <span className="truncate text-fg-muted">{r.description}</span>
                  )}
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

// ── Edit dialog ──────────────────────────────────────────────────────

/**
 * Rotate a repo's credential or fix its metadata without a re-clone.
 *
 * The two username fields are deliberately NOT one field: a Bitbucket Atlassian
 * API token authenticates git as the Bitbucket username and the REST API as the
 * Atlassian email. Collapsing them is what broke every managed repo on
 * 2026-09-03, so the form states which is which and the backend proves both
 * before writing.
 */
/** Fields the edit dialog writes. url only for one repo — it is per repo. */
type EditField =
  | "url"
  | "display_workspace"
  | "tier"
  | "default_branch"
  | "token_key"
  | "username"
  | "pr_username";

const EDIT_FIELDS: EditField[] = [
  "url",
  "display_workspace",
  "tier",
  "default_branch",
  "token_key",
  "username",
  "pr_username",
];

const stored = (r: Repo, f: EditField): string | null =>
  f === "display_workspace" ? shownIn(r) : (r[f] ?? null);

function EditRepoDialog({
  repos,
  workspaces,
  onOpenChange,
  submitting,
  outcomes,
  onSubmit,
}: {
  /** Empty = closed. One repo edits it; several edit what they share. */
  repos: Repo[];
  workspaces: string[];
  onOpenChange: (o: boolean) => void;
  submitting: boolean;
  outcomes: EditOutcome[] | null;
  onSubmit: (items: (UpdatePayload & { id: string })[]) => void;
}) {
  const multi = repos.length > 1;
  // Seeded once per open (the parent keys this dialog on the repo set). A
  // field the repos disagree on starts blank and is MIXED: left alone, every
  // repo keeps its own value; typed into, every repo gets the new one.
  const [seed] = useState(() => {
    const vals = {} as Record<EditField, string>;
    const mixed = new Set<EditField>();
    for (const f of EDIT_FIELDS) {
      const values = new Set(repos.map((r) => stored(r, f) ?? ""));
      if (values.size > 1) mixed.add(f);
      vals[f] = values.size === 1 ? [...values][0]! : "";
    }
    return { vals, mixed };
  });
  const [vals, setVals] = useState(seed.vals);
  const [dirty, setDirty] = useState<Set<EditField>>(new Set());
  const [force, setForce] = useState(false);
  const change = (f: EditField) => (v: string) => {
    setVals((prev) => ({ ...prev, [f]: v }));
    setDirty((prev) => new Set(prev).add(f));
  };
  const isMixed = (f: EditField) => seed.mixed.has(f) && !dirty.has(f);

  const field =
    "w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring";
  const MIXED = "Mixed — leave blank to keep each repo's own";

  // What a touched field writes: undefined = keep. Credentials may be cleared
  // (null = public / per-host default); url and branch cannot be blanked.
  const target = (f: EditField): string | null | undefined => {
    if (!dirty.has(f)) return undefined;
    const v = vals[f].trim();
    if (f === "token_key" || f === "username" || f === "pr_username") return v || null;
    return v || undefined;
  };

  // Send each repo only what differs from what IT stores — an unchanged field
  // must not bump updated_at, or the audit trail lies about when the
  // credential last moved. Diffed against the live rows, so after a partial
  // save a retry re-sends only the repos that did not take it.
  const items = repos
    .map((r) => {
      const out: UpdatePayload & { id: string } = { id: r.id };
      for (const f of EDIT_FIELDS) {
        if (f === "url" && multi) continue;
        const t = target(f);
        if (t === undefined || t === stored(r, f)) continue;
        (out as Record<string, unknown>)[f] = t;
      }
      return out;
    })
    .filter((it) => Object.keys(it).length > 1);
  const nFields = new Set(items.flatMap((it) => Object.keys(it).filter((k) => k !== "id"))).size;

  const bad = (outcomes ?? []).filter((o) => o.error || o.result?.refused);
  const anyRefused = bad.some((o) => o.result?.refused);
  const single = !multi ? outcomes?.[0]?.result : undefined;
  const v = single?.verified;
  const nameOf = (id: string) => repos.find((r) => r.id === id)?.name ?? id;

  return (
    <Dialog open={repos.length > 0} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>
            {multi ? `Edit ${repos.length} repos` : `Edit ${repos[0]?.name ?? ""}`}
          </DialogTitle>
          <DialogDescription>
            {multi
              ? "A field you change is written to every selected repo; a field left as is keeps each repo's own value. "
              : "Rotate the credential or fix metadata in place — "}
            No re-clone, no re-ingest. A credential change is probed against
            the forge per repo and refused where it fails.
          </DialogDescription>
        </DialogHeader>

        <div className="flex flex-col gap-4 py-2">
          {!multi && (
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Git URL</span>
              <input className={field} value={vals.url} onChange={(e) => change("url")(e.target.value)} />
            </label>
          )}

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Workspace</span>
              <select
                className={field}
                value={vals.display_workspace}
                onChange={(e) => change("display_workspace")(e.target.value)}
              >
                {isMixed("display_workspace") && <option value="">— mixed (keep) —</option>}
                {workspaces.map((w) => (
                  <option key={w} value={w}>
                    {w}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">Retrieval depth</span>
              <select
                className={field}
                value={vals.tier}
                onChange={(e) => change("tier")(e.target.value)}
              >
                {isMixed("tier") && <option value="">— mixed (keep) —</option>}
                {TIERS.map((t) => (
                  <option key={t.value} value={t.value}>
                    {t.label} — {t.hint}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">Default branch</span>
            <input
              className={field}
              placeholder={isMixed("default_branch") ? MIXED : "main"}
              value={vals.default_branch}
              onChange={(e) => change("default_branch")(e.target.value)}
            />
          </label>

          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">
              Keyring token name{" "}
              <span className="text-fg-muted">(blank = public / anonymous)</span>
            </span>
            <input
              className={field}
              placeholder={isMixed("token_key") ? MIXED : "e.g. bitbucket-access-token"}
              value={vals.token_key}
              onChange={(e) => change("token_key")(e.target.value)}
            />
          </label>

          <div className="grid grid-cols-2 gap-3">
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">
                Git username{" "}
                <span className="text-fg-muted">(clone · sync · push)</span>
              </span>
              <input
                className={field}
                placeholder={isMixed("username") ? "Mixed — keep" : "auto per host"}
                value={vals.username}
                onChange={(e) => change("username")(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-sm">
              <span className="text-fg-muted">
                REST / PR user{" "}
                <span className="text-fg-muted">(pull requests)</span>
              </span>
              <input
                className={field}
                placeholder={isMixed("pr_username") ? "Mixed — keep" : "you@example.com"}
                value={vals.pr_username}
                onChange={(e) => change("pr_username")(e.target.value)}
              />
            </label>
          </div>

          <p className="text-xs text-fg-muted">
            Bitbucket Atlassian API tokens need both, and they differ: git wants
            your Bitbucket <em>username</em>, the REST API wants your Atlassian{" "}
            <em>account email</em>.
          </p>

          {v && (
            <div className="flex flex-col gap-1 rounded-md border border-border p-3 text-xs">
              <VerifyLine label="git (clone · sync · push)" r={v.git} />
              {v.rest && <VerifyLine label="REST (pull requests)" r={v.rest} />}
            </div>
          )}

          {multi && bad.length > 0 && (
            <div
              role="status"
              className="flex flex-col gap-1 rounded-md border border-border p-3 text-xs"
            >
              <span className="font-medium">
                {(outcomes?.length ?? 0) - bad.length} saved · {bad.length} not saved
              </span>
              {bad.map((o) => (
                <VerifyLine
                  key={o.id}
                  label={nameOf(o.id)}
                  r={{ ok: false, detail: o.result?.refused ?? o.error ?? "update failed" }}
                />
              ))}
            </div>
          )}

          {anyRefused && (
            <label className="flex items-start gap-2 text-xs text-fg-muted">
              <input
                type="checkbox"
                checked={force}
                onChange={(e) => setForce(e.target.checked)}
                className="mt-0.5"
              />
              <span>
                Save anyway. The credential is proven not to work — sync and push
                will keep failing until it is fixed.
              </span>
            </label>
          )}
        </div>

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            onClick={() => onSubmit(items.map((it) => ({ ...it, force })))}
            disabled={submitting || items.length === 0}
            className="gap-2"
          >
            {submitting && <Loader2 className="size-4 animate-spin" />}
            {items.length === 0
              ? "No changes"
              : `${force ? "Force-save" : "Verify & save"} ${
                  multi ? `to ${items.length} ${items.length === 1 ? "repo" : "repos"}` : nFields
                }`}
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}

function VerifyLine({
  label,
  r,
}: {
  label: string;
  r: { ok: boolean; detail: string };
}) {
  return (
    <div className="flex items-start gap-2">
      {r.ok ? (
        <CircleCheck className="mt-0.5 size-3.5 shrink-0 text-emerald-500" />
      ) : (
        <CircleAlert className="mt-0.5 size-3.5 shrink-0 text-destructive" />
      )}
      <span className="min-w-0">
        <span className="font-medium">{label}</span>
        {!r.ok && (
          <span className="block break-words text-fg-muted">{r.detail}</span>
        )}
      </span>
    </div>
  );
}
