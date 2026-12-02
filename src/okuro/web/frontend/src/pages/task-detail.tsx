import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useState,
  useCallback,
  useRef,
} from "react";
import { useParams, useNavigate } from "react-router";
import { ChevronDown, ChevronUp, PanelRightClose, PanelRightOpen, Square, Trash2 } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { useTaskState, useTaskSnapshot, useActivity } from "@/hooks/use-tasks";
import { useTaskReview } from "@/hooks/use-review";
import { useWebSocket } from "@/hooks/use-websocket";
import { taskApi } from "@/lib/api";
import { registerSnapshotContext } from "@/lib/handover-context";
import { formatDuration, shortId } from "@/lib/format";
import { TONE_TEXT } from "@/lib/color-class";
import { deriveTaskView } from "@/lib/task-view";
import { mergeActivity } from "@/lib/activity-merge";
import type {
  LogEntry,
  ActivityEvent,
  TaskSnapshot,
} from "@/types/api";
import { Button } from "@/components/ui/button";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "@/components/ui/tabs";
import { PipelineView } from "@/components/task/pipeline-view";
import { PipelineStatusLine } from "@/components/task/pipeline-status-line";
import { ReplanToggle } from "@/components/task/replan-toggle";
import { MobileProcessView } from "@/components/task/mobile-process-view";
import { ProcessView } from "@/components/task/process/process-view";
import { QuestionDeck } from "@/components/task/question-deck";
import { partIsLive } from "@/lib/process";
import { Segmented } from "@/components/ui/segmented";
import { useIsMobile } from "@/hooks/use-is-mobile";
import { WaterfallTrace } from "@/components/task/waterfall-trace";
import { LogStream } from "@/components/task/log-stream";
import { ActivityFeed } from "@/components/task/activity-feed";
import { AgentPanel } from "@/components/task/agent-panel";
import { DeliberationPanel } from "@/components/task/deliberation-panel";
import { useCapabilityGap, useAllRoles } from "@/hooks/use-deliberation";
import { BlockerCard } from "@/components/task/BlockerCard";
import { FailureBanner, type SubtaskFailure } from "@/components/task/failure-banner";
import { CancelledBanner } from "@/components/task/cancelled-banner";
import { headerFacts, intelligenceLabel, partNamesOf } from "@/lib/projection";
import { EngineStalenessChip } from "@/components/task/engine-staleness-chip";
import { LivenessBanner } from "@/components/task/liveness-banner";
import { DecomposerActivityPanel } from "@/components/task/decomposer-activity-panel";
import { ContinueBar } from "@/components/task/continue-bar";
import { ArtifactsViewer } from "@/components/task/artifacts-viewer";
import { InlineThinker } from "@/components/task/inline-thinker";
import { PreviewButton } from "@/components/task/preview-button";
import { ProjectPathField } from "@/components/task/project-path-field";
import { FlowFeedbackCard } from "@/components/task/flow-feedback-card";
import { NeedsYouStrip } from "@/components/inbox/NeedsYouStrip";
import { toast } from "@/components/ui/toast";
import { signalThinking, signalIdle } from "@/hooks/use-orchestrator-state";
import { STEP, stepLabel } from "@/lib/nouns";
import { useDetailTitle } from "@/shell/components/PageTitle";
import { LEAF_SCOPES, usePublishViewContext } from "@/shell/chat/view-context";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";
import { leafSlugs, pathFor } from "@/shell/routes";
import { DOCK_SURFACE, DockSurfaceProvider, useDockSurfaceRoot } from "@/components/ui/dock-surface";

/** Resolved from the declared list, never a pinned index — the back arrow
 *  must keep pointing at the RUN LIST if a leaf is inserted above it. It is
 *  also deliberately the canonical leaf address rather than the bare `/work`
 *  the old back link used: a topic root is REPLACE-canonicalised, which is
 *  the non-animated switch path (memory 994c9109). */
const TASKS_LEAF = leafSlugs("work").indexOf("tasks");

/** sessionStorage key for the side panel's open/closed choice (per tab). */
const SIDE_PANEL_KEY = "okuro.task.sidePanel";

type PhonePanelTab = "detail" | "activity" | "documents";

type TaskView = "pipeline" | "process" | "trace";

// Per-subtask buffer cap. Group events by `subtask_id` (events without one
// land under "_global"), keep at most `perBucket` events per bucket, then
// return the merged list ordered by original arrival (input is already
// chronological). Pre-fix a single `.slice(-50)` over the flat array let
// 4 parallel agents flood the buffer; done agents' history disappeared
// once a sibling emitted 50+ events. Bucketing preserves each agent's
// tail while keeping memory bounded by N_subtasks × perBucket.
export function TaskDetailPage({
  snapshotOverride,
}: {
  /**
   * Test-only injection point. When supplied, the page renders a minimal
   * snapshot-driven surface (header + BlockerCard + PipelineView) without
   * mounting useTaskState / WebSocket / activity. Production callers do
   * not pass this — they go through the real snapshot hook below.
   *
   * Wired into the C10 correctness tests under
   * src/__tests__/correctness/c10-consumer-routing.test.tsx.
   */
  snapshotOverride?: TaskSnapshot;
} = {}) {
  // Test-mode short-circuit. Renders only the snapshot-driven surfaces
  // so the C10 tests can assert against header / blocker / pipeline
  // without standing up an HTTP mock for every secondary hook.
  //
  // THIS WRAPPER CALLS NO HOOKS, AND THAT IS THE WHOLE POINT. The branch
  // used to sit above ~50 hook calls in one body, so the hook ORDER of this
  // component depended on a prop — a real rules-of-hooks violation that
  // never fired only because each call site passes the prop consistently
  // (tests always, production never). Splitting the live page out means the
  // branch is hook-free and every hook below runs unconditionally.
  if (snapshotOverride) {
    return <TaskDetailSnapshotOnly snapshot={snapshotOverride} />;
  }
  return <TaskDetailLive />;
}

function TaskDetailLive() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  // Real-time logs and activity from WebSocket. Bursty backends would re-render
  // the whole detail tree per event — buffer events between rAF flushes so a
  // burst becomes one state update per frame.
  const [wsLogs, setWsLogs] = useState<LogEntry[]>([]);
  const [wsActivity, setWsActivity] = useState<ActivityEvent[]>([]);

  const wsLogsBufferRef = useRef<LogEntry[]>([]);
  const wsActivityBufferRef = useRef<ActivityEvent[]>([]);
  const flushHandleRef = useRef<number | null>(null);

  const scheduleFlush = useCallback(() => {
    if (flushHandleRef.current !== null) return;
    flushHandleRef.current = requestAnimationFrame(() => {
      flushHandleRef.current = null;
      if (wsLogsBufferRef.current.length > 0) {
        const buf = wsLogsBufferRef.current;
        wsLogsBufferRef.current = [];
        setWsLogs((prev) => [...prev, ...buf].slice(-200));
      }
      if (wsActivityBufferRef.current.length > 0) {
        const buf = wsActivityBufferRef.current;
        wsActivityBufferRef.current = [];
        // Phase 4 — keep the live WS tail as a flat, generously-bounded
        // buffer (memory cap only). The old per-subtask cap(50) silently
        // dropped the MIDDLE of any subtask that exceeded 50 events. Dedupe
        // + ordering + the explicit "N older hidden" bound now happen once,
        // at the mergeActivity funnel, so nothing is hidden without saying so.
        setWsActivity((prev) => [...prev, ...buf].slice(-3000));
      }
    });
  }, []);

  useEffect(() => {
    return () => {
      if (flushHandleRef.current !== null) {
        cancelAnimationFrame(flushHandleRef.current);
        flushHandleRef.current = null;
      }
    };
  }, []);

  const onLog = useCallback(
    (entry: LogEntry) => {
      wsLogsBufferRef.current.push(entry);
      scheduleFlush();
    },
    [scheduleFlush],
  );
  const onActivity = useCallback(
    (event: ActivityEvent) => {
      wsActivityBufferRef.current.push(event);
      scheduleFlush();
    },
    [scheduleFlush],
  );

  const { connected } = useWebSocket({ taskId: id, onLog, onActivity });

  // While WS is delivering state_change + agent_activity events live, the
  // background polling timers are pure churn — every refetch re-allocates
  // phases/artifacts identities and cascades memo invalidation through the
  // detail tree. Pause polling when connected; the WS handler still
  // invalidates these queries on relevant events, which triggers an
  // immediate refetch even while paused.
  const { data: state, isLoading } = useTaskState(id, { paused: connected });
  // C10 — useTaskSnapshot is now the primary surface for lifecycle /
  // blocker / phase color render. useTaskState stays mounted for the
  // legacy concerns (recent_logs, artifacts, mode, intelligence,
  // interventions, awaitingApproval) until those fields land on the
  // snapshot envelope. Snapshot push from the WS handler keeps both
  // caches in lock-step.
  const { data: snapshot } = useTaskSnapshot(id, { paused: connected });
  const { data: activityData } = useActivity(id, { paused: connected });
  // Durable review outcomes (single source of truth) — feeds the activity
  // feed's review rounds so verdict findings survive a lossy activity stream.
  const { data: reviewData } = useTaskReview(id);

  // L2 snapshot context — expose the loaded task state so a captured snapshot of
  // this page hands over the task's DATA (status, phases, artifacts, logs), not
  // just pixels, to whatever tool receives it. Unregisters on unmount / change.
  useEffect(() => {
    if (!state) return;
    return registerSnapshotContext(() => ({
      entity: { type: "task", id },
      data: state,
    }));
  }, [state, id]);

  // Merge polled + WS data — memoized so children with React.memo don't see
  // a new array reference on every parent render.
  const allLogs = useMemo(
    () => [...(state?.recent_logs ?? []), ...wsLogs],
    [state?.recent_logs, wsLogs],
  );
  // Phase 4 — dedupe (reconnect re-fetches the polled list that overlaps the
  // live WS tail), order by ts, and bound with an explicit hidden-older count.
  const mergedActivity = useMemo(
    () => mergeActivity(activityData?.events, wsActivity),
    [activityData?.events, wsActivity],
  );
  const allActivity = mergedActivity.events;
  const activityHiddenOlder = mergedActivity.hiddenOlder;

  // Selected subtask
  const [selectedId, setSelectedId] = useState<string | undefined>();
  const selectedSubtask = useMemo(
    () =>
      state?.phases.flatMap((p) => p.subtasks).find((s) => s.id === selectedId),
    [state?.phases, selectedId],
  );

  // THE CHAT'S VIEW (packet v2, owner ruling 3): which task, which subtask,
  // which phase — ids and titles only. A task has no name; its id is it.
  usePublishViewContext(LEAF_SCOPES.tasks, id ? {
    tasks: {
      task: { id },
      ...(selectedSubtask ? { subtask: { id: selectedSubtask.id, title: selectedSubtask.role } } : {}),
      ...(snapshot?.lifecycle.current_phase ? { phase: String(snapshot.lifecycle.current_phase) } : {}),
    },
    focus: { kind: "task", id, rel: "open" },
  } : null);


  // Failed subtasks carrying an error — drives the top-of-detail
  // FailureBanner. Deduped by error string so a halt that flips N
  // parallel subtasks to the same "task halted before subtask completed"
  // reason renders one row, not N copies.
  const failures = useMemo<SubtaskFailure[]>(() => {
    const seen = new Set<string>();
    const out: SubtaskFailure[] = [];
    for (const s of state?.phases.flatMap((p) => p.subtasks) ?? []) {
      if (s.status !== "failed") continue;
      const error = (s.error ?? "").trim();
      if (!error) continue;
      if (seen.has(error)) continue;
      seen.add(error);
      out.push({ id: s.id, role: s.role, error });
    }
    return out;
  }, [state?.phases]);

  // Filtered artifacts (drop stdout dumps). Memoized so ArtifactsViewer's
  // useMemo deps don't invalidate just because the parent re-rendered.
  const filteredArtifacts = useMemo(
    () => (state?.artifacts ?? []).filter((a) => !a.name.endsWith(".stdout.md")),
    [state?.artifacts],
  );

  // Stable inline-lambda replacement for ArtifactsViewer prop, declared
  // alongside its state owner.
  const clearSubtaskFilter = useCallback(() => setSelectedId(undefined), []);

  // Resizable panels
  const [leftWidth, setLeftWidth] = useState(55); // percentage (desktop only)
  const isMobile = useIsMobile();

  // Log minimize state — collapsed by default, expand on demand
  const [logCollapsed, setLogCollapsed] = useState(true);
  const toggleLogCollapsed = useCallback(() => setLogCollapsed((v) => !v), []);

  // THE MAIN VIEW IS THE PIPELINE (owner decision 90083d8f); the process
  // view is a secondary tab. "Show in process" on a deck card switches the
  // tab and hands the process view the anchor to land on.
  const [view, setView] = useState<TaskView>("pipeline");
  const [processJump, setProcessJump] = useState("");
  const showInProcess = useCallback((anchor: string) => {
    setView("process");
    setProcessJump(`${anchor}@${Date.now()}`);
  }, []);

  // KEEP THE ACTIVE NODE IN VIEW when the pipeline's box changes — the deck
  // docked below it opens, folds or grows with a new question, and the
  // scroll area shrinks from the bottom, which is exactly where the running
  // node sits. The active node: the first live part (partIsLive — job steps
  // included), else the first part that waits on the owner.
  const activeNodeId = useMemo(() => {
    const parts = (snapshot?.phases ?? []).flatMap((p) => p.subtasks ?? []);
    return (
      parts.find((s) => partIsLive(s))?.id ??
      parts.find((s) => s.status === "waiting_approval" || s.status === "waiting_job")?.id ??
      // A question parks the run before a step: its first part.
      (snapshot?.phases ?? []).find((p) => p.id === snapshot?.lifecycle.current_phase)?.subtasks?.[0]?.id ??
      ""
    );
  }, [snapshot?.phases, snapshot?.lifecycle.current_phase]);

  // Scroll the pipeline panel to the bottom on initial load so the user
  // lands on the most recent / current phase rather than the first one.
  // One-shot per task: gated by a ref so subsequent re-renders (live
  // status flips) don't yank the scroll position from under the user.
  const pipelineScrollRef = useRef<HTMLDivElement>(null);
  const didInitialScrollRef = useRef(false);
  useEffect(() => {
    if (didInitialScrollRef.current || view !== "pipeline") return;
    if (!state || !state.phases || state.phases.length === 0) return;
    const el = pipelineScrollRef.current;
    if (!el) return;
    // Defer one frame so the pipeline children have laid out and
    // scrollHeight reflects the real document height.
    const raf = requestAnimationFrame(() => {
      // The active node when there is one (a live part, a part waiting on
      // the owner, the step a question parks) — else the latest step.
      const active = activeNodeId
        ? el.querySelector(`[data-subtask-id="${CSS.escape(activeNodeId)}"]`)
        : null;
      if (active) active.scrollIntoView({ block: "center" });
      else el.scrollTop = el.scrollHeight;
      didInitialScrollRef.current = true;
    });
    return () => cancelAnimationFrame(raf);
  }, [state, view, activeNodeId]);

  // KEEP THE ACTIVE NODE IN VIEW when the pipeline's box changes (see the
  // activeNodeId note above the first-load landing).
  useEffect(() => {
    const el = pipelineScrollRef.current;
    if (!el || !activeNodeId || view !== "pipeline" || typeof ResizeObserver === "undefined") return;
    let last = el.clientHeight;
    const ro = new ResizeObserver(() => {
      if (el.clientHeight === last) return;
      last = el.clientHeight;
      el.querySelector(`[data-subtask-id="${CSS.escape(activeNodeId)}"]`)?.scrollIntoView({
        block: "nearest",
      });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, [activeNodeId, view]);

  // Reset the initial-scroll gate when navigating to a different task so
  // the new task also lands at the bottom on its first paint.
  useEffect(() => {
    didInitialScrollRef.current = false;
  }, [id]);


  // THE SIDE PANEL (details / activity / documents) folds away; open by
  // default (the pipeline is the main view again, decision 90083d8f) and
  // the owner's own open/close is remembered for this browser tab.
  const [panelPref, setPanelPref] = useState<string | null>(() => {
    try {
      return sessionStorage.getItem(SIDE_PANEL_KEY);
    } catch {
      return null;
    }
  });
  const panelOpen = panelPref ? panelPref === "open" : true;
  const setPanelOpen = useCallback((open: boolean) => {
    const v = open ? "open" : "closed";
    setPanelPref(v);
    try {
      sessionStorage.setItem(SIDE_PANEL_KEY, v);
    } catch {
      // Private window / blocked storage: the choice lasts this page only.
    }
  }, []);
  const [phonePanel, setPhonePanel] = useState<PhonePanelTab | null>(null);
  const selectPart = useCallback(
    (sid: string) => {
      setSelectedId(sid);
      if (isMobile) setPhonePanel("detail");
      else setPanelOpen(true);
    },
    [setPanelOpen, isMobile],
  );
  /* The prompt is body copy with a 2-line clamp. It was briefly deleted
     with the `<h2>` it used to be; the RANK was the defect, never the text,
     so the block returned as a plain paragraph and this state with it. */
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptHasOverflow, setPromptHasOverflow] = useState(false);
  const promptRef = useRef<HTMLParagraphElement>(null);

  // Actions
  const [confirming, setConfirming] = useState<"stop" | "delete" | null>(null);
  const [suggesting, setSuggesting] = useState(false);

  // Optimistic acknowledgment. Set synchronously on click, before any await,
  // so the acted surface reacts in the same frame — independent of the socket,
  // the backend, and the 8 s poll. The OkuroThinker widget already lit up
  // globally; what was missing was a reaction where the user is looking.
  const [pendingAction, setPendingAction] = useState<string | null>(null);

  // Every mutation goes through this helper so silent failures are
  // impossible — the user always sees either a success or an error toast.
  // Also lights up the OkuroThinker widget for the duration of the call
  // via the module-level signal, so every button click produces instant
  // UI feedback even before the backend responds.
  // Wrapped in useCallback so downstream handlers stay stable across
  // renders, which lets React.memo'd children skip reconciliation.
  const runMutation = useCallback(
    async <T,>(
      action: () => Promise<T>,
      { onSuccess, onError, invalidate = true, thinkerLabel }: {
        onSuccess?: (result: T) => void;
        onError?: (err: Error) => string | undefined;
        invalidate?: boolean;
        thinkerLabel?: string;
      } = {},
    ): Promise<T | undefined> => {
      if (thinkerLabel) {
        signalThinking(thinkerLabel);
        setPendingAction(thinkerLabel);
      }
      try {
        const result = await action();
        if (invalidate) {
          queryClient.invalidateQueries({ queryKey: ["taskState", id] });
          // taskSnapshot is the PRIMARY surface for lifecycle / blocker /
          // phase colour (see the useSnapshot consumer below), so omitting it
          // meant a mutation whose endpoint emits NO allowlisted event left
          // that surface stale until the 8 s poll. Measured example:
          // DELETE /interventions/{id} — state.delete_intervention (state.py)
          // writes no log line at all, so no state_change frame is ever
          // produced and the WS handler has nothing to react to.
          queryClient.invalidateQueries({ queryKey: ["taskSnapshot", id] });
        }
        onSuccess?.(result);
        return result;
      } catch (err) {
        const e = err instanceof Error ? err : new Error(String(err));
        const msg = onError?.(e) ?? e.message ?? "Action failed";
        toast.error(msg);
        return undefined;
      } finally {
        if (thinkerLabel) {
          signalIdle();
          setPendingAction(null);
        }
      }
    },
    [queryClient, id],
  );

  const handleStop = async () => {
    if (!id) return;
    if (!confirming) {
      setConfirming("stop");
      return;
    }
    await runMutation(() => taskApi.cancel(id), {
      thinkerLabel: "Cancelling task…",
      onSuccess: () => toast.success("Task cancelled"),
      onError: (e) => `Cancel failed: ${e.message}`,
    });
    setConfirming(null);
  };

  const handleDelete = async () => {
    if (!id) return;
    if (!confirming) {
      setConfirming("delete");
      return;
    }
    const ok = await runMutation(
      () => taskApi.delete(id, true),
      {
        thinkerLabel: "Deleting task…",
        invalidate: false,
        onSuccess: () => {
          toast.success("Task deleted");
          queryClient.invalidateQueries({ queryKey: ["tasks"] });
        },
        onError: (e) => `Delete failed: ${e.message}`,
      },
    );
    setConfirming(null);
    if (ok !== undefined) window.history.back();
  };

  const handleIntelligence = async () => {
    if (!id || !state) return;
    const next = state.intelligence === "max" ? "" : "max";
    await runMutation(() => taskApi.setIntelligence(id, next), {
      thinkerLabel: next === "max" ? "Switching to max…" : "Switching to default…",
      onError: (e) => `Intelligence toggle failed: ${e.message}`,
    });
  };

  const handleAutoReplan = async () => {
    if (!id) return;
    const next = !(snapshot?.auto_replan ?? true);
    await runMutation(() => taskApi.setAutoReplan(id, next), {
      thinkerLabel: next ? "Plan changes: apply on their own…" : "Plan changes: ask me first…",
      onError: (e) => `Plan-change setting failed: ${e.message}`,
    });
  };

  const handleModelOverride = useCallback(
    async (subtaskId: string, model: string) => {
      if (!id) return;
      await runMutation(
        () => taskApi.setSubtaskModel(id, subtaskId, model),
        {
          thinkerLabel: `Setting ${subtaskId} to ${model}…`,
          onError: (e) => `Model override failed: ${e.message}`,
        },
      );
    },
    [id, runMutation],
  );

  const handleDeleteIntervention = useCallback(
    async (interventionId: string) => {
      if (!id) return;
      await runMutation(
        () => taskApi.deleteIntervention(id, interventionId),
        {
          // This endpoint emits NO event (state.delete_intervention writes no
          // log line), so the optimistic ack and the taskSnapshot
          // invalidation in runMutation are the ONLY feedback the user gets
          // before the 8 s poll.
          thinkerLabel: "Deleting queued prompt…",
          onSuccess: () => toast.success("Queued prompt deleted"),
          onError: (e) => `Delete failed: ${e.message}`,
        },
      );
    },
    [id, runMutation],
  );

  const handleContinue = useCallback(
    async (description: string, files?: File[]) => {
      if (!id) return;
      await runMutation(
        () =>
          taskApi.continue(
            id,
            { description, auto_approve: true },
            files?.length ? { files } : undefined,
          ),
        {
          thinkerLabel: "Continuing task…",
          onSuccess: (res) =>
            toast.success(
              res?.status === "queued"
                ? "Queued — runs after the current step"
                : "Continuing task",
            ),
          onError: (e) => `Continue failed: ${e.message}`,
        },
      );
    },
    [id, runMutation],
  );

  const handleResume = useCallback(async () => {
    if (!id) return;
    await runMutation(() => taskApi.resume(id), {
      thinkerLabel: "Resuming task…",
      onSuccess: () => toast.success("Resuming"),
      onError: (e) => `Resume failed: ${e.message}`,
    });
  }, [id, runMutation]);

  const handleRetry = useCallback(async () => {
    if (!id) return;
    await runMutation(() => taskApi.retry(id), {
      thinkerLabel: "Retrying task…",
      onSuccess: () => toast.success("Retrying"),
      onError: (e) => `Retry failed: ${e.message}`,
    });
  }, [id, runMutation]);

  // P3.4 — routed through runMutation instead of hand-rolling its shape.
  // The hand-rolled version invalidated ["taskState"] ONLY, never
  // ["taskSnapshot"] — and taskSnapshot is the primary surface (lifecycle,
  // blocker, phase colour; see runMutation's own note). It also duplicated
  // the thinker signal, the toast-on-error and the finally/idle dance, which
  // is three chances to drift from every other mutation on this page.
  //
  // `suggesting` stays: it drives the button's own pending state, which
  // runMutation's shared pendingAction does not express per-button.
  const handleSuggest = useCallback(async () => {
    if (!id || suggesting) return;
    setSuggesting(true);
    try {
      await runMutation(() => taskApi.suggest(id), {
        thinkerLabel: "Generating 3 next steps…",
        onSuccess: (res) => {
          const count = res?.suggestions?.length ?? 0;
          if (count === 0) {
            toast.error("No suggestions generated — check orchestrator logs");
          } else {
            toast.success(`${count} next step${count === 1 ? "" : "s"} ready`);
          }
        },
        onError: (e) => `Suggestion failed: ${e.message}`,
      });
    } finally {
      setSuggesting(false);
    }
  }, [id, suggesting, runMutation]);

  // Detect whether the prompt overflows its 2-line clamp — only then show
  // the expand toggle. Re-measure on description change + window resize.
  useLayoutEffect(() => {
    const el = promptRef.current;
    if (!el || promptExpanded) return;
    const measure = () =>
      setPromptHasOverflow(el.scrollHeight > el.clientHeight + 1);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [state?.description, promptExpanded]);

  /* ===================================================================
     THE DETAIL TITLE — THE FIRST CONSUMER `useDetailTitle` HAS EVER HAD.
     ===================================================================
     C4-2 of the A-1 audit: the hook and `DetailTitle`'s whole branch in
     `PageTitle.tsx` were wired to nothing. This is the record view the
     sketch was drawn against, so it is the one that wires it.

     THE MAPPING, AND EVERY SLOT IS THE COMPONENT'S OWN DOCUMENTED SHAPE:
       title    the task's NAME — the short id the run list already prints
                beside every row. The DESCRIPTION is not here: it is body
                copy and stays on the page, readable and expandable, rather
                than ellipsed into a 72px band. Ruled 2026-09-17.
       status   the lifecycle pill, tone and label straight off the
                snapshot. C10: the backend names the tone, the FE renders.
       meta     `TitleBar.tsx` documents this slot as *"the quiet run of
                facts — STD · 1/1 · 100% · 18m 30s"*. That is this page's
                second header group, verbatim, minus the MAX/STD button,
                which is a CONTROL and therefore belongs in `actions`.
       actions  MAX/STD, the optimistic ack, stop, delete.
       onBack   the run list. REQUIRED by the component, which is why the
                page's own back link is gone rather than duplicated.

     IT IS ABOVE THE LOADING GUARD BECAUSE A HOOK MUST BE. `deriveTaskView`
     needs a live `state`, so the memo returns `null` until there is one and
     the hook publishes nothing — which is exactly what `DetailSlot | null`
     is for, and it also means a task that is still loading shows the
     shell's own derived "Tasks" rather than a half-built record header.

     THE DEPENDENCY LIST IS VALUES, NEVER HANDLERS. `handleStop`,
     `handleDelete` and `handleIntelligence` are re-created on every render;
     listing them would make this memo a new object every render, which
     `PageTitle.tsx` records as the failure that never settles. They close
     over `id`, `confirming` and `state.intelligence`, and all three ARE
     listed, so the closure is refreshed whenever it could behave
     differently. */
  // CO-PRESENCE: the run itself (`task:<id>`, on its prompt) and the controls
  // okuro can SHOW here (ui_point targets). Above the loading guard: hooks.
  const coTaskKey = `task:${id ?? ""}`;
  const { ref: coTaskRef } = useCopresenceTarget(coTaskKey);
  const { ref: coModeRef } = useCopresenceTarget("ui:task.mode", "Ask at every decision (MAX)");
  const { ref: coStopRef } = useCopresenceTarget("ui:task.stop", "Stop this run");
  const { ref: coDeleteRef } = useCopresenceTarget("ui:task.delete", "Delete this run");
  const { ref: coFollowUpRef } = useCopresenceTarget("ui:task.follow-up", "Follow up on this run");
  const detailSlot = useMemo(() => {
    if (!state) return null;
    const v = deriveTaskView(snapshot, state);
    // B6 feed first: the owner word ("Needs you") and its tone; the
    // lifecycle label only for older backends without the feed.
    const hf = headerFacts(snapshot?.projection);
    const label = hf
      ? hf.word
      : snapshot
        ? snapshot.lifecycle.label
        : state.status.toUpperCase();
    const tone = hf
      ? TONE_TEXT[hf.role]
      : snapshot
        ? TONE_TEXT[snapshot.lifecycle.color_class]
        : "text-tertiary";
    const feedProgress = hf?.progressText || undefined;
    return {
      /* THE NAME ALONE. The description is BODY COPY and lives on the page
         below (`.td-prompt`), because a title that is also the only copy of
         a paragraph is a paragraph nobody can read: the band clips at 72 and
         `.c-title-detail` ellipses at one line. A task has no name field, so
         its name is the short id the run list already prints beside every
         row. Ruled 2026-09-17. */
      // `title` CARRIES THE FULL ID, which `.c-title-detail`'s own comment
      // promises and the plate cannot show: the band ellipses at one line, so
      // the only complete spelling of `task-20260801-155020` is this tooltip.
      title: (
        <span className="font-mono" title={id ?? ""}>
          {shortId(id ?? "")}
        </span>
      ),
      status: (
        <span className={`text-2xs font-bold case-label tracking-wider ${tone}`}>
          {label}
        </span>
      ),
      meta: (
        <>
          {/* One progress figure (RQ7): the feed's "Step 2 of 4"; the old
              "step 2/4 · 66%" pair only without the feed. */}
          {feedProgress ?? (
            <>
              {STEP} {v.currentPhase}/{v.totalPhases} &middot; {v.progressPercent}%
            </>
          )}
          {v.totalDuration > 0 ? ` \u00b7 ${formatDuration(v.totalDuration)}` : ""}
          {/* B5 (P06) — the drawn workflow and the version this run is
              pinned to; why edits do not reach it unasked, on hover. */}
          {/* Phone (O-A = A): the Pipeline status block states it instead. */}
          {hf?.workflowText && (
            <span data-testid="task-workflow-version" className="hidden md:inline" title={hf.workflowWhy}>
              {` \u00b7 ${hf.workflowText}`}
            </span>
          )}
          {/* The owner's Try permission (P1 = A): in force for this run;
              what it covers, on hover. Feed words only. */}
          {/* Phone (O1 = B): the Pipeline status block states it instead. */}
          {hf?.permissionText && (
            <span data-testid="task-permission" className="hidden md:inline" title={hf.permissionWhy}>
              {` \u00b7 ${hf.permissionText}`}
            </span>
          )}
        </>
      ),
      actions: (
        <>
          <button
            ref={coModeRef}
            onClick={handleIntelligence}
            className={`rounded px-2 py-0.5 text-3xs font-bold ${
              v.intelligence === "max"
                ? "bg-accent text-inverse"
                : "text-disabled hover:text-fg-muted"
            }`}
            title={
              v.intelligence === "max"
                ? "The run stops at its decision questions and uses the strongest models. Click to ask only when needed."
                : "Only questions that need you are asked. Click to be asked at every decision, with the strongest models."
            }
          >
            {intelligenceLabel(v.intelligence)}
          </button>
          <ReplanToggle
            autoReplan={snapshot?.auto_replan ?? true}
            onToggle={handleAutoReplan}
            disabled={!!pendingAction}
          />
          {/* Optimistic ack — rendered from local state set on click, so it
              appears in the same frame whether the socket is up or down. */}
          {pendingAction && (
            <span className="animate-pulse self-center pr-1 text-2xs text-accent">
              {pendingAction}
            </span>
          )}
          {/* canStop, not isWorking: a task parked on a human is `isTerminal`
              (the ENGINE settled) and used to hide Stop, which is the one
              state where a person most wants to abandon the run. */}
          {v.canStop && (
            <Button
              ref={coStopRef}
              variant="outline"
              size="sm"
              onClick={handleStop}
              aria-label={confirming === "stop" ? "Confirm stop" : "Stop task"}
              disabled={!!pendingAction}
              className={confirming === "stop" ? "border-error text-error" : ""}
            >
              <Square className="mr-1 max-md:mr-0" />
              {confirming === "stop" ? "Confirm" : <span className="max-md:sr-only">Stop</span>}
            </Button>
          )}
          <Button
            ref={coDeleteRef}
            variant="outline"
            size="sm"
            onClick={handleDelete}
            aria-label={confirming === "delete" ? "Confirm delete" : "Delete task"}
            disabled={!!pendingAction}
            className={confirming === "delete" ? "border-error text-error" : ""}
          >
            {/* PHONE: the glyph alone until it is armed — a full-width
                "Delete" was the loudest control in the header, one tap from
                the confirm. The confirm itself always spells its word. */}
            <Trash2 className="mr-1 max-md:mr-0" />
            {confirming === "delete" ? "Confirm" : <span className="max-md:sr-only">Delete</span>}
          </Button>
        </>
      ),
      onBack: () => navigate(pathFor("work", TASKS_LEAF < 0 ? 0 : TASKS_LEAF)),
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state, snapshot, id, confirming, pendingAction, navigate, coModeRef, coStopRef, coDeleteRef]);
  useDetailTitle(detailSlot);

  // ONE selection for every list on the page (components/ui/dock-surface: two hooks on one surface fight)
  const dockRoot = useDockSurfaceRoot();
  if (isLoading || !state) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-tertiary">
        Loading task...
      </div>
    );
  }

  // C10 — header reads snapshot.lifecycle.{label,color_class} only.
  // snapshot may not have arrived yet on first paint; fall back to a
  // neutral neutral-tone placeholder so the header never blanks. No
  // re-derivation from state.status — that was the D8/D9 bug.
  const cfg = snapshot
    ? {
        label: snapshot.lifecycle.label,
        color: TONE_TEXT[snapshot.lifecycle.color_class],
      }
    : {
        label: state.status.toUpperCase(),
        color: "text-tertiary",
      };

  // Phase 2 — single source of truth. deriveTaskView reads every duplicated
  // fact off the snapshot (canonical surface), falling back to useTaskState
  // only for the pre-snapshot first paint, so the header / progress /
  // continue-bar / footer / pipeline can never disagree and a terminal state
  // flips atomically everywhere.
  // FOUR OF THESE LEFT WITH THE HEADER — `intelligence`, `currentPhase`,
  // `totalDuration` and `isWorking` are read by `detailSlot` above, off its
  // own `deriveTaskView` call against the same two inputs. `description`
  // stays here: the page prints it as body copy, the plate does not.
  const {
    lifecycleState,
    progressPercent,
    description,
    mode,
    totalPhases,
    isTerminal,
    isFailed,
  } = deriveTaskView(snapshot, state);
  // The bar shows finished steps of the counted ones (feed: replaced steps
  // never count, skipped ones count as covered) — the same figure the
  // status line words; the old percent only without the feed.
  const barPercent = headerFacts(snapshot?.projection)?.barPercent ?? progressPercent;
  // Feed names of the parts for the Activity panel (no ids, no role slugs).
  const feedPartNames = partNamesOf(snapshot?.projection);
  // The follow-up / retry / resume bar is reachable in every continuable
  // terminal state (done/failed/blocked/halted/waiting_user).
  const isDone = isTerminal;

  // Once the user resolves the discussion gate the orchestrator switches
  // from "panel + positions" to "decompose -> execute". The deliberation
  // panel should collapse the moment that happens, even though phases is
  // still 0 while decompose_task is running. recent_logs is the signal —
  // a `discussion_resolved` or `decompose_started` event means the
  // post-decompose layout (Pipeline + CollapsibleDeliberation + the
  // InlineThinker) should take over.
  const hasResolvedDiscussion =
    mode === "deliberate" &&
    !!state.recent_logs?.some(
      (e) =>
        e.type === "discussion_resolved" ||
        e.type === "decompose_started" ||
        e.type === "decompose_failed",
    );

  // Pre-decompose, the inline DeliberationPanel renders its own
  // DiscussionResolver (with a Proceed button). When it's on-screen, the
  // floating blocker toast for a `discussion_proceed` kind pins to the bottom
  // and overlaps that Proceed button — users reported the toast hiding the
  // real action so the panel "doesn't work". The toast adds nothing the
  // resolver doesn't already offer, so suppress it for that one kind here —
  // the same duplication the panel_confirmation→suppressProposal path avoids.
  const deliberationResolverVisible =
    mode === "deliberate" && totalPhases === 0 && !hasResolvedDiscussion;

  // THE PROCESS — the secondary tab (owner decision 90083d8f); "Show in
  // process" on a deck card lands it on the question's step.
  const processTab = (
    <ProcessView
      taskId={id!}
      snapshot={snapshot}
      artifacts={filteredArtifacts}
      selectedPart={selectedId}
      onSelectPart={selectPart}
      jumpTo={processJump}
    />
  );

  // PHONE: the side panel is a section UNDER the process, folded by default.
  // A sheet over the process is what the owner ruled out (db6aae01), and a
  // second scroller traps the thumb (phone.css, C4) — so it flows.
  const phoneSidePanel = (
    <section className="mt-4 border-t border-border pt-3" data-testid="phone-side-panel">
      <Segmented<PhonePanelTab | null>
        ariaLabel="Details, activity and documents"
        value={phonePanel}
        onChange={(v) => setPhonePanel(v === phonePanel ? null : v)}
        options={[
          { label: "Detail", value: "detail" },
          { label: "Activity", value: "activity" },
          { label: "Documents", value: "documents", count: filteredArtifacts.length },
        ]}
      />
      {phonePanel === "detail" && <AgentPanel subtask={selectedSubtask} taskId={id} />}
      {phonePanel === "activity" && (
        <ActivityFeed
          events={allActivity}
          selectedSubtaskId={selectedId}
          hiddenOlder={activityHiddenOlder}
          reviewVerdicts={reviewData?.verdicts}
          partNames={feedPartNames}
        />
      )}
      {phonePanel === "documents" && (
        <ArtifactsViewer
          taskId={id!}
          artifacts={filteredArtifacts}
          selectedSubtaskId={selectedId}
          onClearSubtaskFilter={clearSubtaskFilter}
          project={state?.project}
        />
      )}
    </section>
  );

  return (
    /* THE PAGE CARRIES NO GUTTER OF ITS OWN — the shell's content container
       owns the padding ring (55.2px under the kit `standard`), and this page
       used to add `px-10` (45.8px at the 8px root) inside it. Measured: the
       h1 sat at x 513 against a pane origin of 467.19, so its content started
       101px from the frame edge while every other leaf started at 55.2.
       `task-detail.tsx` is the THIRD shape the `.page-shell` neutraliser
       cannot reach — it never wore the class, and its padding is two levels
       deep, on a child of this div, so no ancestor selector can neutralise
       it. That is why the fix is here rather than in the shell. The inset
       separators went full-bleed with it: a hairline indented to a gutter
       that no longer exists is just a short line. */
    /* AND THE HEIGHT IS COMPUTED HERE, FOR THE SAME REASON — 2026-09-19.
       `h-full` was `height:100%` against a parent with no height of its own,
       so it resolved to `auto` and this column grew to its content: 6699px
       measured in a 1000px window. The `min-h-0` chain below was already
       correct, so the inner region never had a chance — it inherited the
       same unbounded height and `overflow-y-auto` had nothing to overflow.
       The page rendered as one long document with a header that scrolled
       away, which is not what any line of it was written for.

       THE PANE HAS NO HEIGHT AND THAT IS THE CONTRACT, NOT A DEFECT. R2
       moved the scroller out to `.content` (shell.css, THE PAGE BOX) so a
       long document reaches the frame's scrollable overflow instead of
       being clipped; `.c-inner` and `.c-panes` carry `flex:1 0 auto` on
       purpose. Measured across five leaves, NO page in this shell gets a
       bounded box — notes 1676, redline 864, prism 1980 — so the pattern
       this page needs does not exist to inherit.

       THE VIEWPORT IS THE ONLY HONEST SOURCE, and the term subtracted from
       it is the shell's OWN token, not a number copied here. `--sh-plate-h`
       is what `.content` already spends as `padding-top` — computed 136px,
       the 64px menu row plus the 72px band — so the two can never drift.
       That is the whole reason this is a token and not a literal: the same
       seam split once already, when an install's port lived in the unit
       file and was re-derived somewhere else.

       Scoped to THIS page deliberately. Giving every pane a height is the
       larger fix and it touches the code R2 argued for, across 31 leaves;
       that is a separate decision with its own measurement. */
    /* ON A PHONE IT FLOWS. `.sh-bounded` is this height on the desktop plane
       and `auto` in the phone frame (phone.css), where `.ph-main` is the one
       scroller: bounded here, the pipeline scrolled in a 346px box inside a
       page that itself scrolled 120px (measured 2026-09-27, C4). */
    // fills the frame to the window's bottom: the pipeline scrolls under the
    // corner actions and ends above them (globals.css, data-fills-frame)
    // the Dock surface of every item on the page — parts, prompts, documents, questions (components/ui/dock-surface)
    <DockSurfaceProvider value={dockRoot.value}>
    <div ref={dockRoot.ref} className="sh-bounded relative flex flex-col" data-fills-frame="" {...DOCK_SURFACE}>
      {/* THE HEADER IS ON THE PLATE NOW, NOT UNDER IT.

          The owner, 2026-09-17: *"Section titles need to be on top. so as the
          detail titles"*, and for this leaf specifically *"detail title: task
          name with description"*. What stood here was a full header row — back
          link, id, state pill, the MAX/STD toggle, phase / percent / duration,
          stop and delete — plus the prompt as a second heading, all of it
          inside `.c-panes` and therefore UNDER the blurred plate.

          It is published through `useDetailTitle` above. WHAT IS LEFT HERE is
          the progress bar alone: it is a picture of the run rather than a
          header control, and the band clips at 72px (C5-5), so a 4px bar on
          the plate would be the first thing the clip took. */}
      <div className="shrink-0 py-3">
        {/* Progress bar */}
        <div className="mt-2 h-1 rounded-full bg-border">
          <div
            className={`h-full rounded-full transition-[width] duration-500 ${
              isFailed ? "bg-error" : "bg-accent"
            }`}
            style={{ width: `${barPercent}%` }}
          />
        </div>

        {/* THE PROMPT, AS BODY COPY. Ruled 2026-09-17: the full description
            has to stay READABLE on the page — a native tooltip is not a
            reading surface, and the plate ellipses at one line inside a band
            that clips at 72. So the text is here and the plate carries the
            task's NAME, which is why this is not a duplicate of the title.

            R1 gives `h1` to the shell and this block used to be an `<h2>` —
            a second heading in every state of the page. The RANK was the
            defect, never the text: it is a paragraph now, at the same size
            it always rendered, with the same 2-line clamp and the same
            expander. */}
        <div ref={coTaskRef} className="mt-3 flex items-start gap-2">
          <p
            ref={promptRef}
            className={`prose-width flex-1 text-xl font-semibold tracking-tight text-fg ${
              promptExpanded ? "whitespace-pre-wrap" : "line-clamp-2"
            }`}
          >
            {description}
          </p>
          <CoMark entity={coTaskKey} />
          {(promptHasOverflow || promptExpanded) && (
            <button
              type="button"
              onClick={() => setPromptExpanded((v) => !v)}
              className="mt-1 shrink-0 rounded p-1 text-tertiary hover:text-fg-muted"
              aria-expanded={promptExpanded}
              aria-label={promptExpanded ? "Collapse prompt" : "Expand prompt"}
            >
              {promptExpanded ? (
                <ChevronUp className="h-4 w-4" />
              ) : (
                <ChevronDown className="h-4 w-4" />
              )}
            </button>
          )}
        </div>
      </div>
      {/* Separator: inset to match the page gutter so the hairline starts at
          the same x as the title, not at the raw container edge. */}
      <div className="h-px shrink-0 bg-border" aria-hidden="true" />

      {/* Failure banner — pinned to the top for terminal failed/halted
          tasks. Surfaces the reason (per-subtask error or the
          interrupted-engine explanation) where the user looks first;
          recovery actions stay in the ContinueBar below. */}
      <FailureBanner
        lifecycleState={snapshot?.lifecycle.state ?? state.status}
        label={cfg.label}
        failures={failures}
        haltReason={snapshot?.lifecycle.halt_reason}
        onRetry={handleRetry}
      />

      {/* F3 — a cancelled task is closed: no Retry/Resume/Continue, only a
          fresh start when it came from an onboarding request. */}
      {lifecycleState === "cancelled" && (
        <CancelledBanner
          startAgain={snapshot?.start_again}
          onStarted={(res) =>
            toast.success(
              res.reused ? "A run for this model is already open" : "Started again — queued",
            )
          }
        />
      )}

      {/* Liveness banner — engine wedged/recovering while the task still
          reads "running". Pinned above the work surface so a stalled or
          respawning engine never looks like a working one. */}
      <LivenessBanner engineState={snapshot?.engine_state} />

      {/* Role-creation banner — always-on global signal that Phase 0
          (role-researcher → role-designer) is running. Stays visible on
          every tab so the user can't mistake role-research activity for
          task work. Self-hides outside Phase 0. */}
      {id && <RoleCreationBanner taskId={id} />}

      {/* Two-column layout */}
      <div className="flex flex-1 min-h-0">
        {/* Left column (full-width single column on mobile) */}
        <div
          className="flex w-full flex-col border-border md:border-r"
          style={isMobile || !panelOpen ? undefined : { width: `${leftWidth}%` }}
        >
          {/* THE PIPELINE KEEPS ROOM (measured 2026-11-06, 1280x720 with the
              chat panel open: a 172 px column, the proposed next steps
              stacked to 330 px and the pipeline's scroller got 0 px — no step
              was on screen for the user, or for okuro to read). It keeps 45 %
              of the column; the blocks under it scroll in the rest. */}
          <div className="relative flex flex-1 min-h-[45%] flex-col">
          <div
            ref={pipelineScrollRef}
            className="sh-bounded-scroll flex-1 overflow-y-auto [scrollbar-gutter:stable]"
          >
            {/* Decomposer activity surface — replaces the silent
                "Decomposing council into execution phases…" period
                with a live stream of decomposer events. Self-hides
                outside of generating/planning state. */}
            {id && <DecomposerActivityPanel taskId={id} />}
            {deliberationResolverVisible ? (
              // Pre-decompose: only deliberation panel exists. Pipeline has nothing to render.
              // The deck owns the panel_confirmation picker — the in-flow
              // proposal is suppressed so the two never render the same panel.
              <DeliberationPanel
                taskId={id!}
                suppressProposal={
                  snapshot?.blocker?.kind === "panel_confirmation" &&
                  snapshot?.lifecycle?.state === "waiting_user"
                }
              />
            ) : isMobile ? (
              // PHONE: the pipeline (accordion + drill-in) is the main view
              // again; the process view one tap away.
              <>
                <div className="py-2">
                  <Segmented<TaskView>
                    ariaLabel="Task view"
                    value={view}
                    onChange={setView}
                    options={[
                      { label: "Pipeline", value: "pipeline" },
                      { label: "Process", value: "process" },
                    ]}
                  />
                </div>
                {view === "process" ? (
                  <>
                    {processTab}
                    {phoneSidePanel}
                  </>
                ) : (
                  <MobileProcessView
                    snapshot={snapshot}
                    activity={allActivity}
                    taskId={id!}
                    artifacts={filteredArtifacts}
                  />
                )}
              </>
            ) : (
              <Tabs value={view} onValueChange={(v) => setView(v as TaskView)}>
                <div className="relative">
                  <TabsList className="data-[orientation=horizontal]:border-b-0">
                    <TabsTrigger value="pipeline">Pipeline</TabsTrigger>
                    <TabsTrigger value="process">Process</TabsTrigger>
                    <TabsTrigger value="trace">Trace</TabsTrigger>
                  </TabsList>
                  <div
                    className="pointer-events-none absolute inset-x-10 bottom-0 h-px bg-border"
                    aria-hidden="true"
                  />
                </div>
                <TabsContent value="pipeline" className="mt-0">
                  <PipelineStatusLine projection={snapshot?.projection} />
                  {mode === "deliberate" && <CollapsibleDeliberation taskId={id!} />}
                  {(mode === "deliberate" || lifecycleState === "planning" || totalPhases === 0) && id && (
                    <InlineThinker taskId={id} slot="top" terminal={isTerminal} />
                  )}
                  <PipelineView
                    snapshot={snapshot}
                    interventions={state.interventions}
                    selectedSubtask={selectedId}
                    onSelectSubtask={selectPart}
                    onModelOverride={handleModelOverride}
                    onDeleteIntervention={handleDeleteIntervention}
                  />
                  {mode !== "deliberate" && totalPhases > 0 && lifecycleState !== "planning" && id && (
                    <InlineThinker taskId={id} slot="bottom" terminal={isTerminal} />
                  )}
                </TabsContent>
                <TabsContent value="process" className="mt-0">
                  {processTab}
                </TabsContent>
                <TabsContent value="trace" className="mt-0">
                  <WaterfallTrace
                    phases={state.phases}
                    selectedSubtask={selectedId}
                    onSelectSubtask={selectPart}
                  />
                </TabsContent>
              </Tabs>
            )}
          </div>
          </div>

          {/* THE QUESTION DECK (decisions 90083d8f + the E2E fix of
              task-20261004-185550) — DOCKED AT THE BOTTOM. Desktop: the last
              block of this column, so the pipeline's scroll area ends above it
              and nothing is drawn over the pipeline. Phone: a bottom sheet
              above the shell's foot, with a spacer so the last nodes scroll
              clear. Hidden on the process tab, which answers inline. */}
          {view !== "process" && id && (
            <QuestionDeck
              taskId={id}
              snapshot={snapshot}
              onShowInProcess={showInProcess}
              hideKinds={deliberationResolverVisible ? ["discussion_proceed"] : undefined}
              phone={isMobile}
            />
          )}

          {/* Continue bar (when done/failed/blocked) — above the log. Not
              while the run waits on a question: the deck carries every
              action then, and the bar's room goes to the pipeline. */}
          {isDone && !snapshot?.blocker && (
            <div className="min-h-0 overflow-y-auto" data-testid="task-done-blocks">
              <div className="h-px shrink-0 bg-border" aria-hidden="true" />
              {/* F3 — every action here is refused on a cancelled task. */}
              {lifecycleState !== "cancelled" && <div ref={coFollowUpRef}><ContinueBar
                taskId={id}
                foldSuggestions={(snapshot?.projection?.questions ?? []).some(
                  (q) => q.kind === "owner_question" && q.status === "open",
                )}
                taskStatus={state.status}
                suggestions={state.continuation_suggestions ?? []}
                onContinue={handleContinue}
                onResume={handleResume}
                onRetry={handleRetry}
                onSuggest={handleSuggest}
                suggesting={suggesting}
              /></div>}
              {/* F3 — post-flow rating + forward note (learning loop) */}
              {id && (
                <div>
                  {/* Keyed: this route only swaps its :id param, so React
                      reuses the element instead of remounting. Without the key
                      the card carries one task's draft rating onto the next. */}
                  <FlowFeedbackCard key={id} taskId={id} />
                </div>
              )}
            </div>
          )}

          {/* Log stream — minimized by default, below proposed next steps */}
          <div className="h-px shrink-0 bg-border" aria-hidden="true" />
          {/* P4.6 — engine vs API code version is operator information
              (table 34fa088f row 21): it lives with the log, folded by
              default, not as a banner over the Pipeline. */}
          {!logCollapsed && <EngineStalenessChip staleness={snapshot?.engine_staleness} />}
          <div className={`${logCollapsed ? "" : "h-[200px]"} shrink-0`}>
            <LogStream
              logs={allLogs}
              wsConnected={connected}
              collapsed={logCollapsed}
              onToggleCollapsed={toggleLogCollapsed}
            />
          </div>
        </div>

        {/* Side panel — desktop only (the phone shows the same content as a
            section under the process). Collapsible: closed, it is one slim
            rail with the way back in; open, the old resizable column. */}
        {!isMobile && !panelOpen && (
          <button
            type="button"
            onClick={() => setPanelOpen(true)}
            aria-label="Show details, activity and documents"
            aria-expanded={false}
            className="flex w-9 shrink-0 flex-col items-center gap-3 border-l border-border pt-3 text-tertiary transition-colors hover:bg-surface-subtle hover:text-fg"
            data-testid="side-panel-open"
          >
            <PanelRightOpen className="h-4 w-4" aria-hidden />
            <span className="text-3xs case-label tracking-wider [writing-mode:vertical-rl]">
              Details · Activity · Documents
            </span>
          </button>
        )}
        {!isMobile && panelOpen && (
          <>
        <ResizeHandle onResize={setLeftWidth} />

        {/* Right column — resizable vertical stack */}
        <RightColumn
          onClose={() => setPanelOpen(false)}
          hasArtifacts={state.artifacts.length > 0}
          agent={<AgentPanel subtask={selectedSubtask} taskId={id} />}
          activity={
            <ActivityFeed
              events={allActivity}
              selectedSubtaskId={selectedId}
              hiddenOlder={activityHiddenOlder}
              reviewVerdicts={reviewData?.verdicts}
              partNames={feedPartNames}
            />
          }
          artifacts={
            <ArtifactsViewer
              taskId={id!}
              artifacts={filteredArtifacts}
              selectedSubtaskId={selectedId}
              onClearSubtaskFilter={clearSubtaskFilter}
              project={state?.project}
            />
          }
          footer={
            isDone && id ? (
              <div className="flex w-full flex-col gap-3">
                <div className="flex w-full flex-col gap-1">
                  <ProjectPathField taskId={id} value={state.project_path ?? ""} />
                  <PreviewButton taskId={id} onFixWithAgent={handleContinue} />
                </div>
                {state.project ? (
                  <NeedsYouStrip
                    project={state.project}
                    title="Related to this work"
                    viewAllTo={`/start/inbox?project=${state.project}`}
                  />
                ) : null}
              </div>
            ) : null
          }
        />
          </>
        )}
      </div>
    </div>
    </DockSurfaceProvider>
  );
}

function CollapsibleDeliberation({ taskId }: { taskId: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="mb-2 mt-3">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between rounded border border-border bg-surface-elevated px-3 py-2 text-left transition-colors hover:bg-surface"
      >
        <span className="text-2xs font-medium case-label tracking-wider text-tertiary">
          Deliberation
        </span>
        <span className="flex items-center gap-2 text-3xs text-tertiary">
          <span>{open ? "hide" : "show"} council</span>
          {open ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
        </span>
      </button>
      {open && (
        <div className="mt-2 rounded border border-border p-2">
          <DeliberationPanel taskId={taskId} settled />
        </div>
      )}
    </div>
  );
}

function ResizeHandle({
  onResize,
}: {
  onResize: (pct: number) => void;
}) {
  const dragging = useRef(false);

  const handlePointerDown = (e: React.PointerEvent) => {
    e.preventDefault();
    dragging.current = true;
    const parent = (e.target as HTMLElement).parentElement;
    if (!parent) return;

    const parentWidth = parent.offsetWidth;

    const onMove = (ev: PointerEvent) => {
      if (!dragging.current) return;
      const rect = parent.getBoundingClientRect();
      const pct = ((ev.clientX - rect.left) / parentWidth) * 100;
      onResize(Math.max(30, Math.min(70, pct)));
    };

    const onUp = () => {
      dragging.current = false;
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };

    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
  };

  return (
    <div
      onPointerDown={handlePointerDown}
      className="w-1 shrink-0 cursor-col-resize transition-colors hover:bg-border-hover"
    />
  );
}

/**
 * Vertical resize handle. Uses pointer capture + ref-tracked container height
 * so drag deltas stream reliably regardless of which element the pointer hovers
 * during drag.
 */
function VerticalResizeHandle({
  onResize,
}: {
  onResize: (deltaPct: number) => void;
}) {
  const stateRef = useRef({
    dragging: false,
    lastY: 0,
    parentHeight: 0,
    pointerId: -1,
    el: null as HTMLDivElement | null,
  });

  const onPointerDown = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      const el = e.currentTarget;
      const parent = el.parentElement;
      if (!parent) return;
      stateRef.current = {
        dragging: true,
        lastY: e.clientY,
        parentHeight: parent.offsetHeight,
        pointerId: e.pointerId,
        el,
      };
      el.setPointerCapture(e.pointerId);
      e.preventDefault();
    },
    [],
  );

  const onPointerMove = useCallback(
    (e: React.PointerEvent<HTMLDivElement>) => {
      const s = stateRef.current;
      if (!s.dragging || s.parentHeight <= 0) return;
      const dy = e.clientY - s.lastY;
      s.lastY = e.clientY;
      onResize((dy / s.parentHeight) * 100);
    },
    [onResize],
  );

  const onPointerUp = useCallback((e: React.PointerEvent<HTMLDivElement>) => {
    const s = stateRef.current;
    if (!s.dragging) return;
    s.dragging = false;
    if (s.el && s.el.hasPointerCapture(e.pointerId)) {
      s.el.releasePointerCapture(e.pointerId);
    }
  }, []);

  return (
    <div
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerUp}
      role="separator"
      aria-orientation="horizontal"
      // 8 px hit-zone, 1 px visible hairline default → grows to 3 px +
      // accent on hover. Mirrors the vertical Sidebar ResizeHandle's
      // subtle → accent transition so every resizable separator in the
      // app reads the same way. Layout-stable: the outer h-2 never
      // changes so adjacent panels don't jiggle when the cursor enters.
      className="group relative flex h-2 shrink-0 items-center cursor-row-resize"
    >
      <span
        aria-hidden="true"
        className="pointer-events-none block w-full bg-border transition-all duration-150 h-px group-hover:h-[3px] group-hover:bg-accent/70"
      />
      {/* Extended invisible hit zone so users can grab the handle without
          landing exactly on the 1 px line. */}
      <span aria-hidden="true" className="absolute inset-x-0 -top-1 -bottom-1" />
    </div>
  );
}

const clamp = (v: number, lo: number, hi: number) =>
  Math.max(lo, Math.min(hi, v));

function RightColumn({
  onClose,
  hasArtifacts,
  agent,
  activity,
  artifacts,
  footer,
}: {
  onClose: () => void;
  hasArtifacts: boolean;
  agent: React.ReactNode;
  activity: React.ReactNode;
  artifacts: React.ReactNode;
  footer?: React.ReactNode;
}) {
  const [agentPct, setAgentPct] = useState(28);
  const [artifactsPct, setArtifactsPct] = useState(22);

  // Refs mirror state so drag handlers see live values across cross-constraints
  // without recreating listeners.
  const agentPctRef = useRef(agentPct);
  const artifactsPctRef = useRef(artifactsPct);
  const hasArtifactsRef = useRef(hasArtifacts);
  useEffect(() => {
    agentPctRef.current = agentPct;
  }, [agentPct]);
  useEffect(() => {
    artifactsPctRef.current = artifactsPct;
  }, [artifactsPct]);
  useEffect(() => {
    hasArtifactsRef.current = hasArtifacts;
  }, [hasArtifacts]);

  const effArtifacts = hasArtifacts ? artifactsPct : 0;
  const activityPct = Math.max(10, 100 - agentPct - effArtifacts);

  const handleAgentDrag = useCallback((delta: number) => {
    setAgentPct((prev) => {
      const effArt = hasArtifactsRef.current ? artifactsPctRef.current : 0;
      return clamp(prev + delta, 10, 100 - effArt - 15);
    });
  }, []);

  const handleArtifactsDrag = useCallback((delta: number) => {
    setArtifactsPct((prev) =>
      clamp(prev - delta, 10, 100 - agentPctRef.current - 15),
    );
  }, []);

  return (
    <div className="flex flex-1 flex-col min-w-0" data-testid="side-panel">
      <div className="flex shrink-0 items-center justify-between border-b border-border px-3 py-1.5">
        <span className="text-3xs case-label tracking-wider text-tertiary">
          Details · Activity · Documents
        </span>
        <button
          type="button"
          onClick={onClose}
          aria-label="Hide the side panel"
          aria-expanded
          className="rounded p-1 text-tertiary hover:bg-surface-subtle hover:text-fg"
        >
          <PanelRightClose className="h-4 w-4" />
        </button>
      </div>
      <div className="flex flex-1 flex-col min-h-0">
        <div
          className="overflow-y-auto [scrollbar-gutter:stable]"
          style={{ height: `${agentPct}%` }}
        >
          {agent}
        </div>
        <VerticalResizeHandle onResize={handleAgentDrag} />
        <div
          className="min-h-0 overflow-hidden"
          style={{ height: `${activityPct}%` }}
        >
          {activity}
        </div>
        {hasArtifacts && (
          <>
            <VerticalResizeHandle onResize={handleArtifactsDrag} />
            <div
              className="overflow-hidden"
              style={{ height: `${artifactsPct}%` }}
            >
              {artifacts}
            </div>
          </>
        )}
      </div>
      {footer && (
        <div
          className="shrink-0 border-t border-border bg-surface p-3"
          // the column's bottom bar clears the corner actions now that the
          // leaf fills the frame (shell.css `--sh-canvas-foot`)
          style={{ paddingBottom: "calc(var(--spacing) * 3 + var(--sh-canvas-foot, 0px))" }}
        >
          {footer}
        </div>
      )}
    </div>
  );
}

/**
 * Minimal test-only render of the snapshot-driven surfaces. Drives the
 * C10 correctness suite without standing up the full activity / log /
 * deliberation tree. Real callers go through TaskDetailPage's normal
 * code path; this branch never mounts in production.
 */
function TaskDetailSnapshotOnly({ snapshot }: { snapshot: TaskSnapshot }) {
  const cfg = {
    label: snapshot.lifecycle.label,
    color: TONE_TEXT[snapshot.lifecycle.color_class],
  };
  return (
    <div className="flex h-full flex-col">
      <div className="shrink-0 py-3">
        <div className="flex items-center gap-3">
          <span
            className={`text-2xs font-bold case-label tracking-wider ${cfg.color}`}
          >
            {cfg.label}
          </span>
        </div>
      </div>
      <div className="pt-3">
        <BlockerCard
          blocker={snapshot.blocker}
          taskId={snapshot.task_id}
        />
      </div>
      <div className="pt-3">
        <PipelineView snapshot={snapshot} />
      </div>
    </div>
  );
}

/**
 * RoleCreationBanner — always-visible signal that Phase 0 (role-researcher
 * → role-designer) is running. Mounts on the task header strip; self-hides
 * outside Phase 0. Prevents the user from mistaking role-research tool_use
 * rows for task-completion work.
 */
function RoleCreationBanner({ taskId }: { taskId: string }) {
  const { data: gap } = useCapabilityGap(taskId);
  const { data: roles } = useAllRoles();
  if (!gap) return null;
  const unpromotedDrafts = (roles ?? []).filter((r) => r.maturity === "draft").length;
  const active =
    gap.status === "accepted" ||
    (gap.status === "phase0_complete" && unpromotedDrafts > 0);
  if (!active) return null;

  const runningStep = gap.phase0.find((s) => s.id.includes("missing_role"));
  const label =
    gap.status === "accepted"
      ? `Creating new roles · ${runningStep?.role ?? "role-researcher"} running`
      : `New roles drafted (${unpromotedDrafts}) — promote to proceed`;

  return (
    <div
      className="flex items-center gap-3 border-b-2 border-warning/50 bg-warning-subtle/40 py-2"
      data-testid="role-creation-banner"
    >
      <span
        className="inline-block h-2.5 w-2.5 animate-pulse rounded-full bg-warning"
        aria-hidden="true"
      />
      <span className="text-2xs font-semibold case-label tracking-wider text-warning">
        {stepLabel(0)} — role creation in progress
      </span>
      <span className="text-xs text-fg">{label}</span>
      <span className="ml-auto text-3xs text-tertiary">
        panel proposer will rerun once {stepLabel(0)} finishes
      </span>
    </div>
  );
}

export default TaskDetailPage;
