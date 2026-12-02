import { useCallback, useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router";
import { Check, HardDriveDownload, Loader2 } from "lucide-react";
import { Dock, DOCK_LIST, dockRow, type DockItem, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { StatusBadge } from "@/components/ui/status-badge";
import { ErrorText } from "@/lib/error-toast";
import { formatAge } from "@/lib/format";
import {
  conflictJobId,
  isSettled,
  jobsApi,
  succeeded,
  waitsUntil,
  type Job,
} from "@/lib/jobs-api";
import { gib, parkedApi, storeLabel, type ParkedRow } from "@/lib/parked-models-api";
import { cn } from "@/lib/utils";
import { useCopresenceTarget } from "@/shell/chat/copresence";

/**
 * SYSTEM · Settings · Models — the PARKED section.
 *
 * A host tool moved cold models off the fast disk onto the archive disk to
 * free space. Nothing may run from there (owner ruling 2026-10-30: ~20x
 * slower), so a job that needs one stops — and the inbox's "Bring back" item
 * lands here, on that model's row (`?unit=<its path>`, scrolled to and
 * highlighted). The button starts a `bring_back` job: okuro copies the model
 * back, checks every byte, and the archive copy stays (owner ruling
 * 2026-11-01). Running / done / failed are the job's own state, read through
 * GET /api/jobs/{id}.
 *
 * One card per model, stacked, so it reads at 390 px (the phone frame).
 *
 * ELEMENT MODE (owner 2026-11-27): a card carries no button; a click (or a
 * right-click / long-press) picks it and the Dock comes to it with Bring back
 * (greyed out when there is no room, while it runs, once it is back). The
 * inbox's `?unit=` lands on the card already picked, the bar at it.
 */
export function ParkedModels() {
  const qc = useQueryClient();
  // CO-PRESENCE: the parked models; each Bring back is the user's tap (never okuro's).
  const { ref: coParkedRef } = useCopresenceTarget("ui:settings.parked", "Parked models");
  const { ref: coParkedActions } = useCopresenceTarget("ui:settings.parked-actions", "Parked model functions");
  // Units this page brought back stay listed (as done) after the ledger
  // says "restored" — so the list asks for those too and keeps only these.
  const [started, setStarted] = useState<Record<string, string>>({});
  const q = useQuery({
    queryKey: ["models", "parked"],
    queryFn: () => parkedApi.list(true),
  });
  const [params] = useSearchParams();
  const unit = params.get("unit");
  const onStarted = useCallback((rel: string, jobId: string) => {
    setStarted((s) => ({ ...s, [rel]: jobId }));
  }, []);
  const onSettled = useCallback(
    () => void qc.invalidateQueries({ queryKey: ["models", "parked"] }),
    [qc],
  );
  // the bring-back start, per model: an error stays on its card
  const [errors, setErrors] = useState<Record<string, unknown>>({});
  const start = useMutation({
    mutationFn: (row: ParkedRow) => parkedApi.bringBack(row.rel),
    onMutate: (row) => setErrors(({ [row.rel]: _drop, ...rest }) => rest),
    onSuccess: (handle, row) => onStarted(row.rel, handle.job_id),
    onError: (e, row) => {
      // already being brought back: follow that job instead of an error
      const running = conflictJobId(e);
      if (running) onStarted(row.rel, running);
      else setErrors((m) => ({ ...m, [row.rel]: e }));
    },
  });

  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const rows = q.data?.configured ? q.data.rows.filter((r) => r.state === "parked" || started[r.rel]) : [];
  const pickedRel = sel.selected?.key.startsWith("parked:") ? sel.selected.key.slice("parked:".length) : null;
  const picked = pickedRel ? rows.find((r) => r.rel === pickedRel) : undefined;
  const pickedJobId = picked ? started[picked.rel] ?? picked.job?.id ?? null : null;
  // the same query (and cache) as the card's own job line
  const pickedJob = useQuery({
    queryKey: ["jobs", pickedJobId],
    queryFn: () => jobsApi.get(pickedJobId as string),
    enabled: !!pickedJobId,
  });
  const items: DockItem[] = picked ? (() => {
    const settled = isSettled(pickedJob.data);
    const running = !!pickedJobId && !settled;
    const back = settled && !!pickedJob.data && succeeded(pickedJob.data);
    const parked = picked.state === "parked";
    const pending = start.isPending && start.variables?.rel === picked.rel;
    return [{
      id: "el:bring-back", icon: HardDriveDownload, primary: true, member: "ui:settings.parked-actions",
      busy: running || pending, disabled: !parked || back || picked.fits === false,
      label: back ? `Back on ${storeLabel(picked.store)}`
        : picked.fits === false ? `No room on ${storeLabel(picked.store)} for ${gib(picked.bytes)}`
        : `Bring back to ${storeLabel(picked.store)} (${gib(picked.bytes)})`,
      detail: gib(picked.bytes),
      onSelect: () => start.mutate(picked),
    }];
  })() : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;
  // the inbox's Bring back lands here: that card picked, its function at it
  const { select } = sel;
  const landed = !!unit && rows.some((r) => r.rel === unit);
  useEffect(() => {
    if (landed && unit) select(`parked:${unit}`);
  }, [landed, unit, select]);

  return (
    // one root from the first paint: the Dock selection finds its surface through it
    <div ref={ownRef}>
      {q.isLoading ? (
        <p className="flex items-center text-xs text-fg-tertiary">
          <Loader2 size={12} className="animate-spin mr-2" aria-hidden="true" />
          Reading the parked models…
        </p>
      ) : q.error || !q.data ? (
        <p className="text-xs text-error">
          <ErrorText e={q.error ?? new Error("no answer")} />
        </p>
      ) : !q.data.configured ? null : (
        <section ref={coParkedRef} data-okuro-members="ul > li" aria-labelledby="parked-models-heading" className="flex flex-col gap-3">
          <div className="flex flex-col gap-1">
            <h2 id="parked-models-heading" className="text-sm font-semibold text-fg-primary">
              Parked
            </h2>
            <p className="type-small text-fg-muted">
              Models moved to the archive disk to free space. Nothing runs from there — bring one
              back when a job needs it. okuro checks every byte; the archive copy stays.
            </p>
          </div>
          {rows.length === 0 ? (
            <p className="text-xs text-fg-tertiary">Nothing is parked.</p>
          ) : (
            <ul {...DOCK_LIST("Parked models")} className="flex flex-col gap-3">
              {rows.map((r) => (
                <ParkedCard
                  key={r.rel}
                  row={r}
                  jobId={started[r.rel] ?? r.job?.id ?? null}
                  highlighted={unit === r.rel}
                  starting={start.isPending && start.variables?.rel === r.rel}
                  error={errors[r.rel]}
                  onSettled={onSettled}
                />
              ))}
            </ul>
          )}
        </section>
      )}
      <InSurface surface={surface}>
          <Dock id="parked-models" label="Parked model functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coParkedActions} />
        </InSurface>
    </div>
  );
}

interface CardProps {
  row: ParkedRow;
  jobId: string | null;
  highlighted: boolean;
  /** its Bring back (the Dock's) was just pressed */
  starting: boolean;
  error: unknown;
  onSettled: () => void;
}

/** One parked model: a Dock element (`parked:<rel>`) — its Bring back is the Dock's. */
function ParkedCard({ row, jobId, highlighted, starting, error, onSettled }: CardProps) {
  const ref = useRef<HTMLLIElement>(null);
  useEffect(() => {
    if (highlighted) ref.current?.scrollIntoView?.({ block: "center", behavior: "smooth" });
  }, [highlighted]);

  const job = useQuery({
    queryKey: ["jobs", jobId],
    queryFn: () => jobsApi.get(jobId as string),
    enabled: !!jobId,
    refetchInterval: (query) => (isSettled(query.state.data) ? false : 3000),
  });
  const settled = isSettled(job.data);
  useEffect(() => {
    if (settled) onSettled();
  }, [settled, onSettled]);

  const running = !!jobId && !settled;
  const parked = row.state === "parked";
  const back = settled && !!job.data && succeeded(job.data);
  const store = storeLabel(row.store);

  return (
    <li
      ref={ref}
      {...dockRow(`parked:${row.rel}`, { shape: "option" })}
      data-rel={row.rel}
      data-okuro-value={row.display_name}
      data-okuro-detail={gib(row.bytes)}
      aria-current={highlighted ? "true" : undefined}
      className={cn(
        "flex cursor-pointer flex-col gap-2 rounded border border-border p-3",
        highlighted && "ring-2 ring-accent",
      )}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <span className="min-w-0 break-all font-mono text-sm text-fg-primary">
          {row.display_name}
        </span>
        <span className="shrink-0 text-xs text-fg-tertiary">
          {gib(row.bytes)} · parked {row.parked_at.slice(0, 10)}
        </span>
      </div>
      {row.need && (
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <StatusBadge
            tone="warning"
            showDot
            label={`Needed by ${row.need.by || "a job"} · ${formatAge(row.need.last_at)}`}
          />
          {row.need.count > 1 && (
            <span className="text-3xs text-fg-tertiary">{row.need.count} times</span>
          )}
        </div>
      )}
      {row.need?.line && (
        <p className="break-all font-mono text-3xs text-fg-tertiary">{row.need.line}</p>
      )}
      {row.note && <p className="text-xs text-fg-muted">{row.note}</p>}
      <div className="flex flex-col gap-1">
        {parked && row.fits === false && row.short && !running && (
          <p className="text-xs text-fg-muted">{row.short}</p>
        )}
        {parked && row.fits !== false && row.warn && !running && !back && (
          <p className="text-xs text-warning">{row.warn}</p>
        )}
        {starting && !job.data && (
          <p role="status" className="type-small flex items-center text-fg-secondary">
            <Loader2 size={12} className="animate-spin mr-2" aria-hidden="true" />
            Starting…
          </p>
        )}
        {error != null && !conflictJobId(error) && (
          <p className="text-xs text-error">
            <ErrorText e={error} />
          </p>
        )}
        {job.data && <JobLine job={job.data} store={store} />}
      </div>
    </li>
  );
}

/** The bring-back job's own state, in plain words. */
export function JobLine({ job, store }: { job: Job; store: string }) {
  if (!isSettled(job)) {
    if (job.status === "requeued") {
      return <p className="text-xs text-fg-muted">Starts later — {waitsUntil(job.not_before)}.</p>;
    }
    const p = job.progress;
    const pct = p && p.total ? Math.floor((100 * p.done) / p.total) : null;
    return (
      <p role="status" className="flex items-center text-xs text-fg-secondary">
        <Loader2 size={12} className="animate-spin mr-2" aria-hidden="true" />
        Bringing it back{pct != null ? ` — ${pct} %` : "…"} (copy, then every byte checked)
      </p>
    );
  }
  if (succeeded(job)) {
    return (
      <p role="status" className="flex items-center text-xs text-success">
        <Check size={12} className="mr-2" aria-hidden="true" />
        {job.outcome === "partial" && job.summary
          ? job.summary
          : `Back on ${store} — every file checked. The archive copy stays.`}
      </p>
    );
  }
  const why = job.error || job.summary || "it stopped";
  return (
    <p role="alert" className="text-xs text-error">
      It did not come back: {why}
    </p>
  );
}
