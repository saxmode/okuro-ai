// <!-- AGENT_HEADER
// role: code
// purpose: The ONE listener for task starts (owner rule 2026-10-04). Every
//   orchestrator task — UI button, workflow run, MCP, onboarding consumer,
//   schedule — is announced once by the backend on /ws/activity; this raises
//   one toast with a link to the task, wherever the user is in okuro.
//   Mounted once, in the authenticated shell (shell/Frame.tsx). A start this
//   tab clicked already shows "Starting task…" (lib/task-start.ts); its
//   announcement re-labels THAT toast instead of adding a second one.
// index: TaskStartedWatcher
// AGENT_HEADER_END -->
import { useEffect, useState } from "react";
import { useNavigate } from "react-router";
import { toast } from "@/components/ui/toast";
import { subscribeActivity } from "@/lib/activity-socket";
import { createTaskStartedGate, isTaskStartedFrame, taskHref } from "@/lib/task-started";
import {
  isTaskStartEndFrame,
  setStartNavigator,
  settleStartEnd,
  settleStarted,
} from "@/lib/task-start";

/** Long enough to reach the link; a start is not an alarm. */
const TOAST_MS = 8_000;

/** When this document was navigated to — the "no backlog" line. Read once at
 *  module load: a remount of the shell is not a new page. */
const PAGE_LOADED_AT =
  typeof performance !== "undefined" && performance.timeOrigin
    ? performance.timeOrigin
    : Date.now();

export function TaskStartedWatcher({ pageLoadedAt = PAGE_LOADED_AT }: { pageLoadedAt?: number }) {
  const navigate = useNavigate();
  // One gate per mount; its dedupe also persists in sessionStorage, so a
  // resubscribe (navigate identity change, socket reconnect) never re-toasts.
  const [gate] = useState(() => createTaskStartedGate(pageLoadedAt));

  useEffect(() => {
    setStartNavigator((href) => navigate(href));
    return () => setStartNavigator(null);
  }, [navigate]);

  useEffect(
    () =>
      subscribeActivity({
        onMessage: (msg) => {
          if (isTaskStartEndFrame(msg)) {
            settleStartEnd(msg);
            return;
          }
          if (!isTaskStartedFrame(msg) || !gate.admit(msg)) return;
          const href = taskHref(msg.task_id);
          // Already looking at it (the dialog that started it navigated
          // here): the page is the announcement.
          const onTaskPage = window.location.pathname === href;
          // This tab's own click: its "Starting task…" toast becomes this one.
          if (settleStarted(msg, onTaskPage) || onTaskPage) return;
          toast.info(msg.title || msg.task_id, {
            id: `task-started-${msg.task_id}`,
            description: "Task started",
            duration: TOAST_MS,
            action: { label: "Open task", onClick: () => navigate(href) },
          });
        },
      }),
    [gate, navigate],
  );

  return null;
}
