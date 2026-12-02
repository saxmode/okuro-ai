import { useCallback, useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import {
  BellOff,
  BellRing,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  Loader2,
  Mail,
  MailX,
  Plus,
  Radar,
  RefreshCw,
  Send,
  Trash2,
} from "lucide-react";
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
import { Tabs, TabsList, TabsTrigger, TabsContent, TabsRailLabel } from "@/components/ui/tabs";
import { MasterDetail } from "@/components/ui/master-detail";
import { Badge } from "@/components/ui/badge";
import { Switch } from "@/components/ui/switch";
import { Segmented } from "@/components/ui/segmented";
import { EmptyState } from "@/components/ui/empty-state";
import { toast } from "@/components/ui/toast";
import { api, ApiError, getToken } from "@/lib/api";
import { cn } from "@/lib/utils";
import { formatAge } from "@/lib/format";
import { usePaneInterval } from "@/lib/pane-active";
import { useUrlTab } from "@/hooks/use-url-tab";
import {
  changedSettings,
  lastRealSend,
  parseAddresses,
  type BriefingSend,
} from "@/lib/briefing";
import { LEAF_SCOPES, usePublishViewContext } from "@/shell/chat/view-context";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * /know/sources — follow creators, links and collections.
 *
 * Paste a profile link, a video link or an @handle → okuro polls it on a
 * cadence (a link is scanned once), transcribes what it finds and routes the
 * result into todos. There is no delete by design: switching a source off is
 * "stop following", and its history stays.
 *
 * Backend: /api/sources/* (src/okuro/orchestrator/api/sources.py). The page is
 * withheld while the `sources` feature is off (features.py declares
 * `/sources`); the in-page notice covers the fail-open case where the
 * features answer never arrives and the page renders anyway.
 */

// ── Types ────────────────────────────────────────────────────────────

type Kind = "creator" | "link" | "collection";
type Platform = "tiktok" | "youtube" | "x" | "instagram" | "web";
type Health = "new" | "ok" | "stale" | "dead";

type Source = {
  id: string;
  kind: Kind;
  platform: Platform;
  url: string;
  handle: string | null;
  label: string | null;
  project: string | null;
  cadence_min: number;
  expected_min: number;
  enabled: 0 | 1;
  secret_key: string | null;
  health: Health;
  stale_runs: number;
  last_error: string | null;
  last_polled_at: string | null;
  last_ok_at: string | null;
  created_at: string;
  updated_at: string;
};

type Detected = {
  kind: Kind;
  platform: Platform;
  url: string;
  handle: string | null;
};

type AddPayload = {
  source: string;
  platform?: string;
  kind?: Kind;
  project?: string;
  cadence_min?: number;
  expected_min?: number;
  secret_key?: string;
};

type Run = {
  source_id: string;
  label: string | null;
  started_at: string;
  found: number;
  new_items: number;
  outcome: "ok" | "stale" | "error";
  error: string | null;
};

type Item = {
  id: string;
  platform: string;
  url: string;
  title: string | null;
  author: string | null;
  stage: string;
  error: string | null;
  routed_to: string | null;
  target_id: string | null;
  first_seen_at: string;
  updated_at: string;
  source_label: string | null;
};

type Status = {
  sources: Record<Health, number>;
  unhealthy: { id: string; label: string | null; health: Health; error: string | null }[];
  backlog: Record<string, number>;
  recent_runs: Run[];
  recent_items: Item[];
};

type ScanResult = {
  source: Source;
  found: number;
  new: number;
  outcome: string;
  error: string | null;
};

// ── API ──────────────────────────────────────────────────────────────

const sourcesApi = {
  list: () =>
    api<{ feature_enabled: boolean; sources: Source[] }>("/api/sources"),
  status: () => api<Status>("/api/sources/status?limit=20"),
  detect: (source: string, platform?: string) =>
    api<Detected>("/api/sources/detect", {
      method: "POST",
      body: JSON.stringify({ source, platform }),
    }),
  add: (p: AddPayload) =>
    api<Source>("/api/sources", { method: "POST", body: JSON.stringify(p) }),
  setEnabled: ({ id, enabled }: { id: string; enabled: boolean }) =>
    api<Source>(`/api/sources/${encodeURIComponent(id)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  scan: (id: string) =>
    api<ScanResult>(`/api/sources/${encodeURIComponent(id)}/scan`, {
      method: "POST",
    }),
};

const POLL_MS = 30_000;
const DEFAULT_CADENCE_MIN = 360; // store.py: a creator/collection without one
const HANDLE_PLATFORMS = ["tiktok", "youtube", "x", "instagram"] as const;
const HEALTH_ORDER: Health[] = ["ok", "stale", "dead", "new"];
const STAGE_ORDER = ["new", "transcribed", "done", "skipped", "failed"];

/** Mirrors platforms.classify: a bare word or @word is a handle, not a url. */
function isBareHandle(s: string): boolean {
  const t = s.trim();
  return t.startsWith("@") || /^[A-Za-z0-9_.]{2,40}$/.test(t);
}

/** "6 h", "90 min", "once" — cadence 0 means a link, scanned once. */
function cadenceLabel(min: number): string {
  if (min <= 0) return "once";
  if (min % 60 === 0) return `${min / 60} h`;
  return `${min} min`;
}

function errMsg(e: unknown, fallback: string): string {
  return e instanceof Error ? e.message : fallback;
}

// ── Badges ───────────────────────────────────────────────────────────

/** One filled badge per state; an untinted state reads as a plain outline. */
const TONE: Record<string, string> = {
  ok: "bg-success/15 text-success",
  done: "bg-success/15 text-success",
  sent: "bg-success/15 text-success",
  stale: "bg-warning/15 text-warning",
  partial: "bg-warning/15 text-warning",
  dead: "bg-error/15 text-error",
  error: "bg-error/15 text-error",
  failed: "bg-error/15 text-error",
};

function StateBadge({ state, error }: { state: string; error: string | null }) {
  const tone = TONE[state];
  return (
    <Badge
      variant={tone ? "default" : "outline"}
      className={tone}
      title={error ?? undefined}
    >
      {state}
    </Badge>
  );
}

// ── Page ─────────────────────────────────────────────────────────────

/**
 * Vertical tabs, the Settings pattern: a rail of sections, one section shown.
 * On a phone the rail and the section are two screens (MasterDetail, C3).
 */
/** The page's Dock selection, handed to the two lists whose rows are its elements (a followed
 *  source; a briefing recipient). The page is the bar's surface. */
interface SourcesDock {
  sel: ReturnType<typeof useDockSelection>;
  surfaceRef: React.RefObject<HTMLDivElement | null>;
}

export function SourcesPage() {
  const { value: tab, onValueChange: setTab, open, back } = useUrlTab("sources");
  /* ELEMENT MODE (owner 2026-11-27): a followed source or a recipient carries no controls of its
     own — a click picks it and the Dock comes under (or over) it with its functions; Esc, a tap on
     empty space or the person's scroll send it away. No home line: the Dock is drawn at a pick. */
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(surfaceRef);
  const dock: SourcesDock = { sel, surfaceRef };
  // CO-PRESENCE: on a narrow pane the sections list comes first; Sources is a step of okuro's guide there.
  const { ref: coSourcesTabRef } = useCopresenceTarget("ui:sources.tab", "Sources");
  const { data: briefing } = useBriefing();
  // THE CHAT'S VIEW (packet v2): which kind of source the user is looking at.
  usePublishViewContext(LEAF_SCOPES.sources, { sources: { kind: tab } });

  return (
    // the Dock's surface (the lists are inside it; nothing between is positioned)
    <div ref={surfaceRef} className="relative flex w-full flex-col gap-6">
      <p className="type-small text-fg-muted">
        Follow creators, links and collections. okuro scans them, transcribes
        what it finds and turns it into todos.
      </p>

      <Tabs value={tab} onValueChange={setTab} orientation="vertical">
        <MasterDetail
          open={open}
          onBack={back}
          backLabel="All sections"
          onReselect={() => setTab(tab)}
          master={
            <TabsList>
              <TabsRailLabel>Sources</TabsRailLabel>
              <TabsTrigger ref={coSourcesTabRef} value="sources">Sources</TabsTrigger>
              <TabsTrigger value="activity">Activity</TabsTrigger>
              <TabsRailLabel>{briefing?.settings.title || "Briefing"}</TabsRailLabel>
              <TabsTrigger value="delivery">Delivery</TabsTrigger>
              <TabsTrigger value="recipients">Recipients</TabsTrigger>
              <TabsTrigger value="design">Design</TabsTrigger>
              <TabsTrigger value="log">Send log</TabsTrigger>
            </TabsList>
          }
          detail={
            <div className="min-w-0 flex-1">
              <TabsContent value="sources">
                <SourcesTab dock={dock} />
              </TabsContent>
              <TabsContent value="activity">
                <ActivityTab />
              </TabsContent>
              <TabsContent value="delivery">
                <DeliveryTab />
              </TabsContent>
              <TabsContent value="recipients">
                <RecipientsTab dock={dock} />
              </TabsContent>
              <TabsContent value="design">
                <DesignTab />
              </TabsContent>
              <TabsContent value="log">
                <SendLogTab />
              </TabsContent>
            </div>
          }
        />
      </Tabs>
    </div>
  );
}

function Spinner() {
  return (
    <div className="flex justify-center py-16 text-fg-muted">
      <Loader2 className="size-5 animate-spin" />
    </div>
  );
}

// ── Sources · data ───────────────────────────────────────────────────

/**
 * The 30 s poll lives in the two tabs that show this data, not in the page:
 * Radix unmounts an inactive TabsContent, so the briefing tabs poll nothing.
 */
function useSourcesStatus() {
  return useQuery({
    queryKey: ["sources", "status"],
    queryFn: sourcesApi.status,
    refetchInterval: usePaneInterval(POLL_MS),
  });
}

// ── Sources tab ──────────────────────────────────────────────────────

function SourcesTab({ dock }: { dock: SourcesDock }) {
  const qc = useQueryClient();
  const interval = usePaneInterval(POLL_MS);

  const { data: listData, isLoading } = useQuery({
    queryKey: ["sources", "list"],
    queryFn: sourcesApi.list,
    refetchInterval: interval,
  });
  const { data: status } = useSourcesStatus();

  const sources = listData?.sources ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["sources"] });

  const addMut = useMutation({
    mutationFn: sourcesApi.add,
    onSuccess: (s) => {
      toast.success(`Following ${s.label ?? s.handle ?? s.url}`);
      invalidate();
    },
    onError: (e: unknown) => toast.error(errMsg(e, "add failed")),
  });

  const enabledMut = useMutation({
    mutationFn: sourcesApi.setEnabled,
    onSuccess: (s) => {
      toast.success(s.enabled ? "Following again" : "Stopped following");
      invalidate();
    },
    onError: (e: unknown) => toast.error(errMsg(e, "update failed")),
  });

  const scanMut = useMutation({
    mutationFn: sourcesApi.scan,
    onSuccess: (r) => {
      if (r.outcome === "error") toast.error(r.error ?? "scan failed");
      else toast.success(`Scanned — ${r.found} found · ${r.new} new`);
      invalidate();
    },
    onError: (e: unknown) => toast.error(errMsg(e, "scan failed")),
  });

  // ---- a source picked: Following (a toggle, in place — the pick stays) · Scan now
  const { sel } = dock;
  const { ref: coSourceActions } = useCopresenceTarget("ui:sources.source-actions", "Source functions");
  const picked = sel.selected?.key.startsWith("source:")
    ? sources.find((x) => `source:${x.id}` === sel.selected!.key)
    : undefined;
  const sourceItems = (x: Source): DockItem[] => {
    const m = "ui:sources.source-actions";
    const on = !!x.enabled;
    return [
      { id: "el:following", icon: on ? BellRing : BellOff, member: m, active: on,
        disabled: enabledMut.isPending && enabledMut.variables?.id === x.id,
        label: on ? "Following — tap to stop following" : "Not following — tap to follow again",
        onSelect: () => enabledMut.mutate({ id: x.id, enabled: !on }) },
      { id: "el:scan", icon: RefreshCw, primary: true, member: m,
        busy: scanMut.isPending && scanMut.variables === x.id, disabled: !on,
        label: on ? "Scan now" : "Scan now — follow it again first",
        onSelect: () => scanMut.mutate(x.id) },
    ];
  };
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items: sourceItems(picked), onClear: (how) => sel.clear(how) }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coSourceActions(el) : undefined), [coSourceActions, showing]);

  return (
    <div className="flex flex-col gap-6">
      {listData && !listData.feature_enabled && (
        <p className="rounded-lg border border-border px-4 py-3 text-sm text-fg-muted">
          Sources are off — scanning runs once{" "}
          <code className="font-mono text-xs">features: sources: true</code> is
          in <code className="font-mono text-xs">~/.okuro/config.yaml</code>
        </p>
      )}

      <AddBar
        submitting={addMut.isPending}
        onSubmit={(p, reset) => addMut.mutate(p, { onSuccess: reset })}
      />

      {status && <HealthStrip status={status} />}

      {isLoading ? (
        <Spinner />
      ) : sources.length === 0 ? (
        <EmptyState
          icon={<Radar className="size-6" />}
          title="Not following anything yet"
          description="Paste a profile link, a video link or an @handle above."
        />
      ) : (
        <SourcesTable sources={sources} />
      )}
              <Dock id="sources" label="Source functions" containerRef={dock.surfaceRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </div>
  );
}

// ── Activity tab ─────────────────────────────────────────────────────

function ActivityTab() {
  const { data: status } = useSourcesStatus();
  return status ? <RecentActivity status={status} /> : <Spinner />;
}

// ── Add bar ──────────────────────────────────────────────────────────

const FIELD =
  "w-full rounded-md border border-border bg-background px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-ring";

/**
 * One input carries the interaction. The pasted value is resolved server-side
 * (pure parsing, no network) and echoed back before Add, so a wrong guess —
 * a profile read as a single link — shows up here rather than as a source
 * that was never polled. The platform select only appears for a bare handle,
 * the one input that cannot name its own platform.
 */
function AddBar({
  submitting,
  onSubmit,
}: {
  submitting: boolean;
  onSubmit: (p: AddPayload, reset: () => void) => void;
}) {
  // CO-PRESENCE: the address field is a step of okuro's guide; Add (or Enter) starts following it.
  const { ref: coAddRef } = useCopresenceTarget("ui:sources.add", "Paste a profile link, a video link, or @handle");
  const [value, setValue] = useState("");
  const [platform, setPlatform] = useState<string>("tiktok");
  const [advanced, setAdvanced] = useState(false);
  const [project, setProject] = useState("");
  const [cadenceH, setCadenceH] = useState("");
  const [expectedMin, setExpectedMin] = useState("");
  const [collection, setCollection] = useState(false);
  const [secretKey, setSecretKey] = useState("");
  const [detected, setDetected] = useState<Detected | null>(null);
  const [detectError, setDetectError] = useState<string | null>(null);
  const [detecting, setDetecting] = useState(false);

  const bare = isBareHandle(value);

  // Debounced detect — 400ms, the same echo delay as the corpora add dialog.
  useEffect(() => {
    const v = value.trim();
    if (!v) {
      setDetected(null);
      setDetectError(null);
      return;
    }
    let cancelled = false;
    setDetecting(true);
    const t = setTimeout(() => {
      sourcesApi
        .detect(v, isBareHandle(v) ? platform : undefined)
        .then((d) => {
          if (cancelled) return;
          setDetected(d);
          setDetectError(null);
        })
        .catch((e: unknown) => {
          if (cancelled) return;
          setDetected(null);
          setDetectError(errMsg(e, "not recognised"));
        })
        .finally(() => !cancelled && setDetecting(false));
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(t);
      setDetecting(false);
    };
  }, [value, platform]);

  const kind: Kind | undefined = collection ? "collection" : detected?.kind;
  const cadenceMin =
    cadenceH.trim() !== "" && Number.isFinite(Number(cadenceH))
      ? Math.round(Number(cadenceH) * 60)
      : undefined;
  const effectiveCadence =
    cadenceMin ?? (kind === "link" ? 0 : DEFAULT_CADENCE_MIN);
  const canSubmit =
    !!detected && !submitting && (!collection || secretKey.trim() !== "");

  const reset = () => {
    setValue("");
    setProject("");
    setCadenceH("");
    setExpectedMin("");
    setCollection(false);
    setSecretKey("");
    setDetected(null);
  };

  const submit = () => {
    if (!canSubmit) return;
    onSubmit(
      {
        source: value.trim(),
        platform: bare ? platform : undefined,
        kind: collection ? "collection" : undefined,
        project: project.trim() || undefined,
        cadence_min: cadenceMin,
        expected_min: expectedMin.trim() ? Number(expectedMin) : undefined,
        secret_key: collection ? secretKey.trim() : undefined,
      },
      reset,
    );
  };

  return (
    <section className="flex flex-col gap-2">
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          submit();
        }}
      >
        <input
          ref={coAddRef}
          className={cn(FIELD, "min-w-0 flex-1")}
          placeholder="Paste a profile link, a video link, or @handle"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
        {bare && (
          <select
            className={cn(FIELD, "w-auto")}
            value={platform}
            onChange={(e) => setPlatform(e.target.value)}
            aria-label="Platform"
          >
            {HANDLE_PLATFORMS.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        )}
        <Button type="submit" disabled={!canSubmit} className="gap-2">
          {submitting ? <Loader2 className="size-4 animate-spin" /> : <Plus />}
          Add
        </Button>
      </form>

      <div className="flex min-h-4 flex-wrap items-center justify-between gap-2 text-xs">
        <span>
          {detecting ? (
            <span className="text-fg-muted">resolving…</span>
          ) : detected && kind ? (
            <span className="inline-flex items-center gap-1 text-success">
              <CircleCheck className="size-3" />
              {kind} · {detected.platform}
              {detected.handle ? ` · @${detected.handle}` : ""} —{" "}
              {effectiveCadence <= 0
                ? "scanned once"
                : `polled every ${cadenceLabel(effectiveCadence)}`}
            </span>
          ) : detectError && value.trim() ? (
            <span className="text-error">{detectError}</span>
          ) : null}
        </span>
        <button
          type="button"
          className="inline-flex items-center gap-1 text-fg-muted hover:text-foreground"
          onClick={() => setAdvanced((a) => !a)}
          aria-expanded={advanced}
        >
          {advanced ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
          Advanced
        </button>
      </div>

      {advanced && (
        <div className="grid grid-cols-2 gap-3 rounded-lg border border-border p-4 md:grid-cols-4">
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">Project</span>
            <input
              className={FIELD}
              placeholder="none"
              value={project}
              onChange={(e) => setProject(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1 text-sm">
            <span className="text-fg-muted">Cadence (hours)</span>
            <input
              className={FIELD}
              type="number"
              min={0}
              step="any"
              placeholder={kind === "link" ? "0 (once)" : "6"}
              value={cadenceH}
              onChange={(e) => setCadenceH(e.target.value)}
            />
          </label>
          <label
            className="flex flex-col gap-1 text-sm"
            title="Fewer items than this in one poll counts as a stale run"
          >
            <span className="text-fg-muted">Expected per poll</span>
            <input
              className={FIELD}
              type="number"
              min={0}
              placeholder="0"
              value={expectedMin}
              onChange={(e) => setExpectedMin(e.target.value)}
            />
          </label>
          <div className="flex flex-col gap-1 text-sm">
            <label className="flex items-center gap-2 text-fg-muted">
              <input
                type="checkbox"
                checked={collection}
                onChange={(e) => setCollection(e.target.checked)}
              />
              Collection
            </label>
            {collection && (
              <input
                className={FIELD}
                placeholder="keyring entry name"
                title="Name of the okuro keyring entry holding the session cookie — never the secret itself"
                value={secretKey}
                onChange={(e) => setSecretKey(e.target.value)}
              />
            )}
          </div>
        </div>
      )}
    </section>
  );
}

// ── Health strip ─────────────────────────────────────────────────────

function HealthStrip({ status }: { status: Status }) {
  const stages = [
    ...STAGE_ORDER,
    ...Object.keys(status.backlog).filter((s) => !STAGE_ORDER.includes(s)),
  ];
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2 rounded-lg border border-border px-4 py-3 text-sm">
      <span className="text-xs font-medium case-label tracking-wider text-fg-muted">
        Health
      </span>
      {HEALTH_ORDER.map((h) => (
        <span key={h} className="inline-flex items-center gap-1.5">
          <StateBadge state={h} error={null} />
          <span className="tabular-nums">{status.sources[h] ?? 0}</span>
        </span>
      ))}
      <span className="text-xs font-medium case-label tracking-wider text-fg-muted">
        Backlog
      </span>
      {stages.map((s) => (
        <span key={s} className="inline-flex items-center gap-1.5">
          <span className="text-fg-muted">{s}</span>
          <span className="tabular-nums">{status.backlog[s] ?? 0}</span>
        </span>
      ))}
    </div>
  );
}

// ── Sources table ────────────────────────────────────────────────────

const TH = "whitespace-nowrap px-3 py-2 text-left text-xs font-medium case-label tracking-wider text-fg-muted";
const TD = "px-3 py-2 align-top";
/** The one column that absorbs width and truncates. Inside a tab detail
 *  column (beside the rail) a fixed max width made every table overflow;
 *  `w-full max-w-0` takes what the compact columns leave, at any pane width. */
const FLUID = "w-full max-w-0";

/** The followed sources. Each row is an element of the page's Dock — Following and Scan now are
 *  its functions there; the row says whether it is followed, in words. */
function SourcesTable({ sources }: { sources: Source[] }) {
  // CO-PRESENCE: the list of followed sources, for okuro's guide.
  const { ref: coListRef } = useCopresenceTarget("ui:sources.list", "Followed sources");
  return (
    <div ref={coListRef} className="overflow-x-auto rounded-lg border border-border">
      <table {...DOCK_GRID("Followed sources")} className="w-full text-sm">
        <thead>
          <tr>
            <th className={TH}>Source</th>
            <th className={TH}>Health</th>
            <th className={TH}>Last poll</th>
            <th className={TH}>Following</th>
          </tr>
        </thead>
        <tbody>
          {sources.map((s) => {
            const name = s.label ?? (s.handle ? `@${s.handle}` : s.url);
            const unhealthy = s.health === "stale" || s.health === "dead";
            return (
              <tr
                key={s.id}
                {...dockRow(`source:${s.id}`, { shape: "row" })}
                className={cn("border-t border-border", !s.enabled && "opacity-60")}
              >
                <td className={cn(TD, FLUID)}>
                  <a
                    href={s.url}
                    target="_blank"
                    rel="noreferrer"
                    className="block truncate font-medium hover:underline"
                    title={s.url}
                  >
                    {name}
                  </a>
                  {unhealthy && s.last_error && (
                    <span className="block truncate text-xs text-error" title={s.last_error}>
                      {s.last_error}
                    </span>
                  )}
                  {/* Platform, kind and project share one meta line: inside the
                      tab detail column (beside the rail) seven columns did not fit. */}
                  <span className="block truncate font-mono text-xs text-fg-muted">
                    {[s.platform, s.kind, s.project].filter(Boolean).join(" · ")}
                  </span>
                </td>
                <td className={TD}>
                  <StateBadge state={s.health} error={s.last_error} />
                </td>
                <td
                  className={cn(TD, "whitespace-nowrap text-fg-muted")}
                  title={s.last_polled_at ? `${s.last_polled_at} UTC` : undefined}
                >
                  {s.last_polled_at ? formatAge(s.last_polled_at) : "never"}
                  <span className="block text-xs text-fg-subtle">
                    {s.cadence_min > 0 ? `every ${cadenceLabel(s.cadence_min)}` : "scanned once"}
                  </span>
                </td>
                <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>
                  {s.enabled ? "following" : "stopped"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ── Recent activity ──────────────────────────────────────────────────

function RecentActivity({ status }: { status: Status }) {
  const [runsOpen, setRunsOpen] = useState(false);
  const items = status.recent_items;
  const runs = status.recent_runs;

  return (
    <section className="flex flex-col gap-3">
      <h2 className="text-xs font-medium case-label tracking-wider text-fg-muted">
        Recent items
      </h2>
      {items.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing found yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={TH}>Item</th>
                <th className={TH}>Stage</th>
                <th className={TH}>Result</th>
              </tr>
            </thead>
            <tbody>
              {items.map((it) => (
                <tr key={it.id} className="border-t border-border">
                  <td className={cn(TD, FLUID)}>
                    <a
                      href={it.url}
                      target="_blank"
                      rel="noreferrer"
                      className="block truncate hover:underline"
                      title={it.url}
                    >
                      {it.title || it.url}
                    </a>
                    <span className="block truncate text-xs text-fg-muted">
                      {it.source_label ?? it.author ?? "—"} · {formatAge(it.updated_at)}
                    </span>
                  </td>
                  <td className={TD}>
                    <StateBadge state={it.stage} error={it.error} />
                  </td>
                  <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>
                    {it.routed_to === "todos" ? "todo" : (it.routed_to ?? "—")}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      <button
        type="button"
        className="inline-flex items-center gap-1 self-start text-xs font-medium case-label tracking-wider text-fg-muted hover:text-foreground"
        onClick={() => setRunsOpen((o) => !o)}
        aria-expanded={runsOpen}
      >
        {runsOpen ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />}
        Recent runs ({runs.length})
      </button>
      {runsOpen &&
        (runs.length === 0 ? (
          <p className="text-sm text-fg-muted">No runs yet.</p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead>
                <tr>
                  <th className={TH}>Source</th>
                  <th className={TH}>Outcome</th>
                  <th className={TH}>Found</th>
                  <th className={TH}>New</th>
                  <th className={TH}>Started</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r, i) => (
                  <tr key={`${r.source_id}-${r.started_at}-${i}`} className="border-t border-border">
                    <td className={TD}>{r.label ?? r.source_id}</td>
                    <td className={TD}>
                      <StateBadge state={r.outcome} error={r.error} />
                    </td>
                    <td className={cn(TD, "tabular-nums")}>{r.found}</td>
                    <td className={cn(TD, "tabular-nums")}>{r.new_items}</td>
                    <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>
                      {formatAge(r.started_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </section>
  );
}

// ── Briefing (the daily email) ───────────────────────────────────────

/**
 * The daily email — who gets it, how it looks, when it goes out, and what it
 * did. Backend: /api/sources/briefing* (same router as above). Every value in
 * `settings` is a STRING (`enabled` is "0"/"1"): the store is key → text.
 * Transport (mail account, keyring entry) is CLI/MCP-only by design.
 */

type BriefingSettings = {
  enabled: string;
  title: string;
  sender_name: string;
  kit: string;
  ground: string;
  send_at: string;
  timezone: string;
  catch_up_hours: string;
  limit: string;
  min_items: string;
  min_score: string;
};

type BriefingRecipient = {
  email: string;
  name: string | null;
  enabled: 0 | 1;
  created_at: string;
};

type Briefing = {
  settings: BriefingSettings;
  transport_ready: boolean;
  recipients: BriefingRecipient[];
  sends: BriefingSend[];
};

type BriefingKit = { id: string; origin: string | null };

type TestResult = {
  outcome: string;
  items: number;
  recipients: number;
  delivered: number;
  subject?: string;
  errors?: string[];
};

const BRIEFING_KEY = ["sources", "briefing"] as const;
const TEST_TO_STORAGE = "okuro.briefing.testTo";
const GROUNDS = [
  { label: "Light", value: "light" },
  { label: "Dark", value: "dark" },
];

/** The preview is HTML with its subject in a header, so it bypasses api(). */
async function fetchPreview(
  kit: string,
  ground: string,
  retried = false,
): Promise<{ subject: string; html: string }> {
  const token = await getToken(retried);
  const res = await fetch(
    `/api/sources/briefing/preview?${new URLSearchParams({ kit, ground })}`,
    { headers: { Authorization: `Bearer ${token}` } },
  );
  if (res.status === 401 && !retried) return fetchPreview(kit, ground, true);
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const d = (await res.json()) as { detail?: unknown };
      if (typeof d.detail === "string") msg = d.detail;
    } catch {
      // not JSON — keep the status text
    }
    throw new ApiError(msg, res.status);
  }
  const raw = res.headers.get("X-Briefing-Subject") ?? "";
  let subject = raw;
  try {
    subject = decodeURIComponent(raw);
  } catch {
    // a malformed escape — show it undecoded rather than nothing
  }
  return { subject, html: await res.text() };
}

const enc = encodeURIComponent;
const briefingApi = {
  get: () => api<Briefing>("/api/sources/briefing"),
  kits: () => api<BriefingKit[]>("/api/sources/briefing/kits"),
  save: (settings: Record<string, string>) =>
    api<Briefing>("/api/sources/briefing/settings", {
      method: "PATCH",
      body: JSON.stringify({ settings }),
    }),
  addRecipient: (p: { email: string; name?: string }) =>
    api<Briefing>("/api/sources/briefing/recipients", {
      method: "POST",
      body: JSON.stringify(p),
    }),
  setRecipient: ({ email, enabled }: { email: string; enabled: boolean }) =>
    api<Briefing>(`/api/sources/briefing/recipients/${enc(email)}`, {
      method: "PATCH",
      body: JSON.stringify({ enabled }),
    }),
  removeRecipient: (email: string) =>
    api<Briefing>(`/api/sources/briefing/recipients/${enc(email)}`, {
      method: "DELETE",
    }),
  test: (to: string[]) =>
    api<TestResult>("/api/sources/briefing/test", {
      method: "POST",
      body: JSON.stringify({ to }),
    }),
};

function readStored(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function writeStored(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // private window / blocked storage — the field just won't be remembered
  }
}

const SUB_LABEL = "text-xs font-medium case-label tracking-wider text-fg-muted";

/**
 * One briefing query (BRIEFING_KEY) feeds every briefing tab and the rail
 * label, so a mutation in one tab refreshes them all.
 */
function useBriefing() {
  return useQuery({
    queryKey: BRIEFING_KEY,
    queryFn: briefingApi.get,
    refetchOnWindowFocus: true,
  });
}

/** Every mutation answers with the full GET shape — use it, then refetch. */
function useBriefingSettle() {
  const qc = useQueryClient();
  return (next: Briefing) => {
    qc.setQueryData(BRIEFING_KEY, next);
    qc.invalidateQueries({ queryKey: BRIEFING_KEY });
  };
}

function useBriefingSave() {
  const settle = useBriefingSettle();
  return useMutation({
    mutationFn: briefingApi.save,
    onSuccess: (next) => {
      toast.success("Briefing saved");
      settle(next);
    },
    onError: (e: unknown) => toast.error(errMsg(e, "save failed")),
  });
}

// ── Briefing · delivery tab ──────────────────────────────────────────

function DeliveryTab() {
  const { data: b } = useBriefing();
  const saveMut = useBriefingSave();

  if (!b) return <Spinner />;
  const s = b.settings;
  const enabled = s.enabled === "1";
  const last = lastRealSend(b.sends);

  return (
    <div className="flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Switch
          checked={enabled}
          disabled={saveMut.isPending}
          onCheckedChange={(v) => saveMut.mutate({ enabled: v ? "1" : "0" })}
          aria-label={enabled ? "Stop the daily briefing" : "Start the daily briefing"}
        />
        <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-fg-muted">
          <span>
            {enabled ? `Next send: ${s.send_at} ${s.timezone}` : "Off — nothing is sent"}
          </span>
          <span className="inline-flex items-center gap-1.5">
            Last send:
            {last ? (
              <>
                <StateBadge state={last.outcome} error={last.error} />
                <span title={`${last.sent_at} UTC`}>{formatAge(last.sent_at)}</span>
              </>
            ) : (
              <span>none yet</span>
            )}
          </span>
        </span>
      </div>

      {!b.transport_ready && (
        <p className="rounded-lg border border-border px-4 py-3 text-sm text-fg-muted">
          Mail is not configured yet — nothing can be delivered until it is:{" "}
          <code className="font-mono text-xs">
            okuro sources briefing set mail_user=… password_key=…
          </code>
        </p>
      )}

      <ScheduleForm
        settings={s}
        saving={saveMut.isPending}
        onSave={(patch, reset) => saveMut.mutate(patch, { onSuccess: reset })}
      />
    </div>
  );
}

// ── Briefing · recipients / design / log tabs ────────────────────────

function RecipientsTab({ dock }: { dock: SourcesDock }) {
  const { data: b } = useBriefing();
  const settle = useBriefingSettle();
  return b ? <Recipients briefing={b} onSettled={settle} dock={dock} /> : <Spinner />;
}

function DesignTab() {
  const qc = useQueryClient();
  const { data: b } = useBriefing();
  const saveMut = useBriefingSave();
  if (!b) return <Spinner />;
  return (
    <div className="flex flex-col gap-6">
      <DesignPicker
        settings={b.settings}
        saving={saveMut.isPending}
        onSave={(patch) => saveMut.mutate(patch)}
      />
      <TestSend onSent={() => qc.invalidateQueries({ queryKey: BRIEFING_KEY })} />
    </div>
  );
}

function SendLogTab() {
  const { data: b } = useBriefing();
  return b ? <SendLog sends={b.sends} /> : <Spinner />;
}

// ── Briefing · recipients ────────────────────────────────────────────

function Recipients({
  briefing,
  onSettled,
  dock,
}: {
  briefing: Briefing;
  onSettled: (b: Briefing) => void;
  dock: SourcesDock;
}) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  // DELETE WITH UNDO (owner 2026-11-27): the recipient leaves the list at once; the DELETE is sent
  // when the Dock's toast is gone "ended", "undone" brings it back untouched
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const unhide = useCallback((email: string) => setHidden((h) => {
    const next = new Set(h);
    next.delete(email);
    return next;
  }), []);
  const recipients = briefing.recipients.filter((r) => !hidden.has(r.email));
  const on = recipients.filter((r) => r.enabled).length;

  const addMut = useMutation({
    mutationFn: briefingApi.addRecipient,
    onSuccess: (next) => {
      setEmail("");
      setName("");
      onSettled(next);
    },
    onError: (e: unknown) => toast.error(errMsg(e, "add failed")),
  });
  const toggleMut = useMutation({
    mutationFn: briefingApi.setRecipient,
    onSuccess: onSettled,
    onError: (e: unknown) => toast.error(errMsg(e, "update failed")),
  });
  const removeMut = useMutation({
    mutationFn: briefingApi.removeRecipient,
    onSuccess: (next, email) => {
      onSettled(next);
      unhide(email);
    },
    onError: (e: unknown, email) => {
      unhide(email);
      toast.error(errMsg(e, "delete failed — the recipient is back in the list"));
    },
  });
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
  const dockToast = useDockToast();
  const deleteWithUndo = (address: string) => {
    setHidden((h) => new Set([...h, address]));
    pending.current.set(address, () => removeMut.mutate(address));
    dockToast(`Deleted ${address}`, {
      action: { label: "Undo", onClick: () => unhide(address) },
      onGone: (how) => {
        const send = pending.current.get(address);
        pending.current.delete(address);
        if (how === "ended") send?.();
      },
    });
  };

  // ---- a recipient picked: Delete (Undo) · Receives (a toggle in place — the pick stays)
  const { sel } = dock;
  const { ref: coRecipientActions } = useCopresenceTarget("ui:sources.recipient-actions", "Recipient functions");
  const picked = sel.selected?.key.startsWith("recipient:")
    ? recipients.find((r) => `recipient:${r.email}` === sel.selected!.key)
    : undefined;
  const recipientItems = (r: (typeof recipients)[number]): DockItem[] => {
    const m = "ui:sources.recipient-actions";
    const receives = !!r.enabled;
    return [
      { id: "el:delete", icon: Trash2, member: m, label: "Delete — Undo in the message",
        onSelect: () => { sel.clear("Delete"); deleteWithUndo(r.email); } },
      { id: "el:receives", icon: receives ? Mail : MailX, primary: true, member: m, active: receives,
        disabled: toggleMut.isPending && toggleMut.variables?.email === r.email,
        label: receives ? `Receives the briefing — tap to stop sending to ${r.email}` : `Paused — tap to send to ${r.email} again`,
        onSelect: () => toggleMut.mutate({ email: r.email, enabled: !receives }) },
    ];
  };
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items: recipientItems(picked), onClear: (how) => sel.clear(how) }
    : null;
  // the line's co-presence target only while a line shows (at home the bar is empty and inert)
  const showing = !!dockSelection;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing ? coRecipientActions(el) : undefined), [coRecipientActions, showing]);

  return (
    <div className="flex flex-col gap-2">
      <p className="type-small tabular-nums text-fg-muted">
        {on} / {recipients.length} enabled
      </p>
      <div className="overflow-x-auto rounded-lg border border-border">
        <table {...DOCK_GRID("Recipients")} className="w-full text-sm">
          <thead>
            <tr>
              <th className={TH}>Email</th>
              <th className={TH}>Name</th>
              <th className={TH}>Receives</th>
            </tr>
          </thead>
          <tbody>
            {recipients.map((r) => (
              // an element of the page's Dock: Receives · Delete are its functions there
              <tr
                key={r.email}
                {...dockRow(`recipient:${r.email}`, { shape: "row" })}
                className={cn("border-t border-border", !r.enabled && "opacity-60")}
              >
                <td className={cn(TD, "font-mono text-xs")}>{r.email}</td>
                <td className={cn(TD, "text-fg-muted")}>{r.name || "—"}</td>
                <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>{r.enabled ? "receives" : "paused"}</td>
              </tr>
            ))}
            <tr className="border-t border-border">
              <td className={TD}>
                <input
                  className={FIELD}
                  type="email"
                  placeholder="name@example.com"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && email.trim()) {
                      addMut.mutate({ email: email.trim(), name: name.trim() || undefined });
                    }
                  }}
                  aria-label="New recipient email"
                />
              </td>
              <td className={TD}>
                <input
                  className={FIELD}
                  placeholder="name (optional)"
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  aria-label="New recipient name"
                />
              </td>
              <td className={TD}>
                <Button
                  size="sm"
                  className="gap-1"
                  disabled={!email.trim() || addMut.isPending}
                  onClick={() =>
                    addMut.mutate({ email: email.trim(), name: name.trim() || undefined })
                  }
                >
                  {addMut.isPending ? <Loader2 className="size-4 animate-spin" /> : <Plus />}
                  Add
                </Button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
              <Dock id="sources-recipients" label="Recipient functions" containerRef={dock.surfaceRef} groups={[]}
          selection={dockSelection} rootRef={dockRoot} />
    </div>
  );
}

// ── Briefing · design + live preview ─────────────────────────────────

function DesignPicker({
  settings,
  saving,
  onSave,
}: {
  settings: BriefingSettings;
  saving: boolean;
  onSave: (patch: Record<string, string>) => void;
}) {
  // null = follow what is saved; a pick overrides it until saved.
  const [kitPick, setKitPick] = useState<string | null>(null);
  const [groundPick, setGroundPick] = useState<string | null>(null);
  const kit = kitPick ?? settings.kit;
  const ground = groundPick ?? settings.ground;
  const dirty = kit !== settings.kit || ground !== settings.ground;

  const { data: kits } = useQuery({
    queryKey: [...BRIEFING_KEY, "kits"],
    queryFn: briefingApi.kits,
    staleTime: 5 * 60_000,
  });
  const preview = useQuery({
    queryKey: [...BRIEFING_KEY, "preview", kit, ground],
    queryFn: () => fetchPreview(kit, ground),
    placeholderData: keepPreviousData,
    refetchOnWindowFocus: false,
  });

  const kitIds = kits?.map((k) => k.id) ?? [];
  if (!kitIds.includes(settings.kit)) kitIds.unshift(settings.kit);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-3">
        <select
          className={cn(FIELD, "w-auto")}
          value={kit}
          onChange={(e) => setKitPick(e.target.value)}
          aria-label="Design system"
        >
          {kitIds.map((id) => (
            <option key={id} value={id}>
              {id}
            </option>
          ))}
        </select>
        <Segmented
          options={GROUNDS}
          value={ground}
          onChange={setGroundPick}
          ariaLabel="Ground"
        />
        <Button
          size="sm"
          disabled={!dirty || saving}
          onClick={() => onSave({ kit, ground })}
        >
          Save design
        </Button>
        {dirty && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setKitPick(null);
              setGroundPick(null);
            }}
          >
            Revert
          </Button>
        )}
      </div>

      <div className="flex min-h-5 items-center gap-2 text-sm">
        {preview.isFetching && <Loader2 className="size-3 animate-spin text-fg-muted" />}
        {preview.error ? (
          <span className="text-error">{errMsg(preview.error, "preview failed")}</span>
        ) : preview.data ? (
          <span className="truncate">
            <span className="text-fg-muted">Subject: </span>
            {preview.data.subject}
          </span>
        ) : null}
      </div>
      {preview.data && (
        <iframe
          title="Email preview"
          sandbox=""
          srcDoc={preview.data.html}
          className="h-160 w-full rounded-lg border border-border"
        />
      )}
    </div>
  );
}

// ── Briefing · test send ─────────────────────────────────────────────

function TestSend({ onSent }: { onSent: () => void }) {
  const [to, setTo] = useState(() => readStored(TEST_TO_STORAGE));
  const [result, setResult] = useState<TestResult | null>(null);
  const addresses = parseAddresses(to);

  const testMut = useMutation({
    mutationFn: briefingApi.test,
    onSuccess: (r) => {
      setResult(r);
      onSent();
    },
    onError: (e: unknown) => toast.error(errMsg(e, "test send failed")),
  });

  return (
    <div className="flex flex-col gap-2">
      <h3 className={SUB_LABEL}>Send test</h3>
      <form
        className="flex flex-wrap items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (!addresses.length) return;
          writeStored(TEST_TO_STORAGE, to);
          setResult(null);
          testMut.mutate(addresses);
        }}
      >
        <input
          className={cn(FIELD, "min-w-0 flex-1")}
          placeholder="a@example.com, b@example.com"
          value={to}
          onChange={(e) => setTo(e.target.value)}
          aria-label="Test recipients"
        />
        <Button
          type="submit"
          variant="outline"
          className="gap-2"
          disabled={!addresses.length || testMut.isPending}
        >
          {testMut.isPending ? <Loader2 className="size-4 animate-spin" /> : <Send />}
          Send test
        </Button>
      </form>
      <p className="text-xs text-fg-muted">
        Goes only to these addresses — the saved design and settings, marked as
        a test. Nothing is taken off the queue.
      </p>
      {result && (
        <div className="flex flex-col gap-1 text-sm">
          <span className="inline-flex flex-wrap items-center gap-2">
            <StateBadge state={result.outcome} error={null} />
            <span className="tabular-nums">
              {result.delivered} / {result.recipients} delivered · {result.items} items
            </span>
            {result.subject && <span className="text-fg-muted">· {result.subject}</span>}
          </span>
          {result.errors?.map((e, i) => (
            <span key={i} className="text-xs text-error">
              {e}
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// ── Briefing · schedule & content ────────────────────────────────────

const SCHEDULE_FIELDS: {
  key: keyof BriefingSettings;
  label: string;
  type?: "time" | "number";
  hint?: string;
}[] = [
  { key: "send_at", label: "Send at", type: "time" },
  { key: "timezone", label: "Timezone", hint: "IANA name, e.g. Europe/Zurich" },
  {
    key: "catch_up_hours",
    label: "Catch-up (h)",
    type: "number",
    hint: "A missed send may still go out this long after send time, never later",
  },
  { key: "limit", label: "Items per email", type: "number" },
  {
    key: "min_items",
    label: "Min items",
    type: "number",
    hint: "Fewer qualifying items → no email; they wait for the next day",
  },
  {
    key: "min_score",
    label: "Min score",
    type: "number",
    hint: "Importance an item needs to make the briefing",
  },
  { key: "title", label: "Title" },
  { key: "sender_name", label: "Sender name" },
];

function ScheduleForm({
  settings,
  saving,
  onSave,
}: {
  settings: BriefingSettings;
  saving: boolean;
  onSave: (patch: Record<string, string>, reset: () => void) => void;
}) {
  const [draft, setDraft] = useState<Record<string, string>>({});
  const patch = changedSettings(draft, settings);
  const dirty = Object.keys(patch).length > 0;

  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(e) => {
        e.preventDefault();
        if (dirty) onSave(patch, () => setDraft({}));
      }}
    >
      <h3 className={SUB_LABEL}>Schedule &amp; content</h3>
      <div className="grid grid-cols-2 gap-3 rounded-lg border border-border p-4 md:grid-cols-4">
        {SCHEDULE_FIELDS.map((f) => (
          <label key={f.key} className="flex flex-col gap-1 text-sm" title={f.hint}>
            <span className="text-fg-muted">{f.label}</span>
            <input
              className={FIELD}
              type={f.type ?? "text"}
              min={f.type === "number" ? 0 : undefined}
              value={draft[f.key] ?? settings[f.key]}
              onChange={(e) => setDraft((d) => ({ ...d, [f.key]: e.target.value }))}
            />
          </label>
        ))}
      </div>
      <div className="flex items-center gap-2">
        <Button type="submit" size="sm" disabled={!dirty || saving}>
          Save
        </Button>
        {dirty && (
          <Button type="button" variant="ghost" size="sm" onClick={() => setDraft({})}>
            Revert
          </Button>
        )}
      </div>
    </form>
  );
}

// ── Briefing · send log ──────────────────────────────────────────────

function SendLog({ sends }: { sends: BriefingSend[] }) {
  return (
    <div className="flex flex-col gap-2">
      {sends.length === 0 ? (
        <p className="text-sm text-fg-muted">Nothing sent yet.</p>
      ) : (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className={TH}>Sent</th>
                <th className={TH}>Outcome</th>
                <th className={TH}>Delivered</th>
                <th className={TH}>Items · design</th>
              </tr>
            </thead>
            <tbody>
              {sends.map((r) => (
                <tr key={r.id} className="border-t border-border">
                  <td
                    className={cn(TD, "whitespace-nowrap text-fg-muted")}
                    title={`${r.sent_at} UTC`}
                  >
                    {formatAge(r.sent_at)}
                    {!!r.test && (
                      <Badge variant="outline" className="ml-2">
                        test
                      </Badge>
                    )}
                  </td>
                  <td className={cn(TD, FLUID)}>
                    <StateBadge state={r.outcome} error={r.error} />
                    {r.error && (
                      <span
                        className={cn(
                          "mt-1 block truncate text-xs",
                          r.outcome === "skipped" ? "text-fg-muted" : "text-error",
                        )}
                        title={r.error}
                      >
                        {r.error}
                      </span>
                    )}
                  </td>
                  <td className={cn(TD, "whitespace-nowrap tabular-nums")}>
                    {r.delivered} / {r.recipients}
                  </td>
                  <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>
                    <span className="tabular-nums">{r.items}</span> · {r.kit ?? "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
