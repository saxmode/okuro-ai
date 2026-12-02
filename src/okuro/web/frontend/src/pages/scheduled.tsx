import { useCallback, useMemo, useRef, useState } from "react";
import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Pause, Pencil, Play, Plus, Trash2 } from "lucide-react";
import {
  recurringApi,
  timersApi,
  roleApi,
  type SystemTimer,
} from "@/lib/api";
import type { RecurringDef } from "@/types/api";
import { SectionLabel } from "@/components/ui/section-label";
import { MetricCard } from "@/components/ui/metric-card";
import { EmptyState } from "@/components/ui/empty-state";
import { LoadingSkeleton } from "@/components/ui/loading-skeleton";
import { StatusBadge } from "@/components/ui/status-badge";
import { Switch } from "@/components/ui/switch";
import { Button } from "@/components/ui/button";
import { useCopresenceTarget } from "@/shell/chat/copresence";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { FieldLabel } from "@/components/ui/form-primitives";
import { toast } from "@/components/ui/toast";
import { toastError } from "@/lib/error-toast";
import { Dock, DOCK_GRID, dockRow, useDockToast, type DockItem, type DockSelection } from "@/components/ui/dock";
import { DOCK_SURFACE, DockSurfaceProvider, InSurface, useDockSurfaceRoot, useListSelection } from "@/components/ui/dock-surface";
import { ResponsiveTable } from "@/components/ui/responsive-table";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  ScheduleEditor,
  CRON_PRESETS,
  validateCron,
} from "@/components/schedule/schedule-editor";
import { DaemonJobsPanel } from "@/components/schedule/daemon-jobs-panel";
import { KindBadge, TierBadge } from "@/components/schedule/kind-badge";
import {
  IdentityCell,
  ScheduleCell,
  TH,
  THEAD_ROW,
} from "@/components/schedule/cells";
import { usePaneInterval } from "@/lib/pane-active";
import {
  formatDuration,
  humanizeCron,
  humanizeSystemdCalendar,
} from "@/lib/format";

// One place for everything that runs on a clock, across three layers:
//   Recurring runs  — orchestrator role+prompt jobs (create/edit/delete here)
//   Daemon jobs     — okuro-daemon builtin cron tasks (shared panel)
//   System timers   — systemd --user .timer units (enable/disable)
export function ScheduledPage() {
  // ONE selection for every list on the page (components/ui/dock-surface: two hooks on one surface fight)
  const dockRoot = useDockSurfaceRoot();
  return (
    // the Dock surface of both lists (recurring runs, daemon jobs): one pick per page (components/ui/dock-surface)
    <DockSurfaceProvider value={dockRoot.value}>
    <div ref={dockRoot.ref} className="page-shell relative space-y-8" {...DOCK_SURFACE}>
      {/* R1 (86b8f1f0) — THE LEAF TITLE IS THE SHELL'S. `TopicBar` renders
          `<h1 class="c-title">Scheduled</h1>` above this pane, so the page's
          own PageHeader h1 is gone.

          THE SUBTITLE SURVIVES AS CONTENT, and here that is not a courtesy:
          it names the three layers the page stacks, and a reader who does not
          know that "recurring runs", "daemon jobs" and "system timers" are
          three different schedulers cannot tell the panels apart. The START
          pass kept its two subtitles for the same reason.

          `text-fg-muted` rather than `PageHeader`'s `text-tertiary`: that
          token is the standing AA failure (kit todo c581c9b2), and re-homing
          the line was the chance to stop feeding it. */}
      <p className="type-small text-fg-muted">
        Everything that runs on a clock — recurring runs, daemon jobs, system
        timers.
      </p>
      <RecurringPanel />
      <div className="space-y-3">
        <SectionLabel>Daemon jobs</SectionLabel>
        <DaemonJobsPanel />
      </div>
      <TimersPanel />
    </div>
    </DockSurfaceProvider>
  );
}

// ---------------------------------------------------------------------------
// Recurring orchestrator runs (Layer B) — create / pause / edit-cron / delete
// ---------------------------------------------------------------------------

function RecurringPanel() {
  const [creating, setCreating] = useState(false);
  // CO-PRESENCE: New scheduled run is a step of okuro's guide (the form's own controls are too).
  const { ref: coNewRef } = useCopresenceTarget("ui:scheduled.new", "New scheduled run");
  const { ref: coRunActions } = useCopresenceTarget("ui:scheduled.run-actions", "Recurring run functions");
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: ["recurring"] });
  const failed = (label: string) => (err: unknown) =>
    toast.error(label, { description: err instanceof Error ? err.message : String(err) });
  const { data, isLoading, error } = useQuery({
    queryKey: ["recurring"],
    queryFn: () => recurringApi.list(),
    // L4 / T9 — POLL ONLY WHILE THE PANE IS ON SCREEN. Law 3 keeps all five
    // topic panes mounted, so an unguarded interval keeps asking while the
    // user is four topics away. MEASURED before this line, real topic-bar
    // clicks (not `goto`, which remounts the document), 70-second windows:
    // on /system/scheduled 3 calls, at /know/repos with all 5 panes still
    // mounted 3 calls, back on the route 3 calls.
    refetchInterval: usePaneInterval(60_000),
  });

  /* ELEMENT MODE (owner 2026-11-27): a run's row carries no buttons; a click (or right-click / a
     long-press) picks it and the Dock comes to it with Pause or Resume · Edit · Delete. DELETE IS
     HELD BACK, NOT CONFIRMED: `DELETE /api/recurring/{id}` unlinks the definition file and nothing
     can put it back, so nothing is sent while the toast's Undo is offered — the row leaves at once,
     and the request goes when the toast ends (useDockToast onGone). Before, a modal asked (R5). */
  const [editingId, setEditingId] = useState<string | null>(null);
  const [gone, setGone] = useState<ReadonlySet<string>>(new Set());
  const hide = useCallback((id: string, on: boolean) => setGone((g) => {
    const next = new Set(g);
    if (on) next.add(id); else next.delete(id);
    return next;
  }), []);
  const pauseMutation = useMutation({
    mutationFn: (v: { def_: RecurringDef; paused: boolean }) => recurringApi.patch(v.def_.id, { paused: v.paused }),
    onSuccess: (_r, v) => {
      toast.success(v.paused ? "Paused" : "Resumed", { description: v.def_.title });
      refresh();
    },
    onError: failed("Failed to toggle"),
  });
  const cronMutation = useMutation({
    mutationFn: (v: { def_: RecurringDef; cron: string }) => recurringApi.patch(v.def_.id, { schedule: v.cron }),
    onSuccess: (_r, v) => {
      toast.success("Schedule updated", { description: v.def_.title });
      refresh();
      setEditingId(null);
    },
    onError: failed("Failed to update schedule"),
  });
  const deleteMutation = useMutation({
    mutationFn: (def_: RecurringDef) => recurringApi.remove(def_.id),
    onSuccess: () => refresh(),
    onError: (err: unknown, def_) => {
      hide(def_.id, false);
      toastError("Failed to delete", err);
    },
  });
  const dockToast = useDockToast();

  const defs = (data?.definitions ?? []).filter((d) => !gone.has(d.id));
  const active = defs.filter((d) => d.status === "scheduled").length;
  const paused = defs.length - active;

  const ownRef = useRef<HTMLElement | null>(null);
  const { surface, sel } = useListSelection(ownRef);
  const pickedId = sel.selected?.key.startsWith("recurring:") ? sel.selected.key.slice("recurring:".length) : null;
  const picked = pickedId ? defs.find((d) => d.id === pickedId) : undefined;
  const isPaused = picked ? picked.status !== "scheduled" : false;
  const items: DockItem[] = picked ? [
    { id: "el:pause", icon: isPaused ? Play : Pause, active: isPaused, busy: pauseMutation.isPending,
      label: isPaused ? "Resume — it fires on its schedule again" : "Pause — it stops firing until you resume",
      member: "ui:scheduled.run-actions",
      onSelect: () => pauseMutation.mutate({ def_: picked, paused: !isPaused }) },
    { id: "el:edit", icon: Pencil, label: "Edit the schedule", member: "ui:scheduled.run-actions",
      onSelect: () => { sel.clear("Edit"); setEditingId(picked.id); } },
    { id: "el:delete", icon: Trash2, label: "Delete — Undo in the toast", member: "ui:scheduled.run-actions",
      onSelect: () => {
        sel.clear("Delete");
        if (editingId === picked.id) setEditingId(null);
        hide(picked.id, true);
        dockToast(`Deleted “${picked.title}”`, {
          action: { label: "Undo", onClick: () => hide(picked.id, false) },
          onGone: (how) => { if (how === "ended") deleteMutation.mutate(picked); },
        });
      } },
  ] : [];
  const dockSelection: DockSelection | null = sel.selected && picked
    ? { key: sel.selected.key, element: sel.selected.element, items, onClear: (how) => sel.clear(how) }
    : null;

  return (
    <section ref={ownRef} className="space-y-3">
      <div className="flex items-center justify-between">
        <SectionLabel>Recurring runs</SectionLabel>
        <Button
          ref={coNewRef}
          size="sm"
          variant="outline"
          className="h-7 px-2 text-2xs"
          onClick={() => setCreating((v) => !v)}
        >
          <Plus className="mr-1 h-3 w-3" />
          {creating ? "Close" : "New scheduled run"}
        </Button>
      </div>

      {creating && <CreateScheduledRun onDone={() => setCreating(false)} />}

      {isLoading ? (
        <LoadingSkeleton lines={3} />
      ) : error ? (
        <EmptyState
          title="Recurring endpoint unreachable"
          description={error instanceof Error ? error.message : "Unknown error"}
        />
      ) : defs.length === 0 ? (
        <EmptyState
          title="No recurring runs yet"
          description="Create one to run a role on a schedule."
        />
      ) : (
        <>
          <div className="grid grid-cols-3 gap-3">
            <MetricCard label="Scheduled" value={active} accent={active > 0} />
            <MetricCard label="Paused" value={paused} />
            <MetricCard label="Total" value={defs.length} />
          </div>
          <div className="overflow-x-auto rounded-md border border-border">
            <ResponsiveTable {...DOCK_GRID("Recurring runs")} className="w-full text-xs">
              <thead className="border-b border-border bg-surface">
                <tr className={THEAD_ROW}>
                  <th className={TH}>Run</th>
                  <th className={TH}>Kind</th>
                  <th className={TH}>Tier</th>
                  <th className={TH}>Role(s)</th>
                  <th className={TH}>Schedule</th>
                  <th className={TH}>Next run</th>
                </tr>
              </thead>
              <tbody>
                {defs.map((d) => (
                  <RecurringRow
                    key={d.id}
                    def_={d}
                    editing={editingId === d.id}
                    saving={cronMutation.isPending}
                    onSave={(cron) => cronMutation.mutate({ def_: d, cron })}
                    onCloseEditor={() => setEditingId(null)}
                  />
                ))}
              </tbody>
            </ResponsiveTable>
          </div>
        </>
      )}

      <InSurface surface={surface}>
          <Dock id="scheduled-runs" label="Recurring run functions" containerRef={surface} groups={[]}
            selection={dockSelection} rootRef={coRunActions} />
        </InSurface>
    </section>
  );
}

/** One recurring run: a Dock element (`recurring:<id>`) — its functions are the Dock's, never the row's. */
function RecurringRow({
  def_,
  editing,
  saving,
  onSave,
  onCloseEditor,
}: {
  def_: RecurringDef;
  editing: boolean;
  saving: boolean;
  onSave: (cron: string) => void;
  onCloseEditor: () => void;
}) {
  const isActive = def_.status === "scheduled";
  const roles = def_.roles?.length ? def_.roles : def_.role ? [def_.role] : [];

  return (
    <>
      <tr {...dockRow(`recurring:${def_.id}`, { shape: "row" })} className="border-t border-border-subtle cursor-pointer">
        {/* Title reads as prose, the def id underneath is the identifier. */}
        <IdentityCell id={def_.title} sub={def_.id} mono={false} />
        <td className="px-3 py-2 align-top">
          <KindBadge kind={def_.kind} />
        </td>
        <td className="px-3 py-2 align-top">
          <TierBadge tier={def_.tier} />
        </td>
        <td className="max-w-[28ch] truncate whitespace-nowrap px-3 py-2 align-top font-mono text-tertiary" title={roles.join(", ")}>
          {roles.join(", ")}
        </td>
        <ScheduleCell expr={def_.schedule} humanize={humanizeCron} />
        <td className="whitespace-nowrap px-3 py-2 align-top text-tertiary">
          {!isActive
            ? "paused"
            : def_.next_run_seconds != null
              ? `in ${formatDuration(def_.next_run_seconds)}`
              : "—"}
        </td>
      </tr>
      {editing && (
        <tr className="border-t border-border-subtle bg-surface">
          <td colSpan={6} className="px-3 py-2">
            <ScheduleEditor
              value={def_.schedule}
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

// Create form — a recurring orchestrator run = title + role + prompt + cron.
function CreateScheduledRun({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient();
  // CO-PRESENCE: the form's fields and its Create — okuro's guide points at each; Create is the user's
  // (from then on a role runs the prompt on that clock, with models).
  const { ref: coTitleRef } = useCopresenceTarget("ui:scheduled.title", "Title");
  const { ref: coRoleRef } = useCopresenceTarget("ui:scheduled.role", "Role");
  const { ref: coPromptRef } = useCopresenceTarget("ui:scheduled.prompt", "Prompt");
  const { ref: coCronRef } = useCopresenceTarget("ui:scheduled.cron", "Schedule (cron)");
  const { ref: coCreateRef } = useCopresenceTarget("ui:scheduled.create", "Create");
  const [title, setTitle] = useState("");
  const [role, setRole] = useState("");
  const [prompt, setPrompt] = useState("");
  const [cron, setCron] = useState("0 6 * * *");

  const { data: rolesData } = useQuery({
    queryKey: ["roles"],
    queryFn: () => roleApi.list(),
    staleTime: 300_000,
  });
  const roles = useMemo(
    () => [...(rolesData?.roles ?? [])].sort((a, b) => a.id.localeCompare(b.id)),
    [rolesData],
  );

  const cronError = validateCron(cron);
  const canSubmit =
    title.trim() && role && prompt.trim() && !cronError;

  const createMutation = useMutation({
    mutationFn: () =>
      recurringApi.create({
        title: title.trim(),
        description: prompt.trim(),
        role,
        schedule: cron.trim(),
      }),
    onSuccess: (res) => {
      toast.success("Scheduled run created", { description: res.title });
      qc.invalidateQueries({ queryKey: ["recurring"] });
      onDone();
    },
    onError: (err: unknown) =>
      toastError("Failed to create", err),
  });

  return (
    <div className="space-y-3 rounded-md border border-border bg-surface-elevated p-3">
      <div className="grid grid-cols-2 gap-3">
        <div>
          <FieldLabel>Title</FieldLabel>
          <Input
            ref={coTitleRef}
            value={title}
            onChange={(e) => setTitle(e.target.value)}
            placeholder="Weekly repo audit"
          />
        </div>
        <div>
          <FieldLabel>Role</FieldLabel>
          <Select value={role} onValueChange={setRole}>
            <SelectTrigger ref={coRoleRef}>
              <SelectValue placeholder="Pick a role…" />
            </SelectTrigger>
            <SelectContent>
              {roles.map((r) => (
                <SelectItem key={r.id} value={r.id}>
                  {r.id}
                  <span className="text-tertiary"> · {r.domain}</span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </div>
      </div>

      <div>
        <FieldLabel>Prompt</FieldLabel>
        <Textarea
          ref={coPromptRef}
          value={prompt}
          onChange={(e) => setPrompt(e.target.value)}
          placeholder="What should the run do each time it fires?"
          rows={3}
        />
      </div>

      <div>
        <FieldLabel>Schedule (cron)</FieldLabel>
        <Input
          ref={coCronRef}
          value={cron}
          onChange={(e) => setCron(e.target.value)}
          placeholder="0 6 * * *"
          className="font-mono text-sm"
        />
        {cronError ? (
          <p className="mt-1 text-2xs text-error">{cronError}</p>
        ) : (
          <p className="mt-1 text-2xs text-tertiary">{humanizeCron(cron)}</p>
        )}
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          {CRON_PRESETS.map((p) => (
            <Button
              key={p.value}
              type="button"
              size="sm"
              variant="outline"
              className="h-6 px-2 text-2xs"
              onClick={() => setCron(p.value)}
              title={p.value}
            >
              {p.label}
            </Button>
          ))}
        </div>
      </div>

      <div className="flex items-center gap-2 pt-1">
        <Button
          ref={coCreateRef}
          size="sm"
          className="h-7 text-2xs"
          disabled={!canSubmit || createMutation.isPending}
          onClick={() => createMutation.mutate()}
        >
          {createMutation.isPending ? "Creating…" : "Create"}
        </Button>
        <Button
          size="sm"
          variant="outline"
          className="h-7 text-2xs"
          type="button"
          onClick={onDone}
        >
          Cancel
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// systemd --user timers (Layer C) — list + enable/disable (timing read-only)
// ---------------------------------------------------------------------------

function TimersPanel() {
  // CO-PRESENCE: the system timers are the part of the page okuro's guide reads out ("the daemon's own timers").
  const { ref: coTimersRef } = useCopresenceTarget("ui:scheduled.timers", "System timers");
  const { data, isLoading, error } = useQuery({
    queryKey: ["timers"],
    queryFn: () => timersApi.list(),
    // Same measurement, same rule — see RecurringPanel above.
    refetchInterval: usePaneInterval(60_000),
  });
  const timers = data?.timers ?? [];

  return (
    <section ref={coTimersRef} className="space-y-3">
      <SectionLabel>System timers</SectionLabel>
      {isLoading ? (
        <LoadingSkeleton lines={3} />
      ) : error ? (
        <EmptyState
          title="Timers endpoint unreachable"
          description={error instanceof Error ? error.message : "Unknown error"}
        />
      ) : timers.length === 0 ? (
        <EmptyState title="No systemd --user timers" />
      ) : (
        <>
          <div className="overflow-x-auto rounded-md border border-border">
            <ResponsiveTable className="w-full text-xs">
              <thead className="border-b border-border bg-surface">
                <tr className={THEAD_ROW}>
                  <th className={TH}>On</th>
                  <th className={TH}>Unit</th>
                  <th className={TH}>Activates</th>
                  <th className={TH}>Schedule</th>
                  <th className={TH}>Next fire</th>
                </tr>
              </thead>
              <tbody>
                {timers.map((t) => (
                  <TimerRow key={t.unit} timer={t} />
                ))}
              </tbody>
            </ResponsiveTable>
          </div>
          <p className="text-2xs text-tertiary">
            Timing (OnCalendar) lives in the unit file — read-only here. Toggle
            enables/disables the timer live.
          </p>
        </>
      )}
    </section>
  );
}

function TimerRow({ timer }: { timer: SystemTimer }) {
  const qc = useQueryClient();
  const toggleMutation = useMutation({
    mutationFn: (enabled: boolean) => timersApi.toggle(timer.unit, enabled),
    onSuccess: (_r, enabled) => {
      toast.success(enabled ? "Timer enabled" : "Timer disabled", {
        description: timer.unit,
      });
      qc.invalidateQueries({ queryKey: ["timers"] });
    },
    onError: (err: unknown) =>
      toastError("Failed to toggle timer", err),
  });

  return (
    <tr className="border-t border-border-subtle">
      <td className="w-px px-3 py-2 align-top">
        <Switch
          size="sm"
          checked={timer.enabled}
          onCheckedChange={(v) => toggleMutation.mutate(v)}
          disabled={toggleMutation.isPending}
          aria-label={timer.enabled ? "Disable timer" : "Enable timer"}
        />
      </td>
      <IdentityCell
        id={timer.unit}
        sub={timer.description}
        trailing={
          timer.okuro_owned ? <StatusBadge tone="info" label="okuro" /> : null
        }
      />
      <td
        className="max-w-[34ch] truncate whitespace-nowrap px-3 py-2 align-top font-mono text-tertiary"
        title={timer.activates ?? undefined}
      >
        {timer.activates ?? "—"}
      </td>
      {/* systemd speaks OnCalendar, not cron — same cell, different grammar. */}
      <ScheduleCell expr={timer.schedule} humanize={humanizeSystemdCalendar} />
      <td className="whitespace-nowrap px-3 py-2 align-top text-tertiary">
        {timer.next_run ?? "—"}
      </td>
    </tr>
  );
}

export default ScheduledPage;
