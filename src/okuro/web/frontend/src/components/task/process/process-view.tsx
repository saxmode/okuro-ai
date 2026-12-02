import { Fragment, useEffect, useMemo, useRef } from "react";
import { TONE_TEXT } from "@/lib/color-class";
import { roleOf } from "@/lib/status-vocabulary";
import {
  CircleCheck,
  CircleDashed,
  CircleHelp,
  CircleMinus,
  CircleX,
  Flag,
  Lock,
} from "lucide-react";
import type { DecisionGateInfo } from "@/lib/api";
import type { ArtifactInfo, SnapshotSubtask, TaskSnapshot } from "@/types/api";
import { useGates } from "@/hooks/use-gates";
import { formatAge, formatDuration } from "@/lib/format";
import {
  buildProcess,
  partIsLive,
  type ProcessEntry,
  type ProcessFocus,
  type ProcessGate,
  type ProcessModel,
  type ProcessStep,
  type StepState,
} from "@/lib/process";
import { AnsweredGate, FutureGate, OpenGate, SkippedGate, gateDecisionLine } from "./process-gate";
import { replanForGate } from "@/lib/replan";
import type { ReplanView } from "@/types/api";
import { InlineReader } from "./evidence";

/**
 * PROCESS VIEW — the task page as one vertical line (owner decision
 * db6aae01). Every step in run order; every decision gate inline above the
 * step it gates, carrying its evidence when open, its answer once decided,
 * and greyed while still to come. No overlay, no bottom sheet: the question
 * is IN the process, and the Now bar at the top jumps to it.
 */
/** Selecting a part shows its detail (transcript) in the side panel. */
export interface PartSelection {
  selectedPart?: string;
  onSelectPart?: (subtaskId: string) => void;
  /** "<anchor>@<nonce>" — scroll to that step / gate (the deck's "Show in
   *  process"); a new nonce jumps again to the same anchor. */
  jumpTo?: string;
}

export function ProcessView({
  taskId,
  snapshot,
  artifacts,
  selectedPart,
  onSelectPart,
  jumpTo,
}: {
  taskId: string;
  snapshot: TaskSnapshot | null | undefined;
  artifacts: ArtifactInfo[];
} & PartSelection) {
  const { data } = useGates(taskId);
  const model = useMemo(
    () => buildProcess(snapshot, data?.gates_enabled === false ? [] : data?.gates, artifacts),
    [snapshot, data, artifacts],
  );
  return (
    <ProcessTimeline
      taskId={taskId}
      snapshot={snapshot}
      model={model}
      selectedPart={selectedPart}
      onSelectPart={onSelectPart}
      jumpTo={jumpTo}
    />
  );
}

function scrollToAnchor(anchor: string, smooth = true) {
  if (!anchor) return;
  document.getElementById(anchor)?.scrollIntoView({
    behavior: smooth ? "smooth" : "auto",
    block: "start",
  });
}

export function ProcessTimeline({
  taskId,
  snapshot,
  model,
  selectedPart,
  onSelectPart,
  jumpTo,
}: {
  taskId: string;
  snapshot: TaskSnapshot | null | undefined;
  model: ProcessModel;
} & PartSelection) {
  // Land on what needs the owner — once per task and focus, never yanking
  // the page while someone reads further up.
  const landed = useRef("");
  const focusKey = `${taskId}|${model.focus.anchor}`;
  useEffect(() => {
    if (!model.focus.anchor || landed.current === focusKey) return;
    landed.current = focusKey;
    // Land one entry ABOVE the focus, so what led to it stays in view: the
    // step whose deliverable the question rests on, or the decision before.
    const i = model.entries.findIndex((e) => e.key === model.focus.anchor);
    const landing = i > 0 ? model.entries[i - 1]!.key : model.focus.anchor;
    const raf = requestAnimationFrame(() => scrollToAnchor(landing, false));
    return () => cancelAnimationFrame(raf);
  }, [focusKey, model.focus.anchor, model.entries]);

  // A jump from the deck wins over the landing (it is the newer intent).
  useEffect(() => {
    const anchor = (jumpTo ?? "").split("@")[0] ?? "";
    if (!anchor) return;
    landed.current = focusKey;
    const raf = requestAnimationFrame(() => scrollToAnchor(anchor));
    return () => cancelAnimationFrame(raf);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jumpTo]);

  let lastGroup = "";
  return (
    <div className="pb-6" data-testid="process-view">
      <NowBar focus={model.focus} counts={model.counts} />
      <ol className="relative mt-4 space-y-3 before:absolute before:bottom-2 before:left-2.5 before:top-2 before:w-px before:bg-border-subtle">
        {model.entries.map((entry) => {
          let groupHeader: string | null = null;
          if (entry.kind === "step" && entry.group && entry.group !== lastGroup) {
            groupHeader = entry.group;
          }
          if (entry.kind === "step") lastGroup = entry.group;
          return (
            <Fragment key={entry.key}>
              {groupHeader && (
                <li className="relative pl-8 pt-2" aria-hidden>
                  <span className="text-3xs font-semibold case-label tracking-wider text-tertiary">
                    {groupHeader}
                  </span>
                </li>
              )}
              <EntryRow
                entry={entry}
                taskId={taskId}
                snapshot={snapshot}
                selectedPart={selectedPart}
                onSelectPart={onSelectPart}
              />
            </Fragment>
          );
        })}
        {model.focus.kind === "finished" && (
          <Outcome model={model} taskId={taskId} />
        )}
      </ol>
    </div>
  );
}


const FOCUS_ACTION: Record<ProcessFocus["kind"], string> = {
  question: "Go to the question",
  running: "Go to the step",
  finished: "Go to the outcome",
  stopped: "Go to the last step",
  failed: "Go to the failure",
  idle: "Go to the next step",
};

/** One line, pinned at the top of the process: what is happening and a jump. */
function NowBar({ focus, counts }: { focus: ProcessFocus; counts: ProcessModel["counts"] }) {
  return (
    <div
      className="sticky top-0 z-10 -mx-1 flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-border bg-surface px-1 py-2"
      data-testid="now-bar"
    >
      <span className={`text-2xs font-semibold case-label tracking-wider ${TONE_TEXT[roleOf(focus.kind)]}`}>
        {focus.label}
      </span>
      {focus.detail && <span className="text-xs text-fg">{focus.detail}</span>}
      <span className="text-2xs tabular-nums text-tertiary">
        {counts.done}/{counts.steps} steps · {counts.decided} decided
        {counts.toCome > 0 ? ` · ${counts.toCome} to come` : ""}
      </span>
      {focus.anchor && (
        <button
          type="button"
          onClick={() => scrollToAnchor(focus.anchor)}
          className="ml-auto min-h-8 rounded border border-border px-2 text-2xs text-fg-muted hover:border-border-hover hover:text-fg"
        >
          {FOCUS_ACTION[focus.kind]}
        </button>
      )}
    </div>
  );
}

const STEP_MARK: Record<StepState, { icon: typeof CircleCheck | null }> = {
  done: { icon: CircleCheck },
  running: { icon: null },
  waiting: { icon: CircleHelp },
  pending: { icon: CircleDashed },
  failed: { icon: CircleX },
  skipped: { icon: CircleMinus },
};

function Marker({ entry }: { entry: ProcessEntry }) {
  const base = "absolute left-0 top-0.5 flex h-5 w-5 items-center justify-center bg-background";
  if (entry.kind === "gate") {
    const Icon =
      entry.state === "open" ? CircleHelp : entry.state === "answered" ? Lock : CircleDashed;
    const cls =
      entry.state === "open"
        ? "text-warning"
        : entry.state === "answered"
          ? "text-fg-muted"
          : "text-disabled";
    return (
      <span className={base} aria-hidden>
        <Icon className={`h-4 w-4 ${cls}`} />
      </span>
    );
  }
  if (entry.state === "running") {
    return (
      <span className={base} aria-hidden>
        <span className="h-2.5 w-2.5 animate-pulse rounded-full bg-accent" />
      </span>
    );
  }
  const mark = STEP_MARK[entry.state];
  const Icon = mark.icon ?? CircleDashed;
  return (
    <span className={base} aria-hidden>
      <Icon className={`h-4 w-4 ${TONE_TEXT[roleOf(entry.state)]}`} />
    </span>
  );
}

function EntryRow({
  entry,
  taskId,
  snapshot,
  selectedPart,
  onSelectPart,
}: {
  entry: ProcessEntry;
  taskId: string;
  snapshot: TaskSnapshot | null | undefined;
} & PartSelection) {
  return (
    <li id={entry.key} className="relative scroll-mt-24 pl-8 md:scroll-mt-16" data-state={entry.state}>
      <Marker entry={entry} />
      {entry.kind === "gate" ? (
        <GateBody
          entry={entry}
          taskId={taskId}
          since={snapshot?.blocker?.since}
          replan={replanForGate(snapshot?.replans, entry.gate.gate_id)}
        />
      ) : (
        <StepBody
          entry={entry}
          taskId={taskId}
          selectedPart={selectedPart}
          onSelectPart={onSelectPart}
        />
      )}
    </li>
  );
}

function GateBody({
  entry,
  taskId,
  since,
  replan,
}: {
  entry: ProcessGate;
  taskId: string;
  since?: string;
  replan?: ReplanView;
}) {
  switch (entry.state) {
    case "open":
      return <OpenGate entry={entry} taskId={taskId} since={since} replan={replan} />;
    case "answered":
      return <AnsweredGate entry={entry} taskId={taskId} />;
    case "skipped":
      return <SkippedGate entry={entry} />;
    default:
      return <FutureGate entry={entry} />;
  }
}

const STATE_WORD: Record<StepState, string> = {
  done: "done",
  running: "running",
  waiting: "waiting",
  pending: "",
  failed: "failed",
  skipped: "skipped",
};

function stepDuration(entry: ProcessStep): number {
  return (entry.phase.subtasks ?? []).reduce((n, s) => n + (s.duration || 0), 0);
}

function partWho(s: SnapshotSubtask): string {
  if (s.job) return `job · ${s.job.kind}`;
  return s.role;
}

function StepBody({
  entry,
  taskId,
  selectedPart,
  onSelectPart,
}: { entry: ProcessStep; taskId: string } & PartSelection) {
  const phase = entry.phase;
  const muted = entry.state === "pending" || entry.state === "skipped";
  const duration = stepDuration(entry);
  const live = entry.state === "running" || entry.state === "waiting" || entry.state === "failed";
  const parts = phase.subtasks ?? [];
  return (
    <div data-testid={`process-step-${phase.id}`}>
      <div className="flex flex-wrap items-baseline gap-x-2">
        <span className="text-2xs tabular-nums text-tertiary">{phase.id}</span>
        {onSelectPart && parts[0] && !live ? (
          <button
            type="button"
            onClick={() => onSelectPart(parts[0]!.id)}
            title="Show this step's detail"
            className={`text-left text-sm hover:underline ${muted ? "text-tertiary" : "text-fg"} ${
              entry.state === "skipped" ? "line-through" : ""
            }`}
          >
            {entry.title}
          </button>
        ) : (
          <span
            className={`text-sm ${muted ? "text-tertiary" : "text-fg"} ${
              entry.state === "skipped" ? "line-through" : ""
            } ${live ? "font-medium" : ""}`}
          >
            {entry.title}
          </span>
        )}
        {STATE_WORD[entry.state] && (
          <span
            className={`text-3xs case-label tracking-wider ${
              TONE_TEXT[roleOf(entry.state)]
            }`}
          >
            {STATE_WORD[entry.state]}
          </span>
        )}
        {duration > 0 && (
          <span className="text-2xs tabular-nums text-tertiary">{formatDuration(duration)}</span>
        )}
        {!live && parts.length > 0 && (
          <span className="text-2xs text-disabled">
            {Array.from(new Set(parts.map(partWho))).join(" · ")}
          </span>
        )}
      </div>

      {live && (
        <ul className="mt-2 space-y-2">
          {parts.map((s) => (
            <Part
              key={s.id}
              part={s}
              selected={selectedPart === s.id}
              onSelect={onSelectPart}
            />
          ))}
        </ul>
      )}

      {entry.state === "pending" && parts[0]?.description && (
        <p className="mt-0.5 line-clamp-1 text-xs text-disabled">{parts[0].description}</p>
      )}

      {entry.artifacts.length > 0 && (
        <div className="mt-1.5 space-y-1">
          {entry.artifacts.map((a) => (
            <InlineReader
              key={a.id ?? a.name}
              taskId={taskId}
              artifactId={a.source === "brain" && a.id ? a.id : a.name}
              label={a.title || a.name}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function Part({
  part,
  selected,
  onSelect,
}: {
  part: SnapshotSubtask;
  selected?: boolean;
  onSelect?: (subtaskId: string) => void;
}) {
  const job = part.job;
  // Runs and variants (test_batch); a pull's bytes are in the feed part.
  const progress = job?.progress?.unit === "runs" ? job.progress : null;
  const settled = progress ? progress.done + (progress.failed ?? 0) : 0;
  const pct = progress && progress.total ? Math.round((settled / progress.total) * 100) : null;
  const live = partIsLive(part);
  const body = (
    <>
      <div className="flex flex-wrap items-baseline gap-x-2 text-2xs">
        {live && (
          <span
            className="inline-block h-1.5 w-1.5 self-center rounded-full bg-accent motion-safe:animate-pulse"
            data-testid={`part-live-${part.id}`}
            aria-hidden
          />
        )}
        <span className="tabular-nums text-tertiary">{part.id}</span>
        <span className="text-fg-muted">{partWho(part)}</span>
        <span className="text-3xs case-label tracking-wider text-accent">{part.label}</span>
        {part.started_at && (
          <span className="tabular-nums text-tertiary">started {formatAge(part.started_at)}</span>
        )}
      </div>
      <p className="mt-1 line-clamp-2 text-xs text-fg">{part.description}</p>
      {progress && pct !== null && (
        <div className="mt-2">
          <div className="h-1 rounded-full bg-border">
            <div className={`h-full rounded-full bg-accent ${PCT_WIDTH[Math.round(pct / 10)] ?? "w-0"}`} />
          </div>
          <p className="mt-1 text-2xs tabular-nums text-tertiary">
            {progress.variants_done} of {progress.variants_total} variants · {settled} of{" "}
            {progress.total} {progress.unit}
            {(progress.failed ?? 0) > 0 ? ` · ${progress.failed} failed` : ""}
          </p>
        </div>
      )}
      {part.error && <p className="mt-1 text-xs text-error">{part.error}</p>}
    </>
  );
  const frame = `rounded border px-3 py-2 ${selected ? "border-accent" : "border-border"} bg-surface ${
    live ? "shadow-[0_0_12px_var(--color-accent-subtle)]" : ""
  }`;
  return (
    <li>
      {onSelect ? (
        <button
          type="button"
          onClick={() => onSelect(part.id)}
          aria-pressed={selected}
          className={`block w-full text-left transition-colors hover:border-border-hover ${frame}`}
        >
          {body}
        </button>
      ) : (
        <div className={frame}>{body}</div>
      )}
    </li>
  );
}

/** Tenths as width utilities — no inline style on this surface. */
const PCT_WIDTH = [
  "w-0",
  "w-1/10",
  "w-2/10",
  "w-3/10",
  "w-4/10",
  "w-5/10",
  "w-6/10",
  "w-7/10",
  "w-8/10",
  "w-9/10",
  "w-full",
];

/** THE END OF THE LINE once the run is done: what it decided and produced. */
function Outcome({ model, taskId }: { model: ProcessModel; taskId: string }) {
  const decided = model.entries.filter(
    (e): e is ProcessGate => e.kind === "gate" && e.state === "answered",
  );
  const last: DecisionGateInfo | undefined = decided[decided.length - 1]?.gate;
  const steps = model.entries.filter((e): e is ProcessStep => e.kind === "step");
  const finalArtifacts = steps[steps.length - 1]?.artifacts ?? [];
  return (
    <li id="process-outcome" className="relative scroll-mt-24 pl-8 md:scroll-mt-16" data-testid="process-outcome">
      <span className="absolute left-0 top-0.5 flex h-5 w-5 items-center justify-center bg-background" aria-hidden>
        <Flag className="h-4 w-4 text-success" />
      </span>
      <div className="rounded-lg border border-success/40 bg-surface p-3">
        <div className="text-2xs font-semibold case-label tracking-wider text-success">Outcome</div>
        {last && (
          <p className="mt-1 text-sm text-fg">
            Last decision: <span className="font-medium">{gateDecisionLine(last)}</span>
          </p>
        )}
        <p className="mt-0.5 text-xs text-fg-muted">
          {model.counts.done} of {model.counts.steps} steps ran · {model.counts.decided} decisions
          {steps.some((s) => s.state === "skipped")
            ? ` · ${steps.filter((s) => s.state === "skipped").length} skipped by a decision`
            : ""}
        </p>
        {finalArtifacts.length > 0 && (
          <div className="mt-2 space-y-1">
            {finalArtifacts.map((a) => (
              <InlineReader
                key={a.id ?? a.name}
                taskId={taskId}
                artifactId={a.source === "brain" && a.id ? a.id : a.name}
                label={a.title || a.name}
              />
            ))}
          </div>
        )}
      </div>
    </li>
  );
}
