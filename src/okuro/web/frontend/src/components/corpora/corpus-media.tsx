import { useState, type ReactNode } from "react";
import { Link } from "react-router";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Calculator, ExternalLink, Loader2, Paperclip, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { JobProgress } from "@/components/jobs/job-progress";
import { Segmented } from "@/components/ui/segmented";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { toast } from "@/components/ui/toast";
import {
  CAPTION_MODES,
  DEFAULT_SYNC_CONTROLS,
  attachmentEstimateFacts,
  attachmentResultFacts,
  captionEstimateFacts,
  captionResultFacts,
  corpusMediaApi,
  costLabel,
  deltaLabel,
  whereLabel,
  type AttachmentEstimate,
  type AttachmentStatus,
  type AttachmentSummary,
  type CaptionEstimate,
  type CaptionMode,
  type CaptionSummary,
  type CorpusAttachment,
  type DryRun,
  type SyncControls,
} from "@/lib/corpus-media";
import { fileDetailPath, type FileCorpus } from "@/lib/files-api";
import { conflictJobId, splitJob, type Job, type JobHandle } from "@/lib/jobs-api";
import type { ColorClass } from "@/types/api";

/**
 * Images and attachments on a corpus: the dry run before a sync, the three
 * sync controls, what the last sync did, and the files each page carries.
 * Wording lives in lib/corpus-media.ts so the files page says the same thing.
 */

// ── Caption mode: one control, two pages ─────────────────────────────

export function CaptionModeControl({
  value,
  onChange,
  ariaLabel = "Image captions",
}: {
  value: CaptionMode;
  onChange: (m: CaptionMode) => void;
  ariaLabel?: string;
}) {
  return (
    <Segmented
      ariaLabel={ariaLabel}
      value={value}
      onChange={(v) => onChange(v as CaptionMode)}
      options={CAPTION_MODES.map((m) => ({ label: m.label, value: m.value }))}
    />
  );
}

/** Shown whenever images would be — or were — sent off this machine. */
export function LeavesMachineWarning({ provider }: { provider: string | null }) {
  return (
    <p
      role="alert"
      className="rounded-md border border-warning/40 bg-warning-subtle px-3 py-2 text-xs text-warning"
    >
      Images leave this machine — they are sent to {provider || "a cloud provider"} for captioning.
    </p>
  );
}

// ── The two rows: Captions and Attachments ───────────────────────────

function MediaRow({ label, facts, children }: { label: string; facts: string; children?: ReactNode }) {
  return (
    <div className="flex flex-col gap-1 text-sm">
      <div className="flex flex-wrap gap-x-3 gap-y-1">
        <span className="w-24 shrink-0 text-fg-muted">{label}</span>
        <span className="min-w-0 flex-1 tabular-nums text-fg">{facts}</span>
      </div>
      {children && <div className="flex flex-col gap-1 sm:pl-28">{children}</div>}
    </div>
  );
}

const Muted = ({ children }: { children: ReactNode }) => (
  <p className="text-xs text-fg-muted">{children}</p>
);

/** Captions, from the dry run or from what a sync / upload did. */
export function CaptionLine({ estimate, result }: { estimate?: CaptionEstimate; result?: CaptionSummary }) {
  const e = result ?? estimate;
  if (!e) return null;
  if (result && !result.enabled) {
    return <MediaRow label="Captions" facts="off for this sync" />;
  }
  const facts = result
    ? captionResultFacts(result)
    : e.images === 0
      ? ["no images"]
      : captionEstimateFacts(estimate!);
  return (
    <MediaRow label="Captions" facts={facts.join(" · ")}>
      <Muted>
        {whereLabel(e)} · {costLabel(e.cost)}
        {e.cloud_allowed && !e.leaves_machine && " · cloud allowed, not needed"}
      </Muted>
      {e.leaves_machine && <LeavesMachineWarning provider={e.provider} />}
      {e.reason && <Muted>{e.reason}</Muted>}
      {result?.errors && result.errors.length > 0 && (
        <p className="text-xs text-error" title={result.errors.join("\n")}>
          {result.errors[0]}
          {result.errors.length > 1 && ` (+${result.errors.length - 1} more)`}
        </p>
      )}
    </MediaRow>
  );
}

/** Attachments, from the dry run or from what a sync did. */
export function AttachmentLine({
  estimate,
  result,
}: {
  estimate?: AttachmentEstimate;
  result?: AttachmentSummary;
}) {
  if (result && !result.enabled) {
    return <MediaRow label="Attachments" facts="off for this sync" />;
  }
  if (!result && !estimate) return null;
  const facts = result
    ? attachmentResultFacts(result)
    : estimate!.attachments === 0
      ? ["no attachments"]
      : attachmentEstimateFacts(estimate!);
  const delta = deltaLabel(result?.attachments_delta ?? estimate?.attachments_delta);
  const media = (result ?? estimate)!.ingest_media;
  return (
    <MediaRow label="Attachments" facts={facts.join(" · ")}>
      <Muted>
        no claims, no LLM calls · audio/video {media ? "transcribed (slow)" : "deferred"}
      </Muted>
      {delta && <Muted>{delta}</Muted>}
      {result?.errors && result.errors.length > 0 && (
        <p className="text-xs text-error" title={result.errors.join("\n")}>
          {result.errors[0]}
          {result.errors.length > 1 && ` (+${result.errors.length - 1} more)`}
        </p>
      )}
    </MediaRow>
  );
}

// ── Panel: before you sync · sync · last sync · attachments ──────────

export interface CorpusMediaTarget {
  id: string;
  last_synced_at: string | null;
  last_change: { captions?: CaptionSummary; attachments?: AttachmentSummary } | null;
}

export function CorpusMediaPanel({
  corpus,
  busy,
  onSynced,
  job,
  onJob,
  onJobSettled,
}: {
  corpus: CorpusMediaTarget;
  /** the corpus is fetching or indexing, or its sync job runs — no new sync */
  busy: boolean;
  onSynced: () => void;
  /** the corpus_sync job this corpus is following — its progress shows here */
  job?: JobHandle | null;
  /** a sync started here (or found already running, 409) answered with a job */
  onJob?: (job: JobHandle) => void;
  onJobSettled?: (job: Job) => void;
}) {
  const [controls, setControls] = useState<SyncControls>(DEFAULT_SYNC_CONTROLS);
  const [estimate, setEstimate] = useState<DryRun | null>(null);

  // An estimate answers for the controls it ran with; a change makes it stale.
  const change = (p: Partial<SyncControls>) => {
    setControls((c) => ({ ...c, ...p }));
    setEstimate(null);
  };

  const estimateMut = useMutation({
    mutationFn: () => corpusMediaApi.estimate(corpus.id, controls),
    onSuccess: setEstimate,
    onError: (e: unknown) => toast.error(e instanceof Error ? e.message : "estimate failed"),
  });
  const syncMut = useMutation({
    mutationFn: () => corpusMediaApi.sync(corpus.id, controls),
    onSuccess: (res) => {
      const started = splitJob(res);
      if (started.job && onJob) onJob(started.job);
      else toast.success("Sync started");
      setEstimate(null);
      onSynced();
    },
    onError: (e: unknown) => {
      const running = conflictJobId(e);
      if (running && onJob) return onJob({ job_id: running, label: `sync ${corpus.id}` });
      toast.error(e instanceof Error ? e.message : "sync failed");
    },
  });

  const last = corpus.last_change;
  const hasLast = !!(last?.captions || last?.attachments);

  return (
    <div className="flex flex-col gap-5 border-t border-border-subtle px-4 py-4">
      <section className="flex flex-col gap-3" aria-label="Before you sync">
        <h3 className="text-xs font-medium case-label tracking-wider text-fg-muted">Before you sync</h3>
        <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
          <div className="flex flex-col gap-1">
            <span className="text-xs text-fg-muted">Image captions</span>
            <CaptionModeControl value={controls.captions} onChange={(m) => change({ captions: m })} />
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Switch
              checked={controls.attachments}
              onCheckedChange={(v) => change({ attachments: v, media: v ? controls.media : false })}
              aria-label="Attachments"
            />
            <span>Attachments</span>
          </label>
          <label className="flex items-center gap-2 text-sm">
            <Switch
              checked={controls.media}
              disabled={!controls.attachments}
              onCheckedChange={(v) => change({ media: v })}
              aria-label="Audio and video"
            />
            <span>
              Audio/video <span className="text-fg-muted">(slow)</span>
            </span>
          </label>
          <div className="ml-auto flex items-center gap-2">
            <Button
              variant="outline"
              size="sm"
              className="gap-2"
              disabled={estimateMut.isPending}
              onClick={() => estimateMut.mutate()}
            >
              {estimateMut.isPending ? <Loader2 className="animate-spin" /> : <Calculator />} Estimate
            </Button>
            <Button
              size="sm"
              className="gap-2"
              disabled={busy || syncMut.isPending}
              onClick={() => syncMut.mutate()}
            >
              <RefreshCw className={busy || syncMut.isPending ? "animate-spin" : undefined} /> Sync
            </Button>
          </div>
        </div>
        {controls.captions === "cloud" && !estimate && (
          <Muted>Allow cloud: images may be sent off this machine when no local engine can caption them.</Muted>
        )}
        {estimate && (
          <div className="flex flex-col gap-2" data-testid="corpus-estimate">
            <CaptionLine estimate={estimate.caption_estimate} />
            <AttachmentLine estimate={estimate.attachment_estimate} />
          </div>
        )}
      </section>

      {job && (
        <section className="flex flex-col gap-2" aria-label="Sync job">
          <h3 className="text-xs font-medium case-label tracking-wider text-fg-muted">Sync</h3>
          <JobProgress jobId={job.job_id} label={job.label} onSettled={onJobSettled} />
        </section>
      )}

      {hasLast && (
        <section className="flex flex-col gap-2" aria-label="Last sync">
          <h3 className="text-xs font-medium case-label tracking-wider text-fg-muted">Last sync</h3>
          <CaptionLine result={last?.captions} />
          <AttachmentLine result={last?.attachments} />
        </section>
      )}

      <AttachmentList corpusId={corpus.id} syncedAt={corpus.last_synced_at} />
    </div>
  );
}

// ── Attachments per page / folder ─────────────────────────────────────

function attachmentTone(status: AttachmentStatus): ColorClass {
  if (status === "ok") return "success";
  if (status === "failed") return "error";
  if (status === "deferred") return "warning";
  return "neutral";
}

/** Rows grouped by the page or folder they hang off, in the backend's order. */
function groupByItem(rows: CorpusAttachment[]): [string, CorpusAttachment[]][] {
  const m = new Map<string, CorpusAttachment[]>();
  for (const r of rows) {
    const list = m.get(r.item_key) ?? [];
    list.push(r);
    m.set(r.item_key, list);
  }
  return [...m.entries()];
}

export function AttachmentList({ corpusId, syncedAt }: { corpusId: string; syncedAt?: string | null }) {
  const { data, isLoading, error } = useQuery({
    // the sync time in the key: a finished sync re-reads the links
    queryKey: ["corpora", corpusId, "attachments", syncedAt ?? null],
    queryFn: () => corpusMediaApi.attachments(corpusId),
  });
  const rows = data?.attachments ?? [];

  return (
    <section className="flex flex-col gap-2" aria-label="Attachments">
      <h3 className="text-xs font-medium case-label tracking-wider text-fg-muted">
        Attachments{rows.length > 0 && ` · ${rows.length}`}
      </h3>
      {isLoading ? (
        <Loader2 className="size-4 animate-spin text-fg-muted" />
      ) : error ? (
        <p className="text-xs text-error">{error instanceof Error ? error.message : "could not load"}</p>
      ) : rows.length === 0 ? (
        <Muted>No attachments linked to this corpus yet.</Muted>
      ) : (
        <div className="flex max-h-96 flex-col gap-3 overflow-y-auto">
          {groupByItem(rows).map(([key, items]) => {
            const head = items[0];
            if (!head) return null;
            return (
              <div key={key} className="flex flex-col">
                <div className="flex items-center gap-2 text-xs text-fg-muted">
                  <span className="truncate" title={key}>
                    {head.item_title || key || "top folder"}
                  </span>
                  {head.item_url && (
                    <a
                      href={head.item_url}
                      target="_blank"
                      rel="noreferrer"
                      className="text-accent hover:underline"
                      title={head.item_url}
                      aria-label={`Open ${head.item_title || key} at the source`}
                    >
                      <ExternalLink className="size-3" />
                    </a>
                  )}
                </div>
                <ul className="ml-1 flex flex-col border-l border-border-subtle">
                  {items.map((a) => (
                    <li key={a.attachment_id} className="flex flex-col gap-0.5 py-1 pl-3">
                      <span className="flex flex-wrap items-center gap-2 text-sm">
                        <Paperclip className="size-3 shrink-0 text-fg-muted" />
                        <span className="min-w-0 flex-1 truncate" title={a.filename}>
                          {a.filename}
                        </span>
                        {a.version && (
                          <span className="font-mono text-xs text-fg-subtle" title="version at the source">
                            v{a.version}
                          </span>
                        )}
                        <StatusBadge tone={attachmentTone(a.status)} label={a.status} showDot />
                        {a.file_id && (
                          <Link
                            to={fileDetailPath(a.file_id)}
                            className="text-xs text-accent hover:underline"
                          >
                            Open in Files
                          </Link>
                        )}
                      </span>
                      {a.error && <span className="text-xs text-error">{a.error}</span>}
                    </li>
                  ))}
                </ul>
              </div>
            );
          })}
        </div>
      )}
    </section>
  );
}

// ── A file's corpus origin ────────────────────────────────────────────

/** "From <page title>" — the page or folder an attachment came from.
 *  `link` adds the ↗ to the source; leave it off inside a row that is
 *  itself a link (an anchor cannot nest). */
export function CorpusOrigin({ corpus, link = true }: { corpus: FileCorpus; link?: boolean }) {
  const name = corpus.title || corpus.item_key || corpus.corpus_id;
  return (
    <span className="inline-flex min-w-0 items-center gap-1 text-xs text-fg-muted" title={corpus.url ?? undefined}>
      <span className="truncate">From {name}</span>
      {link && corpus.url && (
        <a
          href={corpus.url}
          target="_blank"
          rel="noreferrer"
          className="inline-flex min-w-0 items-center gap-1 text-accent hover:underline"
        >
          <ExternalLink className="size-3 shrink-0" />
          <span className="truncate">{corpus.url}</span>
        </a>
      )}
    </span>
  );
}
