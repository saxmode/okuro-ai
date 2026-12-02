import { Fragment, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type DragEvent, type FormEvent, type ReactNode } from "react";
import { knowCorporaScope, usePublishViewContext } from "@/shell/chat/view-context";
import { Link, useNavigate } from "react-router";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowRight, Download, Telescope, Loader2, Play, Plus, RefreshCw, Trash2, Upload, X } from "lucide-react";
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
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { EmptyState } from "@/components/ui/empty-state";
import { FieldLabel } from "@/components/ui/form-primitives";
import { Input } from "@/components/ui/input";
import { MetricCard } from "@/components/ui/metric-card";
import { Segmented } from "@/components/ui/segmented";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import { TH, THEAD_ROW } from "@/components/schedule/cells";
import { ProjectSelect } from "@/components/knowledge/project-select";
import {
  attachHintOf,
  authorsLine,
  CADENCE_CRON,
  cadenceLabel,
  capsLine,
  channelLabel,
  channelOf,
  cloudCalls,
  discoverApi,
  estimateLine,
  firstUrl,
  isSourceRefusal,
  licenceHasConditions,
  INTENT_CHANNELS,
  originLabel,
  parseTerms,
  qualityLine,
  rebuildCost,
  refusalText,
  intentsFromLine,
  runStrip,
  sourceErrorLines,
  termsText,
  tierLabel,
  tierOf,
  tierTone,
  watchSummaryLine,
  type AttachHint,
  type Cadence,
  type Candidate,
  type CandidateFilter,
  type DiscoverEstimate,
  type DiscoverRunResponse,
  type DiscoverSource,
  type Intent,
  type IntentChannel,
  type IntentPatch,
  type TierFilter,
  type Watch,
  type WatchMode,
} from "@/lib/discover-api";
import { isNotAvailable } from "@/lib/files-api";
import { JobProgress } from "@/components/jobs/job-progress";
import { jobFile, splitJob, succeeded, type Job, type JobHandle } from "@/lib/jobs-api";
import { formatAge, formatBytes } from "@/lib/format";
import { cn } from "@/lib/utils";
import type { ColorClass } from "@/types/api";

/**
 * KNOW/CORPORA · DISCOVER — open-licence books, papers and standards that
 * match what a project works on. Review them, ingest the useful ones, and
 * keep a watch that searches again on a schedule. Mounted by
 * `shell/mounts/know-corpora.tsx`.
 *
 * Backend: /api/library/discover/* and /api/library/watches
 * (src/okuro/web/app.py → okuro.library.discover). Every button that can
 * spend shows its cloud-call count before the click. A route the running
 * backend does not have yet (404/405) renders a plain "not available yet".
 */

const fileDetailPath = (id: string) => `/know/corpora/${encodeURIComponent(id)}?view=files`;
const GAPS_PATH = "/know/corpora?view=gaps";

const H2 = "text-xs font-medium case-label tracking-wider text-fg-muted";
const TD = "px-3 py-2 align-top";

const KEY = {
  sources: ["library-discover", "sources"] as const,
  intents: (p: string) => ["library-discover", "intents", p] as const,
  estimate: (p: string) => ["library-discover", "estimate", p] as const,
  candidates: (p: string) => ["library-discover", "candidates", p] as const,
  watches: (p: string) => ["library-discover", "watches", p] as const,
};

/** A missing route will not appear on a retry. */
const retry = (count: number, err: unknown) => !isNotAvailable(err) && count < 2;

function actionFailed(title: string) {
  return (err: unknown) =>
    toast.error(title, {
      description: isNotAvailable(err)
        ? "This okuro does not have that action yet."
        : err instanceof Error
          ? err.message
          : undefined,
    });
}

const STATUS_OPTIONS: { label: string; value: CandidateFilter }[] = [
  { label: "New", value: "new" },
  { label: "Ingested", value: "ingested" },
  { label: "Dismissed", value: "dismissed" },
  { label: "Failed", value: "failed" },
  { label: "All", value: "all" },
];

const MODE_TONE: Record<WatchMode, ColorClass> = { suggest: "info", auto: "accent" };

/** "gate" = the backend's quality gate (default: reviewed only); retracted is never offered. */
const TIER_OPTIONS: { label: string; value: TierFilter }[] = [
  { label: "Reviewed", value: "gate" },
  { label: "Preprints", value: "preprint" },
  { label: "Unknown", value: "unknown" },
  { label: "All", value: "all" },
];

type ChannelFilter = "both" | IntentChannel;

const CHANNEL_OPTIONS: { label: string; value: ChannelFilter }[] = [
  { label: "Both", value: "both" },
  ...INTENT_CHANNELS.map((c) => ({ label: channelLabel(c), value: c })),
];

const CHANNEL_TONE: Record<IntentChannel, ColorClass> = { work: "info", interest: "accent" };

/** The page's ONE Dock, handed to the two lists whose rows are its elements: a candidate (Dismiss ·
 *  Ingest, or Open) and a watch (Remove · Run now). The page is the bar's surface; each list builds
 *  its own line from its own state and hands it up (`publish`), so a pick moves from a candidate to a
 *  watch in one glide of the one bar. */
interface DiscoverDock {
  sel: ReturnType<typeof useDockSelection>;
  publish(list: DockList, line: DockSelection | null): void;
}
type DockList = "candidates" | "watches";

/** A list hands its line to the page's Dock when what the line SHOWS changed (its key, element, and
 *  each item's id · label · state) — never on every render: a handed-up line re-renders the page,
 *  which renders the list again. The functions it holds act on the list's state through setters and
 *  stable mutations, so the line handed up last is never stale in what it does. */
function usePublishLine(dock: DiscoverDock, list: DockList, line: DockSelection | null) {
  const { publish } = dock;
  const shows = line
    ? `${line.key}|${line.items.map((i) => `${i.id}:${i.label}:${i.disabled ? 1 : 0}:${i.busy ? 1 : 0}`).join(",")}`
    : "";
  const element = line?.element ?? null;
  const latest = useRef(line);
  latest.current = line;
  useLayoutEffect(() => { publish(list, latest.current); }, [publish, list, shows, element]);
  useEffect(() => () => publish(list, null), [publish, list]);
}

export function LibraryDiscoverPage() {
  const [project, setProject] = useState("");
  usePublishViewContext(knowCorporaScope("discover"), { mode: "librarian", project: project || undefined });
  /* ELEMENT MODE (owner 2026-11-27): a candidate or a watch carries no buttons of its own — a click
     picks it and the Dock comes under (or over) it with its answers; j / k walks a list (fast triage,
     Q1 A); Esc, a tap on empty space or the person's scroll send it away. Nothing at home: the bar
     there is empty and invisible, and flies in on a pick. */
  const surfaceRef = useRef<HTMLDivElement | null>(null);
  const sel = useDockSelection(surfaceRef);
  const [lines, setLines] = useState<Record<DockList, DockSelection | null>>({ candidates: null, watches: null });
  const publish = useCallback((list: DockList, line: DockSelection | null) =>
    setLines((l) => (l[list] === line ? l : { ...l, [list]: line })), []);
  const dock: DiscoverDock = { sel, publish };
  const selection = lines.candidates ?? lines.watches;
  // the line's co-presence target only while that line shows (at home the bar is empty and inert)
  const { ref: coCandidateActions } = useCopresenceTarget("ui:discover.candidate-actions", "Ingest or dismiss a candidate");
  const { ref: coWatchActions } = useCopresenceTarget("ui:discover.watch-actions", "Run or remove a watch");
  const showing: DockList | null = lines.candidates ? "candidates" : lines.watches ? "watches" : null;
  const dockRoot = useCallback((el: HTMLElement | null) => (showing === "candidates" ? coCandidateActions(el)
    : showing === "watches" ? coWatchActions(el) : undefined), [showing, coCandidateActions, coWatchActions]);

  return (
    // the page is the Dock's surface
    <div ref={surfaceRef} className="relative flex w-full flex-col gap-8">
      <section className="flex flex-wrap items-end gap-3">
        <ProjectSelect id="discover-project" value={project} onChange={setProject} />
      </section>
      {!project ? (
        <EmptyState
          icon={<Telescope className="size-6" />}
          title="Pick a project"
          description="Discover searches open-licence books, papers and standards for what a project works on. Nothing is downloaded until you choose Ingest or add an auto watch."
        />
      ) : (
        <DiscoverBody key={project} project={project} dock={dock} />
      )}
      {/* THE PAGE'S ONE DOCK — at a picked candidate or watch */}
      <Dock id="discover" label="Discover functions" containerRef={surfaceRef} groups={[]}
        selection={selection} rootRef={dockRoot} />
    </div>
  );
}

function DiscoverBody({ project, dock }: { project: string; dock: DiscoverDock }) {
  const sources = useQuery({ queryKey: KEY.sources, queryFn: discoverApi.sources, retry, staleTime: 60_000 });
  const intents = useQuery({ queryKey: KEY.intents(project), queryFn: () => discoverApi.intents(project), retry });
  const [channel, setChannel] = useState<ChannelFilter>("both");
  const channels = channel === "both" ? undefined : [channel];
  const estimate = useQuery({
    queryKey: [...KEY.estimate(project), channel],
    queryFn: () => discoverApi.estimate(project, channels),
    retry,
  });

  const all = useMemo(() => sources.data?.sources ?? [], [sources.data]);
  const enabledNames = useMemo(() => all.filter((s) => s.enabled).map((s) => s.name), [all]);
  const [pickedOverride, setPicked] = useState<string[] | null>(null);
  const picked = pickedOverride ?? enabledNames;
  const [status, setStatus] = useState<CandidateFilter>("new");

  if (isNotAvailable(intents.error) || isNotAvailable(sources.error)) {
    return (
      <EmptyState
        icon={<Telescope className="size-6" />}
        title="Discover is not available yet"
        description="The running okuro has no discover routes. This page fills in once an okuro with discover is installed and restarted."
      />
    );
  }

  return (
    <>
      <IntentsSection project={project} query={intents} estimate={estimate.data} />
      <SourcesSection
        sources={all}
        loading={sources.isLoading}
        picked={picked}
        onChange={setPicked}
      />
      <SearchSection
        project={project}
        estimate={estimate.data}
        estimating={estimate.isLoading}
        picked={picked}
        allPicked={picked.length === enabledNames.length}
        channel={channel}
        onChannel={setChannel}
        onDone={() => setStatus("new")}
      />
      <CandidatesSection project={project} status={status} onStatus={setStatus} dock={dock} />
      <WatchesSection project={project} sources={all} dock={dock} />
    </>
  );
}

// ── What to look for ─────────────────────────────────────────────────

function IntentsSection({
  project,
  query,
  estimate,
}: {
  project: string;
  query: { data?: { intents: Intent[] }; isLoading: boolean; error: unknown };
  estimate: DiscoverEstimate | undefined;
}) {
  const qc = useQueryClient();
  const rows = query.data?.intents ?? [];

  const rebuild = useMutation({
    mutationFn: () => discoverApi.rebuild(project),
    onSuccess: (res) => {
      qc.setQueryData(KEY.intents(project), { intents: res.intents });
      void qc.invalidateQueries({ queryKey: KEY.estimate(project) });
      toast.success(`${res.intents.length} topics rebuilt`, { description: cloudCalls(res.llm_calls) });
    },
    onError: actionFailed("Rebuild failed"),
  });

  const patch = useMutation({
    mutationFn: ({ id, body }: { id: string; body: IntentPatch }) => discoverApi.patchIntent(id, body),
    onSuccess: ({ intent }) => {
      qc.setQueryData<{ intents: Intent[] }>(KEY.intents(project), (old) =>
        old ? { intents: old.intents.map((i) => (i.id === intent.id ? intent : i)) } : old,
      );
    },
    onError: actionFailed("Not saved"),
  });

  return (
    <section className="flex flex-col gap-3" aria-labelledby="discover-intents">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="discover-intents" className={H2}>
          What to look for
        </h2>
        <Button
          size="sm"
          variant="outline"
          disabled={rebuild.isPending || !estimate}
          onClick={() => rebuild.mutate()}
        >
          {rebuild.isPending ? <Loader2 className="animate-spin" /> : <RefreshCw />} Rebuild
        </Button>
        <span className="text-sm text-fg-muted">
          {cloudCalls(rebuildCost(estimate))} · Your edits stay until you rebuild.
        </span>
      </div>

      {query.isLoading ? (
        <Spinner />
      ) : rows.length === 0 ? (
        <EmptyState
          bare
          title="No topics yet"
          description="Rebuild reads the project's charter, open needs and roles and turns them into search topics. Search now also builds them on its first run."
        />
      ) : (
        <div className="overflow-x-auto rounded-lg border border-border">
          <table className="w-full text-xs" data-testid="discover-intents">
            <thead className="border-b border-border bg-surface">
              <tr className={THEAD_ROW}>
                <th className={TH}>Topic</th>
                <th className={TH}>Channel</th>
                <th className={TH}>Keywords</th>
                <th className={TH}>Kinds</th>
                <th className={TH}>From</th>
                <th className={TH}>On</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((i) => (
                <tr key={i.id} className={cn("border-t border-border-subtle", !i.enabled && "opacity-60")}>
                  <td className={TD} title={i.rationale || undefined}>
                    <span className="font-medium text-fg">{i.topic}</span>
                    {i.edited && <span className="text-fg-muted"> · edited</span>}
                  </td>
                  <td className={TD} data-testid="discover-intent-channel">
                    <StatusBadge tone={CHANNEL_TONE[channelOf(i)]} label={channelLabel(channelOf(i))} />
                  </td>
                  <td className={cn(TD, "min-w-field-xs")}>
                    <KeywordsEditor
                      key={termsText(i.keywords)}
                      intent={i}
                      saving={patch.isPending && patch.variables?.id === i.id}
                      onSave={(keywords) => patch.mutate({ id: i.id, body: { keywords } })}
                    />
                  </td>
                  <td className={cn(TD, "text-fg-muted")}>{i.kinds.join(", ") || "any"}</td>
                  <td className={cn(TD, "text-fg-muted")}>
                    {i.origin.length ? i.origin.map(originLabel).join(" · ") : "—"}
                  </td>
                  <td className={TD}>
                    <Switch
                      size="sm"
                      checked={i.enabled}
                      aria-label={`Search for ${i.topic}`}
                      onCheckedChange={(enabled) => patch.mutate({ id: i.id, body: { enabled } })}
                    />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function KeywordsEditor({
  intent,
  saving,
  onSave,
}: {
  intent: Intent;
  saving: boolean;
  onSave: (keywords: string[]) => void;
}) {
  const saved = termsText(intent.keywords);
  const [text, setText] = useState(saved);
  const dirty = termsText(parseTerms(text)) !== saved;
  const extra = [
    intent.must_terms.length ? `must: ${termsText(intent.must_terms)}` : null,
    intent.exclude_terms.length ? `not: ${termsText(intent.exclude_terms)}` : null,
  ].filter(Boolean);

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (dirty && !saving) onSave(parseTerms(text));
  };

  return (
    <form className="flex flex-col gap-1" onSubmit={submit}>
      <div className="flex items-center gap-2">
        <Input
          value={text}
          onChange={(e) => setText(e.target.value)}
          aria-label={`Keywords for ${intent.topic}`}
          placeholder="comma, separated, words"
          className="h-8 text-xs"
        />
        {dirty && (
          <Button type="submit" size="sm" disabled={saving}>
            {saving && <Loader2 className="animate-spin" />} Save
          </Button>
        )}
      </div>
      {extra.length > 0 && <span className="text-fg-muted">{extra.join(" · ")}</span>}
    </form>
  );
}

// ── Sources ──────────────────────────────────────────────────────────

function SourcesSection({
  sources,
  loading,
  picked,
  onChange,
}: {
  sources: DiscoverSource[];
  loading: boolean;
  picked: string[];
  onChange: (next: string[]) => void;
}) {
  return (
    <section className="flex flex-col gap-3" aria-labelledby="discover-sources">
      <h2 id="discover-sources" className={H2}>
        Sources
      </h2>
      {loading ? (
        <Spinner />
      ) : sources.length === 0 ? (
        <p className="text-sm text-fg-muted">
          No sources are set up. The backend lists them here once it has any.
        </p>
      ) : (
        <SourceChecks sources={sources} picked={picked} onChange={onChange} name="search" />
      )}
    </section>
  );
}

function SourceChecks({
  sources,
  picked,
  onChange,
  name,
}: {
  sources: DiscoverSource[];
  picked: string[];
  onChange: (next: string[]) => void;
  name: string;
}) {
  const toggle = (source: string, on: boolean) =>
    onChange(on ? [...picked, source] : picked.filter((p) => p !== source));
  return (
    <ul className="flex flex-col gap-2" data-testid={`discover-sources-${name}`}>
      {sources.map((s) => (
        <li key={s.name}>
          <label className={cn("flex items-start gap-2 text-sm", !s.enabled && "opacity-50")}>
            <input
              type="checkbox"
              className="mt-1"
              disabled={!s.enabled}
              checked={s.enabled && picked.includes(s.name)}
              onChange={(e) => toggle(s.name, e.target.checked)}
            />
            <span className="flex flex-col">
              <span className="text-fg">
                {s.name}
                <span className="text-fg-muted"> · {s.kinds.join(", ")}</span>
              </span>
              {s.note && (
                <span className="text-xs text-fg-muted">{s.enabled ? s.note : `Off: ${s.note}`}</span>
              )}
            </span>
          </label>
        </li>
      ))}
    </ul>
  );
}

// ── Search now ───────────────────────────────────────────────────────

function SearchSection({
  project,
  estimate,
  estimating,
  picked,
  allPicked,
  channel,
  onChannel,
  onDone,
}: {
  project: string;
  estimate: DiscoverEstimate | undefined;
  estimating: boolean;
  picked: string[];
  allPicked: boolean;
  channel: ChannelFilter;
  onChannel: (c: ChannelFilter) => void;
  onDone: () => void;
}) {
  const qc = useQueryClient();
  const [last, setLast] = useState<DiscoverRunResponse | null>(null);
  /** a run whose estimate was over 120 s answers 202: a library_discover job */
  const [runJob, setRunJob] = useState<(JobHandle & { settled?: boolean }) | null>(null);

  const refreshAfterRun = () => {
    void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
    void qc.invalidateQueries({ queryKey: KEY.estimate(project) });
    onDone();
  };

  const run = useMutation({
    mutationFn: () =>
      discoverApi.run({
        project,
        sources: allPicked ? undefined : picked,
        ...(channel === "both" ? {} : { channels: [channel] }),
      }),
    onSuccess: (res) => {
      const started = splitJob(res);
      if (started.job) {
        setLast(null);
        setRunJob(started.job);
        return;
      }
      setRunJob(null);
      setLast(started.body);
      qc.setQueryData(KEY.intents(project), { intents: started.body.intents });
      refreshAfterRun();
    },
    onError: actionFailed("Search failed"),
  });

  /** The job's result carries counts, not the candidates: they are read again. */
  const runSettled = (done: Job) => {
    setRunJob((cur) => (cur && cur.job_id === done.id ? { ...cur, settled: true } : cur));
    void qc.invalidateQueries({ queryKey: KEY.intents(project) });
    refreshAfterRun();
  };
  const runRunning = !!runJob && !runJob.settled;

  const strip = last ? runStrip(last) : null;

  return (
    <section className="flex flex-col gap-3" aria-labelledby="discover-search">
      <h2 id="discover-search" className={H2}>
        Search now
      </h2>
      <div className="flex flex-wrap items-center gap-3">
        <Button
          disabled={!estimate || run.isPending || runRunning || picked.length === 0}
          onClick={() => run.mutate()}
        >
          {run.isPending || runRunning ? <Loader2 className="animate-spin" /> : <Play />} Run
        </Button>
        <Segmented options={CHANNEL_OPTIONS} value={channel} onChange={onChannel} ariaLabel="Topics to search" />
        <span className="type-small text-fg-muted" aria-live="polite" data-testid="discover-estimate">
          {picked.length === 0
            ? "Pick at least one source."
            : estimating
              ? "Estimating…"
              : estimateLine(estimate, allPicked ? undefined : picked)}
        </span>
      </div>
      {estimate?.gap_map_needed && (
        <p className="text-sm text-fg-muted" data-testid="discover-gap-needed">
          No gap map yet — the search builds one first (+1 cloud call).{" "}
          <Link to={GAPS_PATH} className="text-fg hover:underline">
            Open Gaps
          </Link>
        </p>
      )}
      {runJob && (
        <JobProgress
          jobId={runJob.job_id}
          label={runJob.label}
          onSettled={runSettled}
          className="rounded-lg border border-border px-4 py-3"
        />
      )}
      {strip && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4" data-testid="discover-strip">
          <MetricCard label="Found" value={strip.found} />
          <MetricCard label="New" value={strip.fresh} />
          <MetricCard label="Already in library" value={strip.inLibrary} />
          <MetricCard label="Dropped, no open licence" value={strip.unlicensed} />
        </div>
      )}
      {last && <RunNotes res={last} language={strip?.language ?? 0} />}
    </section>
  );
}

/** Muted lines under the strip: where the topics came from, what was dropped, what failed. */
function RunNotes({ res, language }: { res: DiscoverRunResponse; language: number }) {
  const notes: string[] = [intentsFromLine(res.intents_from)];
  if (res.intents_error) notes.push(`intents error: ${res.intents_error}`);
  if (res.tier_counts) {
    const t = res.tier_counts;
    notes.push(
      `quality: ${t.reviewed} reviewed · ${t.preprint} preprints · ${t.unknown} unknown` +
        (t.retracted ? ` · ${t.retracted} retracted, hidden` : ""),
    );
  }
  if (res.quality && res.quality.http_calls > 0) {
    const left = res.quality.budget_remaining;
    notes.push(
      `OpenAlex: ${res.quality.http_calls} requests · ${res.quality.credits} credits` +
        (left === null ? "" : ` · ${left} left today`),
    );
  }
  if (res.dropped.same_work) notes.push(`${res.dropped.same_work} OpenAlex results another source already lists`);
  notes.push(...(res.quality?.errors ?? []).map((e) => `quality check: ${e}`));
  if (language > 0) notes.push(`${language} dropped for being in another language`);
  notes.push(...sourceErrorLines(res.errors));
  return (
    <ul className="flex flex-col gap-1 text-sm text-fg-muted" data-testid="discover-run-notes">
      {notes.map((n) => (
        <li key={n}>{n}</li>
      ))}
    </ul>
  );
}

// ── Candidates ───────────────────────────────────────────────────────

const EMPTY_COPY: Record<CandidateFilter, { title: string; description: string }> = {
  new: {
    title: "No new candidates",
    description: "Run a search to look for books, papers and standards. Each match lands here for you to ingest or dismiss.",
  },
  ingested: {
    title: "Nothing ingested yet",
    description: "Ingest a candidate to add it to the library. It then shows up here and under Files.",
  },
  dismissed: {
    title: "Nothing dismissed",
    description: "A dismissed candidate moves here. Later searches do not show it again as new.",
  },
  failed: {
    title: "No failed downloads",
    description: "A candidate whose download failed lands here with the reason. You can try Ingest again or dismiss it.",
  },
  all: {
    title: "No candidates yet",
    description: "Run a search to look for books, papers and standards. Every match stays here, whatever you did with it.",
  },
};

function CandidatesSection({
  project,
  status,
  onStatus,
  dock,
}: {
  project: string;
  status: CandidateFilter;
  onStatus: (s: CandidateFilter) => void;
  dock: DiscoverDock;
}) {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [ingesting, setIngesting] = useState<ReadonlySet<string>>(new Set());
  const [attaching, setAttaching] = useState<ReadonlySet<string>>(new Set());
  /** hints from a refused ingest in this session — the refetched row carries its own */
  const [hints, setHints] = useState<Readonly<Record<string, AttachHint>>>({});
  const [open, setOpen] = useState<string | null>(null);
  /** candidate id → the library_fetch job an ingest or attach answered with (202) */
  const [fetchJobs, setFetchJobs] = useState<Readonly<Record<string, { how: "ingest" | "attach"; job: JobHandle }>>>(
    {},
  );

  const [tier, setTier] = useState<TierFilter>("gate");
  /** the Preprints group under the Reviewed list — collapsed until opened */
  const [preprintsOpen, setPreprintsOpen] = useState(false);
  const list = useQuery({
    queryKey: [...KEY.candidates(project), status, tier],
    queryFn: () => discoverApi.candidates(project, status, tier),
    retry,
  });
  const gateIsReviewed = (list.data?.min_tier ?? "reviewed") === "reviewed";
  const preprintCount = list.data?.tier_counts?.preprint ?? 0;
  const showPreprintGroup = tier === "gate" && gateIsReviewed && preprintCount > 0;
  const preprints = useQuery({
    queryKey: [...KEY.candidates(project), status, "preprint"],
    queryFn: () => discoverApi.candidates(project, status, "preprint"),
    enabled: showPreprintGroup && preprintsOpen,
    retry,
  });

  const dismiss = useMutation({
    mutationFn: (id: string) => discoverApi.dismiss(id),
    onSuccess: () => void qc.invalidateQueries({ queryKey: KEY.candidates(project) }),
    onError: actionFailed("Dismiss failed"),
  });

  const unmark = (set: typeof setIngesting, id: string) =>
    set((s) => {
      const next = new Set(s);
      next.delete(id);
      return next;
    });

  /** A library_fetch job settled: the same toast the synchronous answer gives,
   *  and a refused download keeps its attach hint on the row. */
  const fetchSettled = (c: Candidate, how: "ingest" | "attach", done: Job) => {
    setFetchJobs((cur) => {
      const next = { ...cur };
      delete next[c.id];
      return next;
    });
    unmark(how === "ingest" ? setIngesting : setAttaching, c.id);
    const row = jobFile<{ id: string; existed?: boolean }>(done);
    if (succeeded(done) && row) {
      toast.success(how === "attach" ? (row.existed ? "Already in the library" : "Attached") : "Ingested", {
        description: c.title,
        action: { label: "Open", onClick: () => navigate(fileDetailPath(row.id)) },
      });
      if (how === "attach") {
        setHints((h) => {
          const next = { ...h };
          delete next[c.id];
          return next;
        });
      }
    } else {
      const hint = done.result?.attach_hint as AttachHint | null | undefined;
      if (hint) setHints((h) => ({ ...h, [c.id]: hint }));
      toast.error(how === "attach" ? "Attach failed" : "Ingest failed", {
        description: hint
          ? `${refusalText(hint.reason)} Download it yourself and attach the file on its row.`
          : (done.error ?? done.summary ?? c.title),
      });
    }
    void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
  };

  const ingest = async (c: Candidate) => {
    setIngesting((s) => new Set(s).add(c.id));
    let asJob = false;
    try {
      const started = splitJob(await discoverApi.ingest(c.id, project));
      if (started.job) {
        asJob = true;
        setFetchJobs((cur) => ({ ...cur, [c.id]: { how: "ingest", job: started.job } }));
        return;
      }
      const { file } = started.body;
      toast.success("Ingested", {
        description: c.title,
        action: { label: "Open", onClick: () => navigate(fileDetailPath(file.id)) },
      });
      void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
    } catch (err) {
      const hint = attachHintOf(err);
      const url = isSourceRefusal(err) ? firstUrl((err as Error).message) : null;
      if (hint) {
        setHints((h) => ({ ...h, [c.id]: hint }));
        toast.error("Ingest failed", {
          description: `${refusalText(hint.reason)} Download it yourself and attach the file on its row.`,
        });
      } else if (url) {
        toast.error("Ingest failed", {
          description: (
            <span>
              The source gave a landing page — download by hand:{" "}
              <a href={url} target="_blank" rel="noreferrer" className="underline">
                {url}
              </a>
            </span>
          ),
        });
      } else {
        actionFailed("Ingest failed")(err);
      }
      void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
    } finally {
      if (!asJob) unmark(setIngesting, c.id);
    }
  };

  const attach = async (c: Candidate, file: File) => {
    setAttaching((s) => new Set(s).add(c.id));
    let asJob = false;
    try {
      const started = splitJob(await discoverApi.attach(c.id, project, file));
      if (started.job) {
        asJob = true;
        setFetchJobs((cur) => ({ ...cur, [c.id]: { how: "attach", job: started.job } }));
        return;
      }
      const { file: row } = started.body;
      toast.success(row.existed ? "Already in the library" : "Attached", {
        description: c.title,
        action: { label: "Open", onClick: () => navigate(fileDetailPath(row.id)) },
      });
      setHints((h) => {
        const next = { ...h };
        delete next[c.id];
        return next;
      });
      void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
    } catch (err) {
      actionFailed("Attach failed")(err);
    } finally {
      if (!asJob) unmark(setAttaching, c.id);
    }
  };

  const rows = list.data?.candidates ?? [];

  // ---- a candidate picked: its answers are the Dock's line (Q1 A), the row carries none
  const { sel } = dock;
  const pickedKey = sel.selected?.key ?? "";
  const picked = pickedKey.startsWith("cand:")
    ? [...rows, ...(preprints.data?.candidates ?? [])].find((c) => `cand:${c.id}` === pickedKey)
    : undefined;
  const candidateItems = (c: Candidate): DockItem[] => {
    const m = "ui:discover.candidate-actions";
    if (c.status === "ingested") {
      return c.file_id ? [{ id: "el:open", icon: ArrowRight, primary: true, member: m, label: "Open it in Files",
        onSelect: () => { sel.clear("Open"); navigate(fileDetailPath(c.file_id!)); } }] : [];
    }
    const busy = ingesting.has(c.id) || attaching.has(c.id);
    return [
      ...(c.status === "new" || c.status === "failed" ? [{ id: "el:dismiss", icon: X, member: m,
        disabled: busy || (dismiss.isPending && dismiss.variables === c.id), label: "Dismiss — not for this project",
        onSelect: () => { sel.clear("Dismiss"); dismiss.mutate(c.id); } }] : []),
      { id: "el:ingest", icon: Download, primary: true, member: m, disabled: busy,
        label: "Ingest — download it into the library",
        onSelect: () => { sel.clear("Ingest"); void ingest(c); } },
    ];
  };
  const pickedItems = picked ? candidateItems(picked) : [];
  usePublishLine(dock, "candidates", sel.selected && picked && pickedItems.length
    ? { key: sel.selected.key, element: sel.selected.element, items: pickedItems, onClear: (how) => sel.clear(how) }
    : null);

  const table = (items: Candidate[], testId: string) => (
    <div className="overflow-x-auto rounded-lg border border-border">
      <table {...DOCK_GRID("Candidates")} className="w-full text-xs" data-testid={testId}>
        <thead className="border-b border-border bg-surface">
          <tr className={THEAD_ROW}>
            <th className={TH}>Title</th>
            <th className={TH}>Source</th>
            <th className={TH}>Licence</th>
            <th className={TH}>Size</th>
            <th className={TH}>Score</th>
          </tr>
        </thead>
        <tbody>
          {items.map((c) => {
            const hint =
              c.status === "ingested" || c.status === "dismissed" ? null : (c.attach_hint ?? hints[c.id] ?? null);
            const fj = fetchJobs[c.id];
            const t = tierOf(c);
            const ql = qualityLine(c);
            const published = c.quality?.published_version_doi;
            return (
              <Fragment key={c.id}>
                {/* an element of the page's Dock: Ingest · Dismiss (or Open) are its line */}
                <tr {...dockRow(`cand:${c.id}`, { shape: "row" })} className="border-t border-border-subtle">
                  <td className={cn(TD, "min-w-field-xs")}>
                    <span className="flex flex-col gap-0.5">
                      {c.url ? (
                        <a href={c.url} target="_blank" rel="noreferrer" className="text-fg hover:underline">
                          {c.title}
                        </a>
                      ) : (
                        <span className="text-fg">{c.title}</span>
                      )}
                      <span className="text-fg-muted">
                        {authorsLine(c.authors)} · {c.year ?? "year unknown"}
                      </span>
                      <span className="flex flex-wrap items-center gap-2" data-testid="discover-quality">
                        <span title={c.tier_reason ?? c.quality?.tier_reason ?? undefined}>
                          <StatusBadge tone={tierTone(t)} label={tierLabel(t)} />
                        </span>
                        {ql && <span className="text-fg-muted">{ql}</span>}
                      </span>
                      {published && c.source === "arxiv" && (
                        <span className="text-fg-muted">
                          published version:{" "}
                          <a
                            href={`https://doi.org/${published}`}
                            target="_blank"
                            rel="noreferrer"
                            className="text-fg hover:underline"
                          >
                            {published}
                          </a>
                        </span>
                      )}
                      {c.why.covered_by && (
                        <span className="text-fg-muted">
                          already covered by{" "}
                          <Link to={fileDetailPath(c.why.covered_by.file_id)} className="text-fg hover:underline">
                            {c.why.covered_by.title}
                          </Link>
                        </span>
                      )}
                      {fj && (
                        <JobProgress
                          jobId={fj.job.job_id}
                          label={fj.job.label}
                          onSettled={(done) => fetchSettled(c, fj.how, done)}
                        />
                      )}
                      {hint ? (
                        <AttachPanel
                          hint={hint}
                          title={c.title}
                          busy={attaching.has(c.id)}
                          onFile={(f) => void attach(c, f)}
                        />
                      ) : (
                        c.status === "failed" && c.error && <FailedNote error={c.error} />
                      )}
                    </span>
                  </td>
                  <td className={cn(TD, "whitespace-nowrap text-fg-muted")}>
                    {c.source} · {c.kind}
                  </td>
                  <td className={TD}>
                    <StatusBadge tone={licenceHasConditions(c.licence) ? "warning" : "success"} label={c.licence} />
                  </td>
                  <td className={cn(TD, "whitespace-nowrap tabular-nums text-fg-muted")}>
                    {c.byte_size === null ? "—" : formatBytes(c.byte_size)}
                  </td>
                  <td className={TD}>
                    <button
                      type="button"
                      className="font-mono tabular-nums text-fg hover:underline"
                      aria-expanded={open === c.id}
                      aria-label={`Score ${c.score.toFixed(2)}, why`}
                      onClick={() => setOpen(open === c.id ? null : c.id)}
                    >
                      {c.score.toFixed(2)}
                    </button>
                  </td>
                </tr>
                {open === c.id && (
                  <tr className="bg-surface">
                    <td colSpan={5} className="px-3 py-2">
                      <WhyPanel c={c} />
                    </td>
                  </tr>
                )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );

  return (
    <section className="flex flex-col gap-3" aria-labelledby="discover-candidates">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="discover-candidates" className={H2}>
          Candidates
        </h2>
        <Segmented options={STATUS_OPTIONS} value={status} onChange={onStatus} ariaLabel="Candidate status" />
        <Segmented options={TIER_OPTIONS} value={tier} onChange={setTier} ariaLabel="Quality" />
        {tier === "gate" && !gateIsReviewed && list.data?.min_tier && (
          <span className="text-sm text-fg-muted">quality gate: {tierLabel(list.data.min_tier)} and up</span>
        )}
      </div>
      {list.isLoading ? (
        <Spinner />
      ) : isNotAvailable(list.error) ? (
        <p className="text-sm text-fg-muted">Candidates are not available in this okuro yet.</p>
      ) : (
        <>
          {rows.length === 0 ? <EmptyState bare {...EMPTY_COPY[status]} /> : table(rows, "discover-candidates")}
          {showPreprintGroup && (
            <div className="flex flex-col gap-2" data-testid="discover-preprint-group">
              <button
                type="button"
                className="self-start text-sm text-fg-muted hover:text-fg"
                aria-expanded={preprintsOpen}
                onClick={() => setPreprintsOpen((o) => !o)}
              >
                {preprintsOpen ? "▾" : "▸"} Preprints ({preprintCount}) — not peer-reviewed, never auto-ingested
              </button>
              {preprintsOpen &&
                (preprints.isLoading ? <Spinner /> : table(preprints.data?.candidates ?? [], "discover-preprints"))}
            </div>
          )}
        </>
      )}
    </section>
  );
}

/**
 * A source refused okuro: open its page, download the file in the browser,
 * drop it here. okuro ingests it with the candidate's source and licence.
 */
function AttachPanel({
  hint,
  title,
  busy,
  onFile,
}: {
  hint: AttachHint;
  title: string;
  busy: boolean;
  onFile: (f: File) => void;
}) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const pick = (files: FileList | null | undefined) => {
    const f = files?.[0];
    if (f && !busy) onFile(f);
  };
  const onDrop = (e: DragEvent<HTMLElement>) => {
    e.preventDefault();
    setDragging(false);
    pick(e.dataTransfer.files);
  };
  return (
    <span className="mt-1 flex flex-col gap-1.5" data-testid="discover-attach">
      <span className="text-fg-muted">
        {refusalText(hint.reason)}{" "}
        <a href={hint.url} target="_blank" rel="noreferrer" className="text-fg hover:underline">
          Open source page ↗
        </a>
      </span>
      <button
        type="button"
        disabled={busy}
        onClick={() => inputRef.current?.click()}
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={onDrop}
        aria-label={`Attach the downloaded file for ${title}`}
        className={cn(
          "flex items-center gap-2 rounded-md border border-dashed px-3 py-2 text-left transition-fast",
          dragging ? "border-accent bg-surface-elevated" : "border-border hover:bg-surface-elevated",
          busy ? "cursor-wait opacity-60" : "cursor-pointer",
        )}
      >
        {busy ? <Loader2 className="size-4 animate-spin text-fg-muted" /> : <Upload className="size-4 text-fg-muted" />}
        <span className="text-fg">{busy ? "Attaching…" : "Attach the downloaded file"}</span>
        <span className="text-fg-muted">drop it here or choose it</span>
      </button>
      <input
        ref={inputRef}
        type="file"
        className="hidden"
        data-testid="discover-attach-input"
        onChange={(e) => {
          const files = e.target.files;
          pick(files);
          e.target.value = "";
        }}
      />
    </span>
  );
}

/** The row's error, its URL (if any) made a link so the file can be fetched by hand. */
function FailedNote({ error }: { error: string }) {
  const url = firstUrl(error);
  if (!url) return <span className="text-fg-muted">Failed: {error}</span>;
  const at = error.indexOf(url);
  return (
    <span className="text-fg-muted">
      Failed: {error.slice(0, at)}
      <a href={url} target="_blank" rel="noreferrer" className="text-fg hover:underline">
        {url}
      </a>
      {error.slice(at + url.length)}
    </span>
  );
}

/** Tier with its reason, citations, and how OpenAlex matched the work. */
function qualityFacts(c: Candidate): [string, ReactNode][] {
  const q = c.quality ?? c.why.quality;
  if (!q && !c.tier) return [];
  const t = tierOf(c);
  const reason = c.tier_reason ?? q?.tier_reason;
  const out: [string, ReactNode][] = [["Quality", reason ? `${tierLabel(t)} — ${reason}` : tierLabel(t)]];
  if (q && typeof q.cited_by_count === "number") {
    const per = typeof q.citations_per_year === "number" ? ` (${q.citations_per_year}/year)` : "";
    out.push(["Citations", `${q.cited_by_count}${per}`]);
  }
  if (q?.resolved_by) {
    const conf = typeof q.confidence === "number" && q.confidence < 1 ? `, title match ${q.confidence.toFixed(2)}` : "";
    out.push(["Matched", `OpenAlex by ${q.resolved_by}${conf}`]);
  } else if (q?.reason) {
    out.push(["Matched", q.reason]);
  }
  return out;
}

function WhyPanel({ c }: { c: Candidate }) {
  const w = c.why;
  const relevance: ReactNode =
    w.relevance_method === "keyword" ? (
      <>
        {w.relevance.toFixed(2)}{" "}
        <span className="text-fg-muted">(keyword match — embedder was down)</span>
      </>
    ) : (
      w.relevance.toFixed(2)
    );
  const weights = w.weights
    ? (["relevance", "novelty", "authority"] as const)
        .filter((k) => typeof w.weights?.[k] === "number")
        .map((k) => `${k} ${w.weights![k]!.toFixed(2)}`)
        .join(" · ")
    : "";
  const facts: [string, ReactNode][] = [
    ["Topic", w.intent],
    ["From", w.origin.length ? w.origin.map(originLabel).join(" · ") : "—"],
    ["Relevance", relevance],
    ["Novelty", w.novelty.toFixed(2)],
    ["Authority", w.authority.toFixed(2)],
    ...(weights ? ([["Weights", weights]] as [string, ReactNode][]) : []),
    ...qualityFacts(c),
  ];
  return (
    <dl className="grid grid-cols-1 gap-x-6 gap-y-1 md:grid-cols-2" data-testid="discover-why">
      {facts.map(([k, v]) => (
        <div key={k} className="flex gap-3">
          <dt className="w-20 shrink-0 text-fg-muted">{k}</dt>
          <dd className="min-w-0 break-words text-fg">{v}</dd>
        </div>
      ))}
    </dl>
  );
}

// ── Watches ──────────────────────────────────────────────────────────

const CADENCES: { value: Cadence; label: string }[] = [
  { value: "weekly", label: "Weekly, Monday 06:00" },
  { value: "daily", label: "Daily, 06:00" },
  { value: "monthly", label: "Monthly, 1st at 06:00" },
];

const MODE_OPTIONS: { label: string; value: WatchMode }[] = [
  { label: "Suggest", value: "suggest" },
  { label: "Auto", value: "auto" },
];

function WatchesSection({ project, sources, dock }: { project: string; sources: DiscoverSource[]; dock: DiscoverDock }) {
  const qc = useQueryClient();
  const [adding, setAdding] = useState(false);

  const list = useQuery({ queryKey: KEY.watches(project), queryFn: () => discoverApi.watches(project), retry });
  const refresh = () => void qc.invalidateQueries({ queryKey: KEY.watches(project) });

  const runNow = useMutation({
    mutationFn: (id: string) => discoverApi.runWatch(id),
    onSuccess: ({ summary }) => {
      toast.success("Watch ran", { description: watchSummaryLine(summary) });
      refresh();
      void qc.invalidateQueries({ queryKey: KEY.candidates(project) });
    },
    onError: actionFailed("Watch run failed"),
  });

  // REMOVE WITH UNDO (owner 2026-11-27: destructive = an Undo toast, never a confirm): the watch
  // leaves the list at once and the DELETE is sent when the toast is gone "ended"
  const [hidden, setHidden] = useState<ReadonlySet<string>>(new Set());
  const unhide = useCallback((id: string) => setHidden((h) => {
    const next = new Set(h);
    next.delete(id);
    return next;
  }), []);
  const remove = useMutation({
    mutationFn: (id: string) => discoverApi.removeWatch(id),
    onSettled: async (_r, _e, id) => {
      await qc.invalidateQueries({ queryKey: KEY.watches(project) });
      unhide(id);
    },
    onError: actionFailed("Not removed — the watch is back in the list"),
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
  const removeWithUndo = (w: Watch) => {
    setHidden((h) => new Set([...h, w.id]));
    pending.current.set(w.id, () => remove.mutate(w.id));
    dockToast(`Removed the watch (${cadenceLabel(w.cron)})`, {
      action: { label: "Undo", onClick: () => unhide(w.id) },
      onGone: (how) => {
        const send = pending.current.get(w.id);
        pending.current.delete(w.id);
        if (how === "ended") send?.();
      },
    });
  };

  const watches = (list.data?.watches ?? []).filter((w) => !hidden.has(w.id));

  // ---- a watch picked: Remove · Run now are the Dock's line, the row carries none
  const { sel } = dock;
  const picked = sel.selected?.key.startsWith("watch:")
    ? watches.find((w) => `watch:${w.id}` === sel.selected!.key)
    : undefined;
  const watchItems = (w: Watch): DockItem[] => {
    const m = "ui:discover.watch-actions";
    return [
      { id: "el:remove", icon: Trash2, member: m, label: "Remove the watch — Undo in the message",
        onSelect: () => { sel.clear("Remove"); removeWithUndo(w); } },
      { id: "el:run", icon: Play, primary: true, member: m, disabled: runNow.isPending && runNow.variables === w.id,
        label: "Run now — search once with this watch's settings",
        onSelect: () => { sel.clear("Run now"); runNow.mutate(w.id); } },
    ];
  };
  usePublishLine(dock, "watches", sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items: watchItems(picked), onClear: (how) => sel.clear(how) }
    : null);

  return (
    <section className="flex flex-col gap-3" aria-labelledby="discover-watches">
      <div className="flex flex-wrap items-center gap-3">
        <h2 id="discover-watches" className={H2}>
          Watches
        </h2>
        {!adding && !isNotAvailable(list.error) && (
          <Button size="sm" variant="outline" onClick={() => setAdding(true)}>
            <Plus /> Add watch
          </Button>
        )}
      </div>

      {list.isLoading ? (
        <Spinner />
      ) : isNotAvailable(list.error) ? (
        <p className="text-sm text-fg-muted">Watches are not available in this okuro yet.</p>
      ) : watches.length === 0 && !adding ? (
        <EmptyState
          bare
          title="No watches"
          description="A watch runs this search on a schedule. Suggest sends you a briefing, auto also downloads the best matches."
        />
      ) : (
        watches.length > 0 && (
          <div className="rounded-lg border border-border" data-testid="discover-watches">
            {watches.map((w) => (
              // an element of the page's Dock: Remove · Run now are its line
              <div
                key={w.id}
                {...dockRow(`watch:${w.id}`, { shape: "tile" })}
                className="flex flex-wrap items-center gap-3 border-b border-border-subtle px-4 py-3 last:border-b-0"
              >
                <div className="flex min-w-0 flex-1 flex-col gap-1">
                  <span className="flex items-center gap-3">
                    <StatusBadge tone={MODE_TONE[w.mode]} label={w.mode} showDot />
                    <span className="text-sm text-fg">{cadenceLabel(w.cron)}</span>
                  </span>
                  <WatchMeta w={w} />
                </div>
              </div>
            ))}
          </div>
        )
      )}

      {adding && (
        <WatchForm
          project={project}
          sources={sources}
          onCancel={() => setAdding(false)}
          onSaved={() => {
            setAdding(false);
            refresh();
          }}
        />
      )}
    </section>
  );
}

function WatchMeta({ w }: { w: Watch }) {
  const parts = [
    capsLine(w),
    w.sources?.length ? w.sources.join(", ") : "all sources",
    w.last_run_at ? `ran ${formatAge(w.last_run_at)} · ${watchSummaryLine(w.last_summary)}` : "not run yet",
  ];
  if (!w.enabled) parts.push("paused");
  return <span className="text-xs text-fg-muted">{parts.join(" · ")}</span>;
}

function WatchForm({
  project,
  sources,
  onCancel,
  onSaved,
}: {
  project: string;
  sources: DiscoverSource[];
  onCancel: () => void;
  onSaved: () => void;
}) {
  const enabledNames = sources.filter((s) => s.enabled).map((s) => s.name);
  const [cadence, setCadence] = useState<Cadence>("weekly");
  const [mode, setMode] = useState<WatchMode>("suggest");
  const [maxItems, setMaxItems] = useState("5");
  const [maxMb, setMaxMb] = useState("200");
  const [picked, setPicked] = useState<string[]>(enabledNames);

  const items = Number(maxItems);
  const mb = Number(maxMb);
  const valid = Number.isInteger(items) && items > 0 && Number.isFinite(mb) && mb > 0 && picked.length > 0;

  const save = useMutation({
    mutationFn: () =>
      discoverApi.addWatch({
        project,
        cron: CADENCE_CRON[cadence],
        mode,
        max_items: items,
        max_mb: mb,
        ...(picked.length === enabledNames.length ? {} : { sources: picked }),
      }),
    onSuccess: onSaved,
    onError: actionFailed("Watch not added"),
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid && !save.isPending) save.mutate();
  };

  return (
    <form
      className="flex flex-col gap-4 rounded-lg border border-border p-4"
      onSubmit={submit}
      data-testid="discover-watch-form"
    >
      <div className="flex flex-wrap items-end gap-4">
        <div className="min-w-field-xs">
          <FieldLabel>Cadence</FieldLabel>
          <Select value={cadence} onValueChange={(v) => setCadence(v as Cadence)}>
            <SelectTrigger id="watch-cadence" aria-label="Cadence">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {CADENCES.map((c) => (
                <SelectItem key={c.value} value={c.value}>
                  {c.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
        <div className="flex flex-col gap-1">
          <FieldLabel>Mode</FieldLabel>
          <Segmented options={MODE_OPTIONS} value={mode} onChange={setMode} ariaLabel="Watch mode" />
        </div>
        <div className="w-28">
          <FieldLabel>Max items</FieldLabel>
          <Input
            type="number"
            min={1}
            value={maxItems}
            onChange={(e) => setMaxItems(e.target.value)}
            aria-label="Max items"
          />
        </div>
        <div className="w-28">
          <FieldLabel>Max MB</FieldLabel>
          <Input
            type="number"
            min={1}
            value={maxMb}
            onChange={(e) => setMaxMb(e.target.value)}
            aria-label="Max MB"
          />
        </div>
      </div>
      <p className="text-sm text-fg-muted">
        Suggest: a briefing in your inbox, nothing downloaded. Auto: downloads the best matches within the caps.
      </p>
      {sources.length > 0 && <SourceChecks sources={sources} picked={picked} onChange={setPicked} name="watch" />}
      <div className="flex items-center gap-2">
        <Button type="submit" size="sm" disabled={!valid || save.isPending}>
          {save.isPending && <Loader2 className="animate-spin" />} Add watch
        </Button>
        <Button type="button" size="sm" variant="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function Spinner() {
  return (
    <div className="flex justify-center py-6 text-fg-muted">
      <Loader2 className="size-5 animate-spin" />
    </div>
  );
}
