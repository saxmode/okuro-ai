// <!-- AGENT_HEADER
// role: code
// purpose: Make's running jobs, read back from the SERVER (owner requirement
//   2026-11-01, memory 26763ccf; ruling 76d9ad75; report 092fe06a §5b
//   J-F1..J-F5). ONE bar per job — "Job N · Module · short description · done
//   of total", one progress bar, the time left with its basis (or "time
//   unknown — never measured here"), what it does now. A chevron opens one
//   row per item with its own bar; an info button on an item shows the words
//   its model gets beside the person's, only when they differ. A failed item,
//   and the bar of a job with failures, carry an info bubble with okuro's
//   recorded reason (reason-bubble; owner 2026-11-03) and Retry — the same
//   request again; recommended unless the failure is permanent (owner
//   decision 5ccd6f35). A job waiting for GPU room says what it waits for
//   (a queue state, not a failure). Everything
//   comes from GET /api/make/running on every visit (poll 3 s while anything
//   runs), never from the tab's state, so leaving Make or a reload keeps the
//   picture. Oldest first: a new job joins at the bottom. A finished bar stays
//   until the NEXT visit to Make (J-F5): the page asks for jobs finished since
//   the server's `now` at the end of its last visit. THE OWNER'S CONTROLS
//   (owner decisions 2026-11-04) are the Dock's (element mode, owner
//   2026-11-27): a bar's head is an element of Make's Dock — a click picks it
//   and the Dock at it holds Pause / Resume, Cancel, Remove from list (a
//   finished bar, for good; Made keeps the results) — the ones the server says
//   apply (`actions`) — Retry (its failed items) and Open in Made; Cancel and
//   Remove wait out their Undo (the call goes when the toast ends). A list
//   run whose job ended says "Stopped" and why; per item Skip (still in line)
//   and Retry (a failed make, or a failed list row through its run) are the
//   Dock's at its square; the bar and the squares carry no buttons.
//   THE BATCH VIEW (owner 2026-11-04, stages 2026-11-06): a job's chevron
//   opens its items as SMALL SQUARES, each with ITS OWN stage — writing
//   prompt, prompt ready, checking, checks pass (the two checks only where
//   prompts are checked), producing (its percent), and done: the square IS
//   its result (a small preview, assets/thumbs), never a check mark. Several
//   models: one row of squares per model, in the order the run makes them.
//   A legend names the stages once, in that order. A click on a
//   square opens its details on it (its words, the words its model gets, why it
//   failed) and picks it: Retry / Skip are the Dock's, above the square. Every
//   item stays — done ones show their image.
//   A make of several pictures is ONE square per picture (owner 2026-11-17),
//   each shown as soon as its engine run returns it; the item's `job` is the
//   Make job Retry / Skip / Remove act on, each job asked once.
// index: RunningJobs | useVisitSince | timeLeft | stageOf | JobBar | BarControls |
//        ItemSquares | ItemSquare | ItemDetails | ModelTile | timeline | RetryButton | RetryLine
// AGENT_HEADER_END -->
import { useEffect, useRef, useState } from "react";
import { keepPreviousData, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle, ArrowLeftRight, ChevronDown, ChevronRight, Clock, Cog, FileText, FolderOpen,
  Image as ImageIcon, ImageOff, ListX, Pause, PenLine, Play, RotateCcw, ShieldCheck,
  ShieldQuestion, SkipForward, Square, XCircle, type LucideIcon,
} from "lucide-react";
import type { DockItem } from "@/components/ui/dock";
import { Button } from "@/components/ui/button";
import { Progress } from "@/components/ui/progress";
import { madeApi, makeApi, type JobAction, type RunningItem, type RunningJob } from "@/lib/make-api";
import { parseApiDate } from "@/lib/format";
import { cn } from "@/lib/utils";
import { toastError } from "@/lib/error-toast";
import { FailureReasons, ReasonBubble } from "./reason-bubble";
import { TileBubble } from "./tile-bubble";
import { useDockElement, useHeldBack } from "./produce-dock";

/** Make's Dock: what an element's functions are members of (co-presence) */
const MEMBER = "ui:produce.make-actions";

const ACTIVE = new Set(["waiting", "running", "paused"]);
const isActive = (j: RunningJob) => ACTIVE.has(j.state);

/** Where the end of the last visit is kept: the server's `now` of its last read. */
export const LEFT_KEY = "make-running-left";

function readLeft(): string | null {
  try {
    return localStorage.getItem(LEFT_KEY);
  } catch {
    return null;
  }
}

function writeLeft(at: string): void {
  try {
    localStorage.setItem(LEFT_KEY, at);
  } catch {
    /* a private window: the next visit shows only what still runs */
  }
}

/**
 * The time this visit asks for finished jobs from: the end of the last visit
 * (in the server's clock), fixed for the whole visit — so a job that finishes
 * now stays until the next visit, and one that finished before it is gone.
 * The first visit ever starts at the server's first answer. `seen` is called
 * with every answer's `now`; the last one is kept when the visit ends (the
 * section unmounts or the page goes away).
 */
export function useVisitSince(): { since: string | null; seen: (now: string) => void } {
  const [stored] = useState<string | null>(readLeft);
  const [first, setFirst] = useState<string | null>(null);
  const last = useRef<string | null>(null);
  useEffect(() => {
    const leave = () => {
      if (last.current) writeLeft(last.current);
    };
    window.addEventListener("pagehide", leave);
    return () => {
      window.removeEventListener("pagehide", leave);
      leave();
    };
  }, []);
  const seen = (now: string) => {
    last.current = now;
    if (stored === null && first === null) setFirst(now);
  };
  return { since: stored ?? first, seen };
}

/** "about 4 min left" — from the server's figure. */
export function timeLeft(seconds: number): string {
  if (seconds < 45) return "less than a minute left";
  const m = Math.round(seconds / 60);
  return m < 60 ? `about ${m} min left` : `about ${Math.floor(m / 60)} h ${m % 60} min left`;
}

const END_WORD: Record<string, string> = { done: "Done", failed: "Stopped", cancelled: "Cancelled" };

/** Retry on a failed make: the same request again. Recommended = the
 *  outline button; a permanent refusal offers it plainly, saying why. */
export function RetryButton({ it, onRetry, label }: {
  it: RunningItem;
  onRetry: (it: RunningItem) => void;
  label?: string;
}) {
  if (!it.retry) return null;
  return (
    <Button variant={it.retry.recommended ? "outline" : "ghost"} size="xs" title={it.retry.says}
      data-recommended={it.retry.recommended ? "yes" : "no"}
      aria-label={label ?? `Try item ${it.n} again`} onClick={() => onRetry(it)}>
      Retry
    </Button>
  );
}

/** An item's stage in the batch view — each square says its OWN stage
 *  (owner 2026-11-06: writing prompt → prompt ready → checking → checks
 *  pass → producing → its picture). */
export type Stage =
  | "waiting" | "writing" | "ready" | "checking" | "passed" | "producing" | "done" | "failed"
  | "stopped";

export function stageOf(it: RunningItem): Stage {
  if (it.state === "done") return "done";
  if (it.state === "failed") return "failed";
  if (it.state === "cancelled" || it.state === "skipped") return "stopped";
  if (it.prompt === "writing") return "writing";
  if (it.prompt === "checking") return "checking";
  if (it.state === "running") return "producing";
  if (it.prompt === "passed") return "passed";
  if (it.prompt === "written") return "ready";
  return "waiting";
}

const STAGE: Record<Stage, { icon: LucideIcon; label: string; tone: string; spin?: boolean; pulse?: boolean }> = {
  waiting: { icon: Clock, label: "Waiting", tone: "text-fg-muted" },
  writing: { icon: PenLine, label: "Writing prompt", tone: "text-accent", pulse: true },
  ready: { icon: FileText, label: "Prompt ready", tone: "text-fg" },
  checking: { icon: ShieldQuestion, label: "Checking", tone: "text-accent", pulse: true },
  passed: { icon: ShieldCheck, label: "Checks pass", tone: "text-success" },
  producing: { icon: Cog, label: "Producing", tone: "text-accent", spin: true },
  done: { icon: ImageIcon, label: "Done — its picture", tone: "text-fg" },
  failed: { icon: AlertTriangle, label: "Could not be made", tone: "text-warning" },
  stopped: { icon: XCircle, label: "Not made", tone: "text-fg-muted" },
};

/** The stages the legend names, in the order an item passes them; the two
 *  check stages only where prompts are checked (`checks`). */
const LEGEND: Stage[] = ["writing", "ready", "checking", "passed", "producing", "done"];
const CHECK_STAGES = new Set<Stage>(["checking", "passed"]);

/** Does this job check its prompts (the server's word, else what its items say)? */
function checksPrompts(job: Pick<RunningJob, "checks" | "items">): boolean {
  if (typeof job.checks === "boolean") return job.checks;
  return job.items.some((it) => it.prompt === "checking" || it.prompt === "passed");
}

/** Consecutive items of one model — a run makes every row of its first model,
 *  then the next, so the squares fill model by model, left to right. */
function byModel(items: RunningItem[]): { model: string | null; items: RunningItem[] }[] {
  const out: { model: string | null; items: RunningItem[] }[] = [];
  for (const it of items) {
    const last = out[out.length - 1];
    if (last && last.model === it.model) last.items.push(it);
    else out.push({ model: it.model, items: [it] });
  }
  return out;
}

/** A done item's result as a small preview — never a check mark (owner
 *  2026-11-06); a picture that cannot be shown says so. */
function DoneImage({ id, label }: { id: string; label: string }) {
  const [none, setNone] = useState(false);
  if (none) {
    return <ImageOff aria-label={`${label}: its picture cannot be shown`} className="size-5 text-fg-muted" />;
  }
  return (
    <img src={madeApi.thumbUrl({ url: `/api/assets/media/${encodeURIComponent(id)}/file` }, 256)}
      alt={label} loading="lazy" decoding="async" onError={() => setNone(true)}
      className="absolute inset-0 size-full object-cover" />
  );
}

/** One item as a small square: its stage's icon (a done one: its result).
 *  Its details sit ON the tile (owner 2026-11-06): point at it to see them,
 *  click to keep them open. */
function ItemSquare({ it, job, picked, onPick, checks, onRetry, onSkip }: {
  it: RunningItem;
  job: number;
  picked: boolean;
  onPick: (kept: boolean) => void;
  checks: boolean;
  onRetry: (it: RunningItem) => void;
  onSkip: (it: RunningItem) => void;
}) {
  const stage = stageOf(it);
  const { icon: Icon, tone, spin, pulse } = STAGE[stage];
  const says = squareSays(it, stage);
  // the square is an element of Make's Dock: Retry · Skip, above it (its details open below it)
  const items: DockItem[] = [
    ...(it.retry ? [{ id: "el:retry", icon: RotateCcw, member: MEMBER, primary: it.retry.recommended && !it.skip,
      label: `Try item ${it.n} again — ${it.retry.says}`, onSelect: () => onRetry(it) }] : []),
    ...(it.skip ? [{ id: "el:skip", icon: SkipForward, member: MEMBER, primary: true,
      label: `Skip item ${it.n}: it is never made`, onSelect: () => onSkip(it) }] : []),
  ];
  const el = useDockElement(`sq:${it.key}`, items.length ? { items, prefer: "above" } : null, { shape: "native" });
  return (
    <li>
      <TileBubble kept={picked} onKept={onPick}
        content={<ItemDetails it={it} job={job} stage={stage} says={says} checks={checks} />}>
        <button {...el} type="button" aria-pressed={picked} data-stage={stage}
          aria-label={`Item ${it.n} of job ${job}: ${says}`}
          className={cn(
            "relative flex size-[7rem] flex-col items-center justify-center gap-1 overflow-hidden rounded-md border bg-surface-subtle text-xs transition-colors hover:border-border",
            stage === "failed" ? "border-warning" : "border-border-subtle",
            picked && "ring-2 ring-accent",
          )}>
          {stage === "done" ? (it.asset_id ? <DoneImage id={it.asset_id} label={`Item ${it.n}`} />
            : <ImageOff aria-label={`Item ${it.n}: no picture kept`} className="size-5 text-fg-muted" />) : (
            <>
              <Icon aria-hidden="true" className={cn("size-5", tone, spin && "animate-spin [animation-duration:3s]",
                pulse && "animate-pulse")} />
              {stage === "producing" && it.pct != null && (
                <span className="tabular-nums text-fg">{Math.round(it.pct)} %</span>
              )}
            </>
          )}
          <span className="absolute left-0.5 top-0.5 rounded-sm bg-surface-elevated/80 px-0.5 text-3xs tabular-nums text-fg-muted">
            {it.n}
          </span>
          {stage === "producing" && (
            <span className="absolute inset-x-0 bottom-0 h-0.5 bg-accent" style={{ width: `${it.pct ?? 0}%` }}
              aria-hidden="true" />
          )}
        </button>
      </TileBubble>
    </li>
  );
}

/** What a square says in one line (its name for a screen reader, the
 *  details' headline). */
function squareSays(it: RunningItem, stage: Stage): string {
  const { label } = STAGE[stage];
  if (stage === "producing" && it.pct != null) return `${label} · ${Math.round(it.pct)} %`;
  if (stage === "failed" && it.prompt === "refused") return "Prompt refused";
  if (stage === "done") return "Done";
  if ((stage === "waiting" || stage === "ready" || stage === "passed") && it.gpu_wait) {
    return `${label} · ${it.gpu_wait}`;
  }
  return label;
}

/** "03:12:09" — a stored UTC time in the reader's own clock. */
export function clockOf(iso: string): string {
  // parseApiDate, not new Date: a backend stamp without a zone is UTC, and the
  // Date constructor read it as LOCAL time — every clock was off by the zone
  const d = parseApiDate(iso);
  return Number.isNaN(d.getTime()) ? iso
    : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

/** The times a square's details name, in the order an item passes them.
 *  `checks`: inside a mode that checks, "kept" is when the checks passed. */
export function timeline(it: RunningItem, checks: boolean): { label: string; at: string }[] {
  const t = it.times ?? {};
  const rows: [string | undefined, string][] = [
    [t.writing, "Prompt writing started"],
    [checks ? t.written : undefined, "Prompt ready"],
    [checks ? t.checking : undefined, "Check started"],
    [t.kept, checks ? "Checks passed" : "Prompt ready"],
    [t.queued, "In line for the GPU"],
    [t.started, "Producing since"],
    [t.finished, it.state === "done" ? "Done" : "Ended"],
  ];
  return rows.filter((r): r is [string, string] => typeof r[0] === "string")
    .map(([at, label]) => ({ label, at }));
}

/** A square's details: what it is now, its words and the words its model
 *  gets, when it passed each step, why it failed (Retry / Skip are the Dock's). */
function ItemDetails({ it, job, stage, says, checks }: {
  it: RunningItem;
  job: number;
  stage: Stage;
  says: string;
  checks: boolean;
}) {
  const times = timeline(it, checks);
  return (
    <div className="space-y-2" aria-label={`Item ${it.n} of job ${job}`}>
      <p className="font-medium">#{it.n} · {says}{it.model ? ` · ${it.model}` : ""}</p>
      {stage === "producing" && it.message && <p>{it.message}</p>}
      <dl className="space-y-1">
        <div><dt className="opacity-70">Your words</dt><dd className="break-words">{it.words}</dd></div>
        {it.model_words && (
          <div>
            <dt className="opacity-70">What the model gets (rewritten for this model)</dt>
            <dd className="break-words">{it.model_words}</dd>
          </div>
        )}
      </dl>
      {times.length > 0 && (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5" aria-label="When">
          {times.map((r) => (
            <div key={r.label} className="contents">
              <dt className="opacity-70">{r.label}</dt>
              <dd className="tabular-nums">{clockOf(r.at)}</dd>
            </div>
          ))}
        </dl>
      )}
      {stage === "failed" && (
        <p className="whitespace-pre-line break-words">{it.error ?? "okuro kept no reason"}</p>
      )}
      {stage === "failed" && it.retry && <p>{it.retry.says}</p>}
    </div>
  );
}

/** Where the run changes model: a tile of its own in the one list (owner
 *  2026-11-06), its click saying what that means. */
function ModelTile({ model, items, picked, onPick }: {
  model: string;
  items: RunningItem[];
  picked: boolean;
  onPick: (kept: boolean) => void;
}) {
  const done = items.filter((it) => it.state === "done").length;
  return (
    <li>
      <TileBubble kept={picked} onKept={onPick} content={
        <div className="space-y-1" aria-label={`Model change: ${model}`}>
          <p className="font-medium">Model change · {model}</p>
          <p>From here on the run uses {model}: {items.length} items, {done} done.</p>
          <p className="opacity-80">A run makes every item of one model, then the next — so each
            model loads once, not once per picture.</p>
        </div>
      }>
        <button type="button" aria-pressed={picked} data-stage="model"
          aria-label={`Model change: ${model}`}
          className={cn(
            "flex size-[7rem] flex-col items-center justify-center gap-1 overflow-hidden rounded-md border border-dashed border-border bg-surface-elevated p-1 text-center text-3xs text-fg-muted",
            picked && "ring-2 ring-accent",
          )}>
          <ArrowLeftRight aria-hidden="true" className="size-5" />
          <span className="line-clamp-3 break-words">{model}</span>
        </button>
      </TileBubble>
    </li>
  );
}

/** A job's items as ONE continuous list of small squares (owner 2026-11-06:
 *  not separated by model — a model change is a tile of its own), and a
 *  legend of the stages. */
function ItemSquares({ id, job, items, severalModels, checks, onRetry, onSkip }: {
  id: string;
  job: number;
  items: RunningItem[];
  severalModels: boolean;
  /** the job checks its prompts: the legend names the two check stages */
  checks: boolean;
  onRetry: (it: RunningItem) => void;
  onSkip: (it: RunningItem) => void;
}) {
  const [pick, setPick] = useState<string | null>(null);
  const kept = (key: string) => (on: boolean) => setPick(on ? key : null);
  const groups = severalModels ? byModel(items) : [{ model: null, items }];
  return (
    <div id={id} className="space-y-2 pt-1">
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-fg-muted" aria-label="What the squares show">
        {LEGEND.filter((s) => checks || !CHECK_STAGES.has(s)).map((s) => {
          const { icon: Icon, label, tone } = STAGE[s];
          return (
            <span key={s} className="inline-flex items-center gap-1">
              <Icon aria-hidden="true" className={`size-3.5 ${tone}`} />{label}
            </span>
          );
        })}
        {severalModels && (
          <span className="inline-flex items-center gap-1">
            <ArrowLeftRight aria-hidden="true" className="size-3.5" />Model change
          </span>
        )}
      </p>
      <ol className="flex flex-wrap gap-1.5" aria-label={`Items of job ${job}`}>
        {groups.map((g, i) => [
          g.model ? (
            <ModelTile key={`model-${i}`} model={g.model} items={g.items}
              picked={pick === `model-${i}`} onPick={kept(`model-${i}`)} />
          ) : null,
          ...g.items.map((it) => (
            <ItemSquare key={it.key} it={it} job={job} picked={it.key === pick} onPick={kept(it.key)}
              checks={checks} onRetry={onRetry} onSkip={onSkip} />
          )),
        ])}
      </ol>
    </div>
  );
}

/** Inside the "could not be made" bubble: what Retry does (Retry itself is the Dock's, at the bar). */
function RetryLine({ items }: { items: RunningItem[] }) {
  const offered = items.filter((it) => it.retry);
  if (!offered.length) return null;
  return <p className="mt-2">{offered[0]!.retry!.says}</p>;
}

/** The controls that apply to a bar now: the server's word, else (an older
 *  server) Cancel while it is active. */
export function barActions(job: RunningJob): JobAction[] {
  if (Array.isArray(job.actions)) return job.actions;
  return isActive(job) && (job.job_ids.length > 0 || job.run) ? ["cancel"] : [];
}

const CONTROL: Record<JobAction, { label: string; icon: LucideIcon; says: string }> = {
  pause: { label: "Pause", icon: Pause, says: "Nothing new starts; the one being made finishes" },
  resume: { label: "Resume", icon: Play, says: "Go on with what is still to make" },
  cancel: { label: "Cancel", icon: Square, says: "Stop it: what is not made yet is not made" },
  remove: { label: "Remove from list", icon: ListX, says: "Gone from this list for good — Made keeps the results" },
};

/** The bar's controls in the Dock at its head (owner 2026-11-04, in one order): the ones that apply now. */
function barItems(job: RunningJob, n: number, onAction: (job: RunningJob, action: JobAction) => void): DockItem[] {
  return (["pause", "resume", "cancel", "remove"] as const).filter((a) => barActions(job).includes(a)).map((a) => {
    const { label, icon, says } = CONTROL[a];
    return { id: `el:${a}`, icon, member: MEMBER, label: `${label} job ${n} — ${says}`, onSelect: () => onAction(job, a) };
  });
}

function JobBar({ job, n, onAction, onOpenMade, onRetry, onSkip, gone }: {
  job: RunningJob;
  n: number;
  onAction: (job: RunningJob, action: JobAction) => void;
  onOpenMade?: (job: RunningJob) => void;
  onRetry: (job: RunningJob, items: RunningItem[]) => void;
  onSkip: (job: RunningJob, it: RunningItem) => void;
  /** removed from the list, its Undo still open: not shown */
  gone?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const active = isActive(job);
  const items = `job-${n}-items`;
  const time = !active
    ? END_WORD[job.state] ?? job.state
    : job.stopped
      ? "Stopped"
      : job.paused
        ? "Paused"
        : job.time_left?.seconds != null
          ? timeLeft(job.time_left.seconds)
          : "time unknown — never measured here";
  const lost = job.failed + job.cancelled;
  const severalModels = new Set(job.items.map((it) => it.model).filter(Boolean)).size > 1;
  const now = job.now
    ?? (lost ? `${lost} could not be made` : active ? "Working" : "Everything is in Made");
  const failed = job.items.filter((it) => it.state === "failed");
  // the bar's head is an element of Make's Dock: its controls, Retry, Open in Made (primary)
  const retryable = failed.filter((it) => it.retry);
  const head = useDockElement(`job:${job.key}`, gone ? null : { items: [
    ...barItems(job, n, onAction),
    ...(retryable.length ? [{ id: "el:retry", icon: RotateCcw, member: MEMBER,
      label: retryable.length > 1 ? `Retry ${retryable.length} — try the ${retryable.length} again` : `Retry #${retryable[0]!.n} — try it again`,
      onSelect: () => onRetry(job, retryable) }] : []),
    ...(!active && job.done > 0 && onOpenMade ? [{ id: "el:open-in-made", icon: FolderOpen, member: MEMBER, primary: true,
      label: `Open job ${n} in Made`, onSelect: () => onOpenMade(job) }] : []),
    // a named group: the head holds its own open/close button, which a widget role would swallow
  ] }, { shape: "group", label: `Job ${n}` });
  if (gone) return null;
  return (
    <li className="space-y-2 rounded-md border border-border-subtle px-3 py-2" aria-label={`Job ${n}`}>
      <div {...head} className="flex items-center gap-2 rounded-sm">
        <Button variant="ghost" size="icon-xs" aria-expanded={open} aria-controls={items}
          onClick={() => setOpen(!open)} aria-label={open ? `Close job ${n}` : `Open job ${n}: one square per item`}>
          {open ? <ChevronDown aria-hidden="true" /> : <ChevronRight aria-hidden="true" />}
        </Button>
        <span className="shrink-0 text-sm text-fg">Job {n}</span>
        <span className="shrink-0 text-sm text-fg-muted">{job.module_name}</span>
        <span className="min-w-0 flex-1 truncate text-sm text-fg" title={job.description}>{job.description}</span>
        <span className="shrink-0 text-sm tabular-nums text-fg">{job.done} of {job.total}</span>
      </div>
      <Progress value={Math.round(job.pct)} className="h-1.5" aria-label={`Job ${n}`} />
      {/* the same two lines on every bar, in the same order: the time, then what it does now */}
      <p className={`text-xs ${job.stopped ? "text-warning" : "text-fg"}`}>
        {time}
        {active && !job.paused && !job.stopped && job.time_left?.seconds != null && job.time_left.basis && (
          <span className="text-fg-muted"> · {job.time_left.basis}</span>
        )}
      </p>
      <div className="flex min-w-0 items-center gap-1 text-xs">
        <p className="min-w-0 truncate text-fg-muted" title={now} aria-live="polite">{now}</p>
        {/* failures say why, whatever the now line says (owner 2026-11-03) */}
        {failed.length > 0 && job.now && (
          <span className="shrink-0 text-warning">· {failed.length} could not be made</span>
        )}
        {failed.length > 0 && (
          <ReasonBubble label={`Why ${failed.length} of job ${n} could not be made`}>
            <FailureReasons failed={failed}
              title={failed.length === 1 ? `Why #${failed[0]!.n} could not be made`
                : `Why ${failed.length} could not be made`} />
            <RetryLine items={failed} />
          </ReasonBubble>
        )}
      </div>
      {/* every item as a small square (owner 2026-11-04): a done one shows its result */}
      {open && (
        <ItemSquares id={items} job={n} items={job.items} severalModels={severalModels}
          checks={checksPrompts(job)}
          onRetry={(one) => onRetry(job, [one])} onSkip={(one) => onSkip(job, one)} />
      )}
    </li>
  );
}

/**
 * Make's jobs, one bar each, oldest first — read from the server on every
 * visit. Nothing shows when nothing runs and nothing finished since the last
 * visit.
 */
export function RunningJobs({ onOpenMade }: {
  /** a finished job's results: a list run's group, a make of several models' compare, or Made */
  onOpenMade?: (to?: { group?: string; compare?: string }) => void;
}) {
  const qc = useQueryClient();
  const visit = useVisitSince();
  const since = visit.since;
  // Cancel and Remove wait out their Undo (never a confirm); a removed bar leaves at once
  const holdBack = useHeldBack();
  const [removed, setRemoved] = useState<ReadonlySet<string>>(new Set());
  const [seenNow, setSeenNow] = useState<string | null>(null);
  const q = useQuery({
    queryKey: ["make", "running", since],
    queryFn: () => makeApi.running(since),
    // the first visit ever moves `since` once: the bars stay while it asks again
    placeholderData: keepPreviousData,
    // EVERY visit asks the server, however fresh the cache (the app's
    // staleTime is 5 s: a quick Made → Make showed the cache unasked)
    refetchOnMount: "always",
    refetchInterval: (s) => (s.state.data?.jobs?.some(isActive) ? 3000 : 10000),
  });
  // every answer's server time: the first visit's start, and this visit's end
  if (q.data?.now && q.data.now !== seenNow) {
    setSeenNow(q.data.now);
    visit.seen(q.data.now);
  }
  const jobs = Array.isArray(q.data?.jobs) ? q.data.jobs : [];
  // an item finished: "Recently made" and Made read it again
  const made = jobs.reduce((n, j) => n + j.done, 0);
  useEffect(() => {
    if (made > 0) void qc.invalidateQueries({ queryKey: ["made"] });
  }, [made, qc]);
  if (!jobs.length) return null;
  const running = jobs.filter(isActive).length;
  const finished = jobs.length - running;

  async function act(fail: string, run: () => Promise<unknown>) {
    try {
      await run();
    } catch (e) {
      toastError(fail, e);
    }
    await qc.invalidateQueries({ queryKey: ["make"] });
  }

  const rows = (items: RunningItem[]) =>
    items.map((it) => it.row ?? Number(it.key.split(":").pop())).filter((r) => Number.isFinite(r));

  // the Make job an item belongs to: a make of several pictures is ONE job
  // with one square per picture (owner 2026-11-17) — each job asked once
  const jobsOf = (items: RunningItem[]) => [...new Set(items.map((it) => it.job ?? it.key))];

  // Retry: the same request again — a make's new job takes the failed one's
  // place; a list run makes its failed rows again (one call for the run)
  function retry(job: RunningJob, items: RunningItem[]) {
    void act("Could not try this again", () => (job.run
      ? makeApi.retryRows(job.run, rows(items))
      : Promise.all(jobsOf(items).map((id) => makeApi.retry(id)))));
  }

  // Skip: an item still in line is never made (one being made finishes)
  function skip(job: RunningJob, it: RunningItem) {
    void act("Could not skip this one", () => (job.run
      ? makeApi.skipRows(job.run, rows([it]))
      : makeApi.skip(it.job ?? it.key)));
  }

  // The bar's controls: a list run as one, a make by its jobs
  function control(job: RunningJob, action: JobAction) {
    const run = job.run;
    const each = (fn: (id: string) => Promise<unknown>) => Promise.all(job.job_ids.map(fn));
    const calls: Record<JobAction, () => Promise<unknown>> = {
      pause: () => (run ? makeApi.pauseRun(run) : each(makeApi.pause)),
      resume: () => (run ? makeApi.resumeRun(run) : each(makeApi.resume)),
      // a list run stops as one: its job, then every row not made yet
      cancel: () => (run ? makeApi.cancelRun(run) : each(makeApi.cancel)),
      remove: () => (run ? makeApi.removeRun(run) : makeApi.remove(jobsOf(job.items))),
    };
    const send = () => act(`Could not ${CONTROL[action].label.toLowerCase()} this job`, calls[action]);
    const n = jobs.indexOf(job) + 1;
    if (action === "cancel") {
      holdBack(`cancel:${job.key}`, `Job ${n} stops when this message goes`, { send });
    } else if (action === "remove") {
      holdBack(`remove:${job.key}`, `Job ${n} is off the list — Made keeps its results`, {
        hide: () => setRemoved((r) => new Set(r).add(job.key)),
        show: () => setRemoved((r) => {
          const next = new Set(r);
          next.delete(job.key);
          return next;
        }),
        send,
      });
    } else {
      void send();
    }
  }

  return (
    <section className="space-y-2" aria-label="Your jobs">
      <p className="text-xs text-fg-muted">
        Running now · {running}{finished > 0 ? ` · ${finished} finished since your last visit` : ""}
      </p>
      <ol className="space-y-2">
        {jobs.map((job, i) => (
          <JobBar key={job.key} job={job} n={i + 1} onAction={control} gone={removed.has(job.key)}
            onRetry={retry} onSkip={skip}
            onOpenMade={onOpenMade && ((j) => onOpenMade(
              j.run ? { group: j.run } : j.compare ? { compare: j.compare } : undefined))} />
        ))}
      </ol>
    </section>
  );
}
