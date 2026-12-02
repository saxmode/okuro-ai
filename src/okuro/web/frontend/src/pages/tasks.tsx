import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";
import { CircleStop, Pause, Pencil, Play, Plus, Trash2, X, Search } from "lucide-react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useTasks, useRecurringDefs } from "@/hooks/use-tasks";
import { taskApi, recurringApi } from "@/lib/api";
import { formatDuration, formatAge, humanizeCron } from "@/lib/format";
import { TONE_TEXT } from "@/lib/color-class";
import type { TaskSummary, RecurringDef } from "@/types/api";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Badge } from "@/components/ui/badge";
import { StackedRow } from "@/components/ui/row";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { ScheduleEditor } from "@/components/schedule/schedule-editor";
import { CreateDialog } from "@/components/task/create-dialog";
import { Segmented } from "@/components/ui/segmented";
import { BandFilter } from "@/components/ui/band-filter";
import { sectionSlugs } from "@/shell/views/sections";
import { useSectionTitle } from "@/shell/components/PageTitle";
import { SectionSwitch } from "@/shell/components/SectionSwitch";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { CoMark } from "@/shell/components/CoMark";
import { RowGroups } from "@/components/ui/row-groups";
import { Dock, dockRow, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { DOCK_SURFACE, InSurface, useListSelection } from "@/components/ui/dock-surface";

const FILTERS: { label: string; value: string | undefined }[] = [
  { label: "ALL", value: undefined },
  { label: "ACTIVE", value: "active" },
  { label: "DONE", value: "done" },
  { label: "FAILED", value: "failed" },
  { label: "BLOCKED", value: "blocked" },
];

/** A status in the viewer's words: `Failed`, not `FAILED`. */
function statusLabel(value: string | undefined): string {
  const label = FILTERS.find((f) => f.value === value)?.label ?? String(value);
  return label.charAt(0) + label.slice(1).toLowerCase();
}

/** Resolved from the declared list, never a pinned index — inserting a section
 *  above SCHEDULES must not silently render the run list under its label. */
const SCHEDULES = sectionSlugs("work", "tasks").indexOf("schedules");

export function TasksPage({
  taskSummariesOverride,
  view,
  onSelectView,
}: {
  /**
   * Test-only injection. When supplied, replaces the live useTasks
   * query with the provided rows so the C10 list-row tests can assert
   * against `task.color_class + task.label` without an HTTP mock.
   */
  taskSummariesOverride?: TaskSummary[];
  /** Which section `?view=` selects. 0 (RUNS) for a bare leaf. */
  view?: number;
  /** The shell's section change — drives the RUNS · GANTT · SCHEDULES switch. */
  onSelectView?: (viewIndex: number) => void;
} = {}) {
  /* SCHEDULES is its own address now (spec Q3). The recurring definitions used
     to render inline UNDER the run list, which measures 8,238px tall — so the
     AGENTS link that points here expecting to land on them
     (`?focus=<defId>`) arrived 8,000px above its target. */
  const onSchedules = SCHEDULES >= 0 && view === SCHEDULES;
  const [filter, setFilter] = useState<string | undefined>(undefined);
  const [search, setSearch] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const { data, isLoading: queryLoading } = useTasks({
    status: filter,
    limit: 200,
  });
  const { data: recurringData } = useRecurringDefs();

  const rows = taskSummariesOverride ?? data?.tasks ?? [];
  const isLoading = !taskSummariesOverride && queryLoading;
  const tasks = rows.filter(
    (t) =>
      !search ||
      t.description?.toLowerCase().includes(search.toLowerCase()) ||
      t.id.includes(search),
  );

  /* ===================================================================
     THE HEADER IS ON THE PLATE NOW, NOT UNDER IT.
     ===================================================================
     the owner, 2026-09-17: *"the page Titles are not in the glass part. They
     are underneath it. Section titles need to be on top."* These three
     controls used to render as the first two rows of this page, which put
     them below the blurred plate and made the page start with a header the
     shell had already drawn one of.

     `SECTION INTRO`, HIS WORD, IS THE TITLE — *"e.g. in tasks: section
     title: 'recent work'"*, and the Figma frame prints it as YOUR RECENT
     WORK. It overrides the shell's derived "Tasks" because it says
     something the shell cannot derive: what this list is FOR. R1 is intact
     — the title is still the plate's one `<h1>`, it is just this leaf's
     copy rather than the router's.

     MEMOISED HERE BECAUSE THE DEPENDENCIES LIVE HERE. `useSectionTitle`
     keys on the slot's identity and deliberately does not guess at a
     dependency list for state it cannot see — see `PageTitle.tsx`. */
  // CO-PRESENCE (spike): the controls okuro can SHOW here (ui_point targets).
  const { ref: coSearchRef } = useCopresenceTarget("ui:tasks.search", "Search tasks");
  const { ref: coCreateRef } = useCopresenceTarget("ui:tasks.create", "Create a task");
  const header = useMemo(
    () => ({
      title: "YOUR RECENT WORK",
      actions: (
        <>
          <SectionSwitch
            topic="work"
            leaf="tasks"
            view={view ?? 0}
            onSelectView={onSelectView}
            ariaLabel="Tasks"
          />
          {/* Phone: the search takes its own line — at w-40 the placeholder
              was cut to "Search task" and every query ran out of room. */}
          <div ref={coSearchRef} className="relative w-40 max-md:w-full">
            {/* `c-band-pin` — the band centres what the leaf NAMES, never every
                absolutely positioned node it is handed (audit C5-1). */}
            <Search className="c-band-pin absolute left-2.5 h-3.5 w-3.5 text-tertiary" />
            <Input
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search tasks..."
              className="bg-surface pl-8 text-sm text-fg placeholder:text-tertiary"
            />
            {search && (
              <button
                onClick={() => setSearch("")}
                aria-label="Clear search"
                className="c-band-pin absolute right-2 text-tertiary hover:text-fg-muted focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 focus-visible:rounded-sm"
              >
                <X className="h-4 w-4" aria-hidden="true" />
              </button>
            )}
          </div>
          {/* THE STATUS FILTER COLLAPSES INTO ONE ITEM (D7, `band-filter.tsx`).
              The RUNS · GANTT · SCHEDULES switch took ~245px of this row, and
              at 1440 the status group's 372px no longer fitted beside it: both
              segmented groups wrapped inside themselves onto a second line.
              Collapsed, the item shows only the active status. */}
          <BandFilter
            chips={filter ? [{ key: "status", label: statusLabel(filter) }] : []}
            ariaLabel="Task filters"
          >
            <Segmented
              ariaLabel="Filter tasks by status"
              value={filter ?? "all"}
              onChange={(v) => setFilter(v === "all" ? undefined : v)}
              options={FILTERS.map((f) => ({
                label: statusLabel(f.value),
                value: f.value ?? "all",
              }))}
            />
          </BandFilter>
          <Button ref={coCreateRef} size="sm" onClick={() => setCreateOpen(true)}>
            <Plus className="mr-1.5 h-3.5 w-3.5" />
            Create
          </Button>
        </>
      ),
    }),
    [search, filter, view, onSelectView, coSearchRef, coCreateRef],
  );
  useSectionTitle(header);

  return (
    // the Dock surface of the runs and the recurring definitions (element mode, components/ui/dock-surface)
    <div className="page-shell relative space-y-8" {...DOCK_SURFACE}>

      {/* Task instances split into two segments per user model: self-
          invoked (top) vs. recurring cron-spawned (bottom). task_type
          === "recurring" is the orchestrator's own label for instances
          spawned by a RecurringDef on schedule; everything else the user
          or another agent kicked off directly. */}
      {!onSchedules &&
        (isLoading ? (
          <p className="text-sm text-tertiary">Loading...</p>
        ) : tasks.length === 0 ? (
          <p className="text-sm text-tertiary">No tasks found</p>
        ) : (
          <TaskGroups tasks={tasks} total={taskSummariesOverride ? null : (data?.total ?? null)} />
        ))}

      {/* THE DEFINITIONS THEMSELVES, at their own address. These are recurring
          TASK DEFINITIONS — SYSTEM/SCHEDULED holds the daemon's timers, which
          is a different thing, and the sentence below says so rather than
          leaving the reader to infer it. */}
      {onSchedules && (
        <>
          <p className="type-small text-fg-muted">
            The recurring definitions that spawn runs. For the daemon&apos;s own
            timers, see System · Scheduled.
          </p>
          {recurringData?.definitions && recurringData.definitions.length > 0 ? (
            <RecurringSection defs={recurringData.definitions} />
          ) : (
            <p className="text-sm text-tertiary">No recurring definitions</p>
          )}
        </>
      )}

      <CreateDialog open={createOpen} onOpenChange={setCreateOpen} />
    </div>
  );
}

/* RUNS ON THE COLLECTION TEMPLATE (owner, 2026-11-21, option A; rulebook
 * `rule.collection-groups-by-ask`): needs you → running → did not finish →
 * finished. A schedule's runs fold to their newest inside a group, so 105
 * daily runs read as two rows. Before/after: okuro-tasks-2026-11-21. */
type RunGroupKey = "needs" | "running" | "unfinished" | "finished";
const RUN_GROUPS: { key: RunGroupKey; label: string; note: string; preview?: number }[] = [
  { key: "needs", label: "Needs you", note: "" },
  { key: "running", label: "Running", note: "" },
  { key: "unfinished", label: "Did not finish", note: "failed or partly done", preview: 3 },
  { key: "finished", label: "Finished", note: "done or stopped", preview: 3 },
];

/** Which group a run is in. C10: the list stays a pure renderer — it reads
 *  the state the SERVER named (`state_key` from projection.summary_state, the
 *  same derivation as the run's page), then the server's color_class, and
 *  never re-derives a state from the raw `status` (the D8/D9 bug). */
const RUN_GROUP_OF_KEY: Record<string, RunGroupKey> = {
  needs_you: "needs",
  not_started: "running",
  planning: "running",
  working: "running",
  machine: "running",
  machine_queued: "running",
  retrying: "running",
  interrupted: "unfinished",
  partly_done: "unfinished",
  failed: "unfinished",
  done: "finished",
  stopped: "finished",
};
const RUN_GROUP_OF_CLASS: Record<string, RunGroupKey> = {
  warning: "needs",
  accent: "running",
  info: "running",
  error: "unfinished",
  success: "finished",
  neutral: "finished",
};
export function runGroupOf(t: TaskSummary): RunGroupKey {
  return (
    (t.state_key && RUN_GROUP_OF_KEY[t.state_key]) ||
    (t.color_class && RUN_GROUP_OF_CLASS[t.color_class]) ||
    "finished"
  );
}

/** A schedule's runs fold to their newest (the list is newest first). */
export function foldSchedules(rows: TaskSummary[]): { task: TaskSummary; runs: number }[] {
  const out: { task: TaskSummary; runs: number }[] = [];
  const at = new Map<string, number>();
  for (const t of rows) {
    const key = t.recurring_def_id;
    const seen = key ? at.get(key) : undefined;
    if (seen !== undefined) out[seen]!.runs += 1;
    else {
      if (key) at.set(key, out.length);
      out.push({ task: t, runs: 1 });
    }
  }
  return out;
}

function TaskGroups({ tasks: all, total }: { tasks: TaskSummary[]; total: number | null }) {
  // CO-PRESENCE: the runs list is a part of the page okuro's guide reads out;
  // a run (its link) is what the user opens; "+ more" opens a group.
  const { ref: coRunsRef } = useCopresenceTarget("ui:tasks.runs", "The task runs");
  const { ref: coGroupsRef } = useCopresenceTarget("ui:tasks.groups", "Task groups");
  const { ref: coRunActions } = useCopresenceTarget("ui:tasks.run-actions", "Run functions");

  /* ELEMENT MODE (owner 2026-11-27): a run's row carries no buttons. A click still opens the run (its
     link) and picks it; right-click / a long-press picks it without leaving the list — the Dock comes
     to the row with Stop (a live run) · Delete. BOTH ARE HELD BACK, NOT CONFIRMED: the row says so at
     once (a stopped run reads "stopping…", a deleted one leaves the list) and the request goes when
     the toast ends; Undo sends nothing. Before, each was a two-click arm in the row. */
  const queryClient = useQueryClient();
  const dockToast = useDockToast();
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const [stopping, setStopping] = useState<ReadonlySet<string>>(new Set());
  const flip = useCallback((set: typeof setGone, id: string, on: boolean) => set((g) => {
    const next = new Set(g);
    if (on) next.add(id); else next.delete(id);
    return next;
  }), []);
  const tasks = all.filter((t) => !gone.has(t.id));
  const ownRef = useRef<HTMLDivElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const pickedId = sel.selected?.key.startsWith("run:") ? sel.selected.key.slice("run:".length) : null;
  const picked = pickedId ? tasks.find((t) => t.id === pickedId) : undefined;
  const send = (what: "cancel" | "delete", task: TaskSummary) => {
    const req = what === "cancel" ? taskApi.cancel(task.id) : taskApi.delete(task.id, task.status === "active");
    req.then(async () => {
      await queryClient.invalidateQueries({ queryKey: ["tasks"] });
      // the list now says what the run is (stopped); a deleted one stays out of it
      if (what === "cancel") flip(setStopping, task.id, false);
    }, (err: unknown) => {
      flip(what === "cancel" ? setStopping : setGone, task.id, false);
      toastError(what === "cancel" ? "Could not stop the run" : "Could not delete the run", err);
    });
  };
  const items: DockItem[] = picked ? [
    ...(STOPPABLE_STATUSES.has(picked.status ?? "") && !stopping.has(picked.id) ? [{
      id: "el:stop", icon: CircleStop, label: "Stop the run — Undo in the toast", member: "ui:tasks.run-actions",
      onSelect: () => {
        sel.clear("Stop");
        flip(setStopping, picked.id, true);
        dockToast(`Stopping “${runName(picked)}”`, {
          action: { label: "Undo", onClick: () => flip(setStopping, picked.id, false) },
          onGone: (how) => { if (how === "ended") send("cancel", picked); },
        });
      },
    }] : []),
    { id: "el:delete", icon: Trash2, label: "Delete the run — Undo in the toast", member: "ui:tasks.run-actions",
      onSelect: () => {
        sel.clear("Delete");
        flip(setGone, picked.id, true);
        dockToast(`Deleted “${runName(picked)}”`, {
          action: { label: "Undo", onClick: () => flip(setGone, picked.id, false) },
          onGone: (how) => { if (how === "ended") send("delete", picked); },
        });
      } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;
  const by = (k: RunGroupKey) => tasks.filter((t) => runGroupOf(t) === k);
  const n = (k: RunGroupKey) => by(k).length;
  const scheduled = tasks.filter((t) => t.recurring_def_id).length;
  const plural = (c: number, one: string, many: string) => `${c} ${c === 1 ? one : many}`;
  const lead = [
    n("needs") > 0 ? `${plural(n("needs"), "run waits", "runs wait")} on you.` : "No run waits on you.",
    n("running") > 0 ? `${n("running")} running.` : "",
    n("unfinished") > 0 ? `${n("unfinished")} did not finish (failed or partly done).` : "",
    n("finished") > 0 ? `${n("finished")} finished or were stopped.` : "",
  ]
    .filter(Boolean)
    .join(" ");
  const coverage = [
    total != null && total > tasks.length ? `Newest ${tasks.length} of ${total} runs` : `${plural(tasks.length, "run", "runs")}`,
    scheduled > 0 ? `${scheduled} from schedules, folded per schedule` : "",
  ]
    .filter(Boolean)
    .join(" · ");

  return (
    <div ref={ownRef} className="flex flex-col gap-6">
      <div className="flex flex-col gap-1">
        <p className="type-body text-fg-muted max-w-[var(--prose-max)]" data-testid="tasks-lead">
          {lead}
        </p>
        <p className="type-small text-fg-muted">{coverage}</p>
      </div>
      <div ref={coRunsRef} data-okuro-members=".srow-main">
        <div ref={coGroupsRef} data-okuro-members={'button[data-okuro-member="ui:tasks.groups"]'}>
          <RowGroups
            testId="tasks-groups"
            memberKey="ui:tasks.groups"
            groups={RUN_GROUPS.map((g) => {
              const rows = by(g.key);
              const items = g.key === "needs" || g.key === "running" ? rows.map((task) => ({ task, runs: 1 })) : foldSchedules(rows);
              return {
                key: g.key,
                label: g.label,
                meta: g.note ? `${rows.length} · ${g.note}` : `${rows.length}`,
                items,
                preview: g.preview,
              };
            })}
            renderItem={({ task, runs }) => <TaskRow key={task.id} task={task} runs={runs} stopping={stopping.has(task.id)} />}
          />
        </div>
      </div>
      <InSurface surface={surface}>
          <Dock id="tasks-runs" label="Run functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coRunActions} />
        </InSurface>
    </div>
  );
}

/**
 * Task statuses whose row offers Stop. `active` is the engine-alive case;
 * the other three are the parked ones (park = engineless), which the cancel
 * endpoint now halts instead of reporting "process already stopped".
 */
const STOPPABLE_STATUSES = new Set([
  "active",
  "waiting_user",
  "awaiting_decision",
  "blocked",
]);

/** The run's name for the list: its title, else the prompt's first line
 *  (183 of 200 runs carry a title; the list used to show the prompt). */
export function runName(task: TaskSummary): string {
  if (task.title?.trim()) return task.title.trim();
  const first = (task.description ?? "").trim().split("\n")[0] ?? "";
  return first.replace(/\s*\(request onb-[0-9a-f]+\).*$/, "") || task.id;
}

function TaskRow({ task, runs = 1, stopping = false }: { task: TaskSummary; runs?: number; stopping?: boolean }) {
  // CO-PRESENCE (spike): okuro's blob can come to this run; its mark says what it did.
  const { ref: coRef } = useCopresenceTarget(`task:${task.id}`);

  /* THE COLLECTION ROW (owner, 2026-11-21, option A): the run's name at the
     lead role on line 1; its state as a WORD, steps, origin and age at the
     small role on line 2. The state is no longer a colour in caps — state is
     never carried by colour alone, and the word says it. */
  const state = stopping ? "stopping…" : task.state_word ?? task.label ?? task.status ?? "";
  // C10 — the backend names the tone; the word carries the state, the
  // colour only repeats it (never colour alone).
  const tone = task.color_class ? TONE_TEXT[task.color_class] : "text-fg-muted";
  return (
    <StackedRow
      ref={coRef}
      // a Dock element: a click opens the run (its link) and picks it; right-click picks it only.
      // A named group: it holds that link, so a widget role would swallow it
      {...dockRow(`run:${task.id}`, { shape: "group", label: runName(task) })}
      layout="two-line"
      to={`/work/${task.id}`}
      title={runName(task)}
      titleClassName="type-lead text-fg"
      titleText={task.description}
      meta={
        <>
          <span className={`type-small ${tone}`}>{state}</span>
          {task.subtasks_total > 0 && (
            <span className="type-small tabular-nums text-fg-muted">
              {task.subtasks_done}/{task.subtasks_total} steps
            </span>
          )}
          {task.mode === "deliberate" && <span className="type-small text-fg-muted">deliberate</span>}
          {task.task_type === "recurring" && <span className="type-small text-fg-muted">scheduled</span>}
          {runs > 1 && <span className="type-small tabular-nums text-fg-muted">{runs} runs, newest shown</span>}
          <span className="type-small text-fg-muted" title={task.id}>
            {formatAge(task.created_at)}
          </span>
          <CoMark entity={`task:${task.id}`} />
        </>
      }
    />
  );
}

function RecurringSection({ defs }: { defs: RecurringDef[] }) {
  const [searchParams] = useSearchParams();
  const focusId = searchParams.get("focus");
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [editingId, setEditingId] = useState<string | null>(null);
  // CO-PRESENCE: the recurring definitions; a definition (its line) is what the user opens.
  const { ref: coSchedulesRef } = useCopresenceTarget("ui:tasks.schedules", "Recurring task definitions");
  // CO-PRESENCE: Edit (the schedule) and Pause / Resume are the user's to press — in the Dock now.
  const { ref: coEditRef } = useCopresenceTarget("ui:tasks.schedule-edit", "Edit the schedule");
  const { ref: coPauseRef } = useCopresenceTarget("ui:tasks.schedule-pause", "Pause or resume");
  const { ref: coDefActions } = useCopresenceTarget("ui:tasks.schedule-actions", "Recurring task functions");
  const qc = useQueryClient();
  const pauseMutation = useMutation({
    mutationFn: (v: { def_: RecurringDef; paused: boolean }) => recurringApi.patch(v.def_.id, { paused: v.paused }),
    onSuccess: (_res, v) => {
      toast.success(v.paused ? "Paused" : "Resumed", { description: v.def_.title });
      qc.invalidateQueries({ queryKey: ["recurring"] });
    },
    onError: (err: unknown) => {
      toastError("Failed to update", err);
    },
  });

  /* ELEMENT MODE (owner 2026-11-27): a definition's line carries no buttons. A click still opens it
     (expands its schedule and history) and picks it; the Dock comes to it with Edit the schedule
     (opens the editor in it) · Pause / Resume. Over the line while it is open, so the bar never
     covers what the click opened. */
  const ownRef = useRef<HTMLElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const pickedId = sel.selected?.key.startsWith("def:") ? sel.selected.key.slice("def:".length) : null;
  const picked = pickedId ? defs.find((d) => d.id === pickedId) : undefined;
  const pickedPaused = picked?.status === "paused";
  const items: DockItem[] = picked ? [
    { id: "el:edit", icon: Pencil, label: "Edit the schedule", memberRef: coEditRef,
      onSelect: () => { sel.clear("Edit"); setExpandedId(picked.id); setEditingId(picked.id); } },
    { id: "el:pause", icon: pickedPaused ? Play : Pause, active: pickedPaused, busy: pauseMutation.isPending,
      label: pickedPaused ? "Resume — it runs on its schedule again" : "Pause — it stops until you resume",
      memberRef: coPauseRef, onSelect: () => pauseMutation.mutate({ def_: picked, paused: !pickedPaused }) },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how),
      prefer: expandedId === picked.id ? "above" : "below" }
    : null;

  // Auto-expand a focused def when navigated to via /work?focus=<id>.
  // Runs once per focus value change so the user's manual collapse still wins
  // until they re-navigate.
  useEffect(() => {
    if (focusId && defs.some((d) => d.id === focusId)) {
      setExpandedId(focusId);
    }
  }, [focusId, defs]);

  return (
    <section ref={ownRef} id="recurring">
      <h2 className="mb-2 text-xs font-medium case-label tracking-wider text-tertiary">
        Recurring Tasks
      </h2>
      <div ref={coSchedulesRef} data-okuro-members="[id^='recurring-'] > button" className="rounded border border-border">
        {defs.map((d, i) => (
          <div
            key={d.id}
            id={`recurring-${d.id}`}
            className={i > 0 ? "border-t border-border" : ""}
          >
            <button
              // a Dock element: a click opens (expands) the definition and picks it
              {...dockRow(`def:${d.id}`, { onOpen: () => {
                setExpandedId(expandedId === d.id ? null : d.id);
                if (expandedId === d.id) setEditingId(null);
              }, shape: "native" })}
              aria-expanded={expandedId === d.id}
              className={`flex w-full items-center gap-3 px-3 py-2 text-left text-sm transition-colors hover:bg-surface-elevated ${
                focusId === d.id ? "ring-1 ring-inset ring-accent/40" : ""
              }`}
            >
              <span className="flex-1 truncate text-fg" title={d.title}>
                {d.title}
              </span>
              {d.status === "paused" && (
                <Badge variant="outline" className="text-3xs border-warning text-warning">
                  PAUSED
                </Badge>
              )}
              {d.adaptive && (
                <Badge variant="outline" className="text-3xs border-accent text-accent">
                  ADAPTIVE
                </Badge>
              )}
              {d.roles.length > 0 ? (
                <span className="text-2xs text-tertiary">
                  {d.roles.length} roles
                </span>
              ) : (
                <span className="text-2xs text-tertiary">{d.role}</span>
              )}
              <span
                className="text-2xs text-tertiary"
                title={d.schedule}
              >
                {humanizeCron(d.schedule)}
              </span>
              {d.status === "paused" ? (
                <span className="text-2xs text-warning">paused</span>
              ) : (
                <span className="text-2xs text-fg-muted">
                  {d.next_run_seconds != null
                    ? formatDuration(d.next_run_seconds)
                    : "—"}
                </span>
              )}
              <span className="text-2xs text-tertiary">
                {d.run_count} runs
              </span>
            </button>

            {expandedId === d.id && (
              <RecurringDetail def_={d} editing={editingId === d.id} onCloseEditor={() => setEditingId(null)} />
            )}
          </div>
        ))}
      </div>
      <InSurface surface={surface}>
          <Dock id="tasks-schedules" label="Recurring task functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coDefActions} />
        </InSurface>
    </section>
  );
}

function RecurringDetail({ def_, editing: editingSchedule, onCloseEditor }: {
  def_: RecurringDef; editing: boolean; onCloseEditor: () => void;
}) {
  const qc = useQueryClient();

  const { data: history } = useQuery({
    queryKey: ["recurringHistory", def_.id],
    queryFn: () => recurringApi.history(def_.id),
  });

  const scheduleMutation = useMutation({
    mutationFn: (cron: string) => recurringApi.patch(def_.id, { schedule: cron }),
    onSuccess: () => {
      toast.success("Schedule updated", { description: def_.title });
      qc.invalidateQueries({ queryKey: ["recurring"] });
      onCloseEditor();
    },
    onError: (err: unknown) => {
      toastError("Failed to update schedule", err);
    },
  });

  const outcomes = history?.outcomes ?? [];
  const usefulCount = outcomes.filter((o) => o.outcome === "useful").length;
  const emptyCount = outcomes.filter((o) => o.outcome === "empty").length;
  const failedCount = outcomes.filter((o) => o.outcome === "failed").length;

  const isPaused = def_.status === "paused";

  return (
    <div className="border-t border-border bg-surface px-3 py-2 space-y-3">
      {/* Schedule row: the cron (Edit and Pause / Resume are the Dock's at the definition's line) */}
      <div className="flex flex-wrap items-center gap-2 text-2xs">
        <span className="text-tertiary">Schedule:</span>
        <span className="text-fg">{humanizeCron(def_.schedule)}</span>
        <code
          className="rounded bg-surface-elevated px-1.5 py-0.5 font-mono text-tertiary"
          title="Raw cron expression"
        >
          {def_.schedule}
        </code>
        {!isPaused && def_.next_run_seconds != null && (
          <span className="text-tertiary">
            next in {formatDuration(def_.next_run_seconds)}
          </span>
        )}
      </div>

      {editingSchedule && (
        <ScheduleEditor
          value={def_.schedule}
          onSave={(cron) => scheduleMutation.mutate(cron)}
          onClose={onCloseEditor}
          saving={scheduleMutation.isPending}
        />
      )}

      {/* Info */}
      <div className="flex gap-4 text-2xs">
        {def_.roles.length > 0 && (
          <div>
            <span className="text-tertiary">Roles: </span>
            <span className="text-fg-muted">{def_.roles.join(", ")}</span>
          </div>
        )}
        {def_.description_template && (
          <div>
            <span className="text-tertiary">Template: </span>
            <span className="text-tertiary">{def_.description_template.slice(0, 60)}...</span>
          </div>
        )}
      </div>

      {/* Outcome summary */}
      {outcomes.length > 0 && (
        <div className="flex gap-3 text-2xs">
          <span className="text-success">{usefulCount} useful</span>
          <span className="text-tertiary">{emptyCount} empty</span>
          <span className="text-error">{failedCount} failed</span>
        </div>
      )}

      {/* Recent run history */}
      {outcomes.length > 0 && (
        <div className="space-y-0.5">
          <div className="text-3xs case-label tracking-wider text-tertiary">
            Recent runs
          </div>
          {outcomes.slice(-8).reverse().map((o) => (
            <div key={o.run_id} className="flex gap-2 text-2xs">
              <span
                className={
                  o.outcome === "useful"
                    ? "text-success"
                    : o.outcome === "failed"
                      ? "text-error"
                      : "text-tertiary"
                }
              >
                {o.outcome === "useful" ? "●" : o.outcome === "failed" ? "✗" : "○"}
              </span>
              <span className="flex-1 truncate text-fg-muted">
                {o.summary || o.run_id}
              </span>
              {o.completed_at && (
                <span className="text-tertiary">
                  {formatAge(o.completed_at)}
                </span>
              )}
            </div>
          ))}
        </div>
      )}

      {outcomes.length === 0 && (
        <p className="text-2xs text-tertiary">No run history yet</p>
      )}
    </div>
  );
}

export default TasksPage;
