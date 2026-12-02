import { useRef, useState, type RefObject } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Pencil, Power } from "lucide-react";
import { usePaneInterval } from "@/lib/pane-active";
import { api, schedulesApi, type ScheduleTask } from "@/lib/api";
import { SectionLabel } from "@/components/ui/section-label";
import { EmptyState } from "@/components/ui/empty-state";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { MetricCard } from "@/components/ui/metric-card";
import { toast } from "@/components/ui/toast";
import { Dock, DOCK_GRID, dockRow, type DockItem, type DockSelection } from "@/components/ui/dock";
import { InSurface, useListSelection } from "@/components/ui/dock-surface";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { ScheduleEditor } from "@/components/schedule/schedule-editor";
import { KindBadge, TierBadge, EmbedsBadge } from "@/components/schedule/kind-badge";
import { StatusBadge } from "@/components/ui/status-badge";
import { ResponsiveTable } from "@/components/ui/responsive-table";
import {
  IdentityCell,
  ScheduleCell,
  TH,
  THEAD_ROW,
} from "@/components/schedule/cells";
import { humanizeCron } from "@/lib/format";
import { parseApiDate } from "@/lib/format";

// The daemon cron jobs (Layer A). Enable/disable + edit-cron write an
// override to ~/.okuro/daemon/config.yaml and SIGHUP the daemon so the
// change applies live (no restart). Shared by Health → Schedules and the
// unified Scheduled page.
//
// ELEMENT MODE (owner 2026-11-27): a job's row carries no switch and no button; a click (or a
// right-click / long-press) picks it and the Dock comes to it with Enabled (a toggle) · Edit. Its
// Dock surface is the page around it when the page marks one (Scheduled: one pick for both lists),
// else this panel (components/ui/dock-surface) — so the panel's root is rendered from the first paint.
export function DaemonJobsPanel() {
  const ownRef = useRef<HTMLDivElement | null>(null);
  return (
    <div ref={ownRef}>
      <DaemonJobsBody ownRef={ownRef} />
    </div>
  );
}

function DaemonJobsBody({ ownRef }: { ownRef: RefObject<HTMLDivElement | null> }) {
  const qc = useQueryClient();
  const { data, isLoading, error } = useQuery({
    queryKey: ["schedules"],
    queryFn: () => api<{ tasks: ScheduleTask[]; count: number }>("/api/schedules"),
    // L4 / T9 — the daemon list polls only while its pane is on screen. This
    // panel has TWO mounting surfaces (SCHEDULED and HEALTH ?view=schedules)
    // and `useIsPaneActive` answers for whichever one is showing, so one edit
    // covers both. MEASURED off-screen before the guard: 3 calls per
    // 70-second window at /know/repos with all five panes mounted.
    refetchInterval: usePaneInterval(60_000),
    staleTime: 30_000,
  });
  const { ref: coJobActions } = useCopresenceTarget("ui:scheduled.job-actions", "Daemon job functions");
  const [editingId, setEditingId] = useState<string | null>(null);

  const announce = (
    task: ScheduleTask,
    res: { applied: boolean; warning: string | null },
    msg: string,
  ) => {
    qc.invalidateQueries({ queryKey: ["schedules"] });
    if (res.applied) {
      toast.success(msg, { description: task.id });
    } else {
      toast.warning(msg, {
        description: res.warning ?? "applies on next daemon start",
      });
    }
  };
  const failed = (label: string) => (err: unknown) =>
    toast.error(label, {
      description: err instanceof Error ? err.message : String(err),
    });
  const toggleMutation = useMutation({
    mutationFn: (v: { task: ScheduleTask; enabled: boolean }) => schedulesApi.patch(v.task.id, { enabled: v.enabled }),
    onSuccess: (res, v) => announce(v.task, res, v.enabled ? "Task enabled" : "Task disabled"),
    onError: failed("Failed to toggle task"),
  });
  const cronMutation = useMutation({
    mutationFn: (v: { task: ScheduleTask; cron: string }) => schedulesApi.patch(v.task.id, { cron: v.cron }),
    onSuccess: (res, v) => {
      announce(v.task, res, "Schedule updated");
      setEditingId(null);
    },
    onError: failed("Failed to update schedule"),
  });

  const { surface, sel } = useListSelection(ownRef);
  const pickedId = sel.selected?.key.startsWith("daemon:") ? sel.selected.key.slice("daemon:".length) : null;
  const picked = pickedId ? data?.tasks.find((t) => t.id === pickedId) : undefined;
  // The user's own switch is meaningless while a feature is holding the job
  // back — flipping it would write an override, report success and change
  // nothing anyone can see. Locked, and the badge says who holds the key.
  const on = !!picked && picked.enabled && !picked.withheld_by;
  const items: DockItem[] = picked ? [
    { id: "el:enabled", icon: Power, active: on, busy: toggleMutation.isPending, disabled: !!picked.withheld_by,
      label: picked.withheld_by
        ? `Withheld by the ${picked.withheld_by} feature — switch the feature on first`
        : on ? "Enabled — tap to disable it" : "Disabled — tap to enable it",
      member: "ui:scheduled.job-actions",
      onSelect: () => toggleMutation.mutate({ task: picked, enabled: !on }) },
    { id: "el:edit", icon: Pencil, label: "Edit the schedule", member: "ui:scheduled.job-actions",
      onSelect: () => { sel.clear("Edit"); setEditingId(picked.id); } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;
  const dock = (
    <InSurface surface={surface}>
      <Dock id="daemon-jobs" label="Daemon job functions" containerRef={surface} groups={[]}
        selection={dockSelection} rootRef={coJobActions} />
    </InSurface>
  );

  if (isLoading) return <LoadingSkeleton lines={5} />;
  if (error) {
    return (
      <EmptyState
        title="Schedules endpoint unreachable"
        description={error instanceof Error ? error.message : "Unknown error"}
      />
    );
  }
  if (!data || data.tasks.length === 0) {
    return <EmptyState title="No scheduled tasks" />;
  }

  // A withheld job never reaches the scheduler, so it is not "enabled" in any
  // sense a reader cares about — counting it there would claim work that is
  // not happening. It gets its own tile instead, because a job silently not
  // running is exactly the thing these numbers exist to surface.
  const withheld = data.tasks.filter((t) => t.withheld_by).length;
  const enabled = data.tasks.filter((t) => t.enabled && !t.withheld_by).length;
  const disabled = data.tasks.length - enabled - withheld;
  // Count only ENABLED tasks per kind — a disabled LLM task costs nothing, so
  // folding it into the model-call count would overstate what actually runs.
  const live = data.tasks.filter((t) => t.enabled && !t.withheld_by);
  const byKind = (k: string) => live.filter((t) => t.kind === k).length;
  const callsModel = live.filter(
    (t) => t.kind === "llm" || t.kind === "mixed",
  ).length;

  return (
    <section className="space-y-4">
      <div className={withheld > 0 ? "grid grid-cols-4 gap-3" : "grid grid-cols-3 gap-3"}>
        <MetricCard label="Enabled" value={enabled} accent={enabled > 0} />
        <MetricCard label="Disabled" value={disabled} />
        {withheld > 0 && <MetricCard label="Feature off" value={withheld} />}
        <MetricCard label="Total" value={data.tasks.length} />
      </div>

      <div className="grid grid-cols-3 gap-3">
        <MetricCard label="Script" value={byKind("script")} />
        <MetricCard
          label="Calls a model"
          value={callsModel}
          accent={callsModel > 0}
        />
        <MetricCard label="Orchestrator" value={byKind("orchestrator")} />
      </div>

      <SectionLabel className="mb-2">Daemon tasks</SectionLabel>
      <div className="overflow-x-auto rounded-md border border-border">
        <ResponsiveTable {...DOCK_GRID("Daemon tasks")} className="w-full text-xs">
          <thead className="border-b border-border bg-surface">
            <tr className={THEAD_ROW}>
              <th className={TH}>Job</th>
              <th className={TH}>Kind</th>
              <th className={TH}>Tier</th>
              <th className={TH}>Schedule</th>
              <th className={TH}>Next run</th>
            </tr>
          </thead>
          <tbody>
            {data.tasks.map((t) => (
              <DaemonJobRow
                key={t.id}
                task={t}
                editing={editingId === t.id}
                saving={cronMutation.isPending}
                onSave={(cron) => cronMutation.mutate({ task: t, cron })}
                onCloseEditor={() => setEditingId(null)}
              />
            ))}
          </tbody>
        </ResponsiveTable>
      </div>
      <p className="text-2xs text-tertiary">
        Changes apply live — the daemon reloads on save, no restart needed.
      </p>
      {withheld > 0 && (
        <p className="text-2xs text-tertiary">
          {/* `case-label`, not a literal `uppercase` — ruled 0d37d05e. This
              span quotes a badge that IS rendered by the table above, so if the
              kit stops upper-casing labels the quote has to stop with it. */}
          Jobs marked <span className="case-label font-bold tracking-wider text-warning">feature off</span>{" "}
          belong to a feature this install has not switched on. Turn it on in{" "}
          <span className="font-mono">~/.okuro/config.yaml</span> under{" "}
          <span className="font-mono">features:</span> and they schedule again —
          nothing they already wrote was removed.
        </p>
      )}
      {dock}
    </section>
  );
}

// One daemon-task row: a Dock element (`daemon:<id>`); its editor opens below it from the Dock's Edit.
function DaemonJobRow({
  task,
  editing,
  saving,
  onSave,
  onCloseEditor,
}: {
  task: ScheduleTask;
  editing: boolean;
  saving: boolean;
  onSave: (cron: string) => void;
  onCloseEditor: () => void;
}) {
  const withheldBy = task.withheld_by;

  return (
    <>
      <tr {...dockRow(`daemon:${task.id}`, { shape: "row" })} className="border-t border-border-subtle cursor-pointer">
        {/* Description rides under the id instead of owning a greedy column
            — that column was what squeezed the id into wrapping. */}
        <IdentityCell
          id={task.id}
          sub={
            withheldBy
              ? `switched off with the ${withheldBy} feature — ${task.description}`
              : task.description
          }
        />
        <td className="px-3 py-2 align-top">
          <div className="flex items-center gap-1">
            <KindBadge kind={task.kind} />
            <EmbedsBadge embeds={task.embeds} />
            {withheldBy && <StatusBadge tone="warning" label="feature off" />}
          </div>
        </td>
        <td className="px-3 py-2 align-top">
          <TierBadge tier={task.tier} />
        </td>
        <ScheduleCell expr={task.cron} humanize={humanizeCron} />
        <td className="whitespace-nowrap px-3 py-2 align-top text-tertiary">
          {withheldBy
            ? "withheld"
            : task.next_run
              ? parseApiDate(task.next_run).toLocaleString()
              : task.enabled
                ? "—"
                : "disabled"}
        </td>
      </tr>
      {editing && (
        <tr className="border-t border-border-subtle bg-surface">
          <td colSpan={5} className="px-3 py-2">
            <ScheduleEditor
              value={task.cron}
              onSave={onSave}
              onClose={onCloseEditor}
              saving={saving}
            />
          </td>
        </tr>
      )}
    </>
  );
}
