/**
 * "STARTING TASK…" AT THE CLICK, THE SAME TOAST TURNS INTO "TASK STARTED"
 * (owner rule 2026-10-04: "The toast needs to say: starting task, task
 * started, and be visible immediately.")
 *
 * The task_started announcement (lib/task-started.ts) fires when the engine
 * writes the task — seconds after a click, up to 20 s for a Try that the
 * onboarding consumer picks up. So every click that starts a task opens its
 * toast HERE, before the request leaves, and the announcement upgrades it.
 *
 * ONE CORRELATION TOKEN. `startTask` makes a start id and hands the request
 * an `X-Okuro-Start-Id` header; the backend binds it to the new task
 * (orchestrator/start_token.py) and the `task_started` frame carries it back
 * as `start_id`. A start whose task is created later by a consumer (Try,
 * Start again) is matched by the id the response names instead — the request
 * id, which the consumer binds as that task's start id. A response that names
 * the task id is matched by that too. Any of the three settles the toast.
 *
 * Ends of one start, all on ONE toast id:
 *   loading "Starting task…" → success "Task started · Open task"
 *                            → error   "<reason>"            (HTTP or refused)
 *                            → info    "Queued — …"          (waits its turn)
 *                            → info    "Already running · Open task"
 *                            → dismissed (the start turned out not to be one:
 *                              a licence question, a clarity gate)
 * Dedupe stays the watcher's: one toast per task per tab, no replay — a
 * start never adds a second toast, it only re-labels its own.
 */
import { toast } from "@/components/ui/toast";
import { taskHref, type TaskStartedFrame } from "@/lib/task-started";

export const START_HEADER = "X-Okuro-Start-Id";
/** Long enough to reach the link (same as the task-started toast). */
export const STARTED_TOAST_MS = 8_000;
/** No announcement this long after the server accepted the start: stop
 *  spinning and say what is known. */
export const START_WAIT_MS = 60_000;

export type StartHeaders = Record<string, string>;

/** What the start response tells us about the task it will become. */
export interface StartLink {
  /** The task id, when the response already knows it. */
  taskId?: string | null;
  /** Other ids the task_started frame may carry as `start_id` (a request id). */
  startIds?: (string | null | undefined)[];
  /** The response returned an existing run (an open request) — nothing new
   *  will be announced. */
  alreadyRunning?: boolean;
  /** The response started nothing (a clarity gate, a licence question). */
  notStarted?: boolean;
}

interface PendingStart {
  toastId: string;
  label: string;
  keys: Set<string>;
  accepted: boolean;
  taskId: string | null;
  timer: ReturnType<typeof setTimeout> | null;
  /** Settled: its toast said its last word. */
  done: boolean;
}

/** key (start id | request id | task id) → its pending start. */
const pending = new Map<string, PendingStart>();
/** Tasks the watcher already announced on their own in this page life. */
const announced = new Set<string>();
let navigator_: ((href: string) => void) | null = null;

/** The shell's router navigate (set by TaskStartedWatcher). */
export function setStartNavigator(fn: ((href: string) => void) | null): void {
  navigator_ = fn;
}

function go(href: string) {
  if (navigator_) navigator_(href);
  else window.location.assign(href);
}

function newStartId(): string {
  // Not crypto.randomUUID: it is secure-context only, and okuro is served
  // over plain http on the LAN.
  const rnd = Math.random().toString(36).slice(2, 10).padEnd(8, "0");
  return `st-${Date.now().toString(36)}-${rnd}`;
}

function drop(p: PendingStart) {
  p.done = true;
  if (p.timer) clearTimeout(p.timer);
  p.timer = null;
  for (const k of p.keys) if (pending.get(k) === p) pending.delete(k);
}

function openAction(taskId: string) {
  return { label: "Open task", onClick: () => go(taskHref(taskId)) };
}

function errorText(e: unknown): string {
  if (e instanceof Error && e.message) return e.message;
  return typeof e === "string" && e ? e : "The task could not start";
}

export interface TaskStart {
  readonly id: string;
  readonly headers: StartHeaders;
  /** The server took the start; link the ids its response names. */
  accepted(link?: StartLink): void;
  /** The start failed before a task existed. */
  failed(reason: unknown): void;
  /** Not a start after all — remove the toast without a word. */
  cancel(): void;
}

/** Open the "Starting task…" toast NOW and return the start's token. */
export function beginTaskStart(label: string): TaskStart {
  const id = newStartId();
  const p: PendingStart = {
    toastId: `task-start-${id}`,
    label,
    keys: new Set([id]),
    accepted: false,
    taskId: null,
    timer: null,
    done: false,
  };
  pending.set(id, p);
  toast.loading(label, { id: p.toastId, description: "Starting task…" });

  return {
    id,
    headers: { [START_HEADER]: id },
    accepted(link = {}) {
      if (p.done) return;
      if (link.notStarted) {
        drop(p);
        toast.dismiss(p.toastId);
        return;
      }
      p.accepted = true;
      p.taskId = link.taskId || null;
      for (const k of [link.taskId, ...(link.startIds ?? [])]) {
        if (k) {
          p.keys.add(k);
          pending.set(k, p);
        }
      }
      if (p.taskId && announced.has(p.taskId)) {
        // The watcher beat the response and toasted the task on its own.
        drop(p);
        toast.dismiss(p.toastId);
        return;
      }
      if (link.alreadyRunning) {
        drop(p);
        toast.info(label, {
          id: p.toastId,
          description: "Already running",
          duration: STARTED_TOAST_MS,
          ...(p.taskId ? { action: openAction(p.taskId) } : {}),
        });
        return;
      }
      p.timer = setTimeout(() => {
        drop(p);
        toast.info(label, {
          id: p.toastId,
          description: p.taskId
            ? "Task created — still starting"
            : "Not started yet — it starts when okuro is free",
          duration: STARTED_TOAST_MS,
          ...(p.taskId ? { action: openAction(p.taskId) } : {}),
        });
      }, START_WAIT_MS);
    },
    failed(reason) {
      if (p.done) return;
      drop(p);
      toast.error(label, { id: p.toastId, description: errorText(reason) });
    },
    cancel() {
      if (p.done) return;
      drop(p);
      toast.dismiss(p.toastId);
    },
  };
}

/**
 * Run one task start: toast first, then the request with the start header.
 * `link` reads the response; `isNotAStart(e)` marks an error that only asks
 * the user something (a licence confirm) — the toast goes, no error shown.
 */
export async function startTask<T>(
  label: string,
  run: (headers: StartHeaders) => Promise<T>,
  opts: { link?: (res: T) => StartLink; isNotAStart?: (e: unknown) => boolean } = {},
): Promise<T> {
  const s = beginTaskStart(label);
  try {
    const res = await run(s.headers);
    s.accepted(opts.link?.(res) ?? {});
    return res;
  } catch (e) {
    if (opts.isNotAStart?.(e)) s.cancel();
    else s.failed(e);
    throw e;
  }
}

function find(...keys: (string | undefined)[]): PendingStart | undefined {
  for (const k of keys) {
    if (k && pending.has(k)) return pending.get(k);
  }
  return undefined;
}

/**
 * A fresh, admitted `task_started` frame. True when it settled a pending
 * start (that toast now says "Task started"); false leaves the watcher to
 * toast it on its own. `onTaskPage`: the user already looks at that task.
 */
export function settleStarted(frame: TaskStartedFrame, onTaskPage: boolean): boolean {
  const p = find(frame.start_id, frame.task_id);
  if (!p) {
    announced.add(frame.task_id);
    return false;
  }
  drop(p);
  if (onTaskPage) {
    toast.dismiss(p.toastId);
    return true;
  }
  toast.success(frame.title || p.label, {
    id: p.toastId,
    description: "Task started",
    duration: STARTED_TOAST_MS,
    action: openAction(frame.task_id),
  });
  return true;
}

export interface TaskStartEndFrame {
  type: "task_start_failed" | "task_start_queued";
  start_id: string;
  reason: string;
}

export function isTaskStartEndFrame(msg: unknown): msg is TaskStartEndFrame {
  const m = msg as Partial<TaskStartEndFrame> | null;
  return (
    !!m &&
    (m.type === "task_start_failed" || m.type === "task_start_queued") &&
    typeof m.start_id === "string" &&
    m.start_id.length > 0
  );
}

/** A refused or queued start from the server. Only a start THIS tab is
 *  waiting on is shown — the frame is never news to anyone else. */
export function settleStartEnd(frame: TaskStartEndFrame): boolean {
  const p = find(frame.start_id);
  if (!p) return false;
  drop(p);
  if (frame.type === "task_start_failed") {
    toast.error(p.label, { id: p.toastId, description: frame.reason || "The task could not start" });
  } else {
    toast.info(p.label, { id: p.toastId, description: frame.reason, duration: STARTED_TOAST_MS });
  }
  return true;
}

/** Test seam: forget every pending start. */
export function resetTaskStarts(): void {
  for (const p of new Set(pending.values())) drop(p);
  pending.clear();
  announced.clear();
  navigator_ = null;
}

/** A free-text task's toast label: its first line, bounded. */
export function taskLabel(description: string): string {
  const first = description.split("\n").map((l) => l.trim()).find(Boolean) ?? "New task";
  return first.length > 80 ? `${first.slice(0, 79).trimEnd()}…` : first;
}
