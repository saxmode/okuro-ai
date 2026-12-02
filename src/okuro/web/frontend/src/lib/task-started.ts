/**
 * WHICH `task_started` FRAMES BECOME A TOAST (owner rule, 2026-10-04).
 *
 * "When an okuro orchestrator task is launched from anywhere in okuro, a toast
 * needs to be displayed with a link to the task." The backend announces every
 * start once, on /ws/activity (orchestrator/api/main.py `_task_started_frame`).
 * This gate decides, per browser tab, which announcements are news:
 *
 * - ONCE PER TASK PER TAB SESSION. The seen ids live in sessionStorage, so a
 *   socket reconnect, a remount or a reload of the same tab never toasts the
 *   same task twice. In-memory too, for when storage throws (private mode).
 * - NO BACKLOG. Only tasks created after this page loaded, or within
 *   `GRACE_MS` before it (the "Try" click that reloaded the page, a start
 *   that raced the first paint). The frame carries an AGE in seconds, not a
 *   timestamp, so this never compares the server's clock with the browser's.
 *   With no page open nothing is shown, and nothing queues for later.
 */

export const SEEN_KEY = "okuro:task-started-seen";
/** A start this long before the page loaded still counts as news. */
export const GRACE_MS = 30_000;
/** Bound on remembered ids; a tab session will not see more than this. */
export const SEEN_CAP = 200;

export interface TaskStartedFrame {
  type: "task_started";
  task_id: string;
  title: string;
  age_s: number;
  /** The click that asked for this task (lib/task-start.ts), when one did. */
  start_id?: string;
}

export function isTaskStartedFrame(msg: unknown): msg is TaskStartedFrame {
  const m = msg as Partial<TaskStartedFrame> | null;
  return (
    !!m &&
    m.type === "task_started" &&
    typeof m.task_id === "string" &&
    m.task_id.length > 0 &&
    typeof m.age_s === "number"
  );
}

function readSeen(): string[] {
  try {
    const raw = sessionStorage.getItem(SEEN_KEY);
    const ids: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(ids) ? ids.filter((x): x is string => typeof x === "string") : [];
  } catch {
    return [];
  }
}

function writeSeen(ids: string[]): void {
  try {
    sessionStorage.setItem(SEEN_KEY, JSON.stringify(ids.slice(-SEEN_CAP)));
  } catch {
    /* storage unavailable: the in-memory set still dedupes this page life */
  }
}

export interface TaskStartedGate {
  /** True exactly once for each fresh task id; records it as seen. */
  admit(frame: TaskStartedFrame, now?: number): boolean;
}

export function createTaskStartedGate(pageLoadedAt: number): TaskStartedGate {
  const memory = new Set<string>();
  return {
    admit(frame, now = Date.now()) {
      const createdAt = now - frame.age_s * 1000;
      if (createdAt < pageLoadedAt - GRACE_MS) return false;
      if (memory.has(frame.task_id)) return false;
      const seen = readSeen();
      if (seen.includes(frame.task_id)) {
        memory.add(frame.task_id);
        return false;
      }
      memory.add(frame.task_id);
      writeSeen([...seen, frame.task_id]);
      return true;
    },
  };
}

/** The task view a toast links to (shell address, see shell/routes.ts). */
export function taskHref(taskId: string): string {
  return `/work/tasks/${encodeURIComponent(taskId)}`;
}
